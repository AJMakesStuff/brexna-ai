import json
import os
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

from helpers import CLITestCase
from providers import ChatRequest, ConfigError, ProviderError, Settings
from providers.base import Adapter, classify
from providers.claude import ClaudeAdapter
from providers.gemini import GeminiAdapter


class SettingsTests(unittest.TestCase):
    def test_defaults(self):
        settings = Settings.from_env({})
        self.assertEqual((settings.provider, settings.host, settings.port, settings.timeout,
                          settings.max_concurrent), ('auto', '127.0.0.1', 5000, 180, 2))

    def test_configuration(self):
        settings = Settings.from_env({'AI_PROVIDER': 'Claude', 'CLAUDE_MODEL': 'opus', 'AI_MODEL': 'default',
                                      'CODEX_CLI_PATH': '/opt/codex'})
        self.assertEqual((settings.provider, settings.models['claude'], settings.model,
                          settings.paths['codex']), ('claude', 'opus', '', '/opt/codex'))

    def test_invalid_values_are_rejected(self):
        for env in ({'AI_PROVIDER': 'chatgpt'}, {'CLI_TIMEOUT': 'soon'}, {'CLI_TIMEOUT': '0'},
                    {'CLI_MAX_CONCURRENT_REQUESTS': '99'}, {'PORT': '70000'}, {'AI_MODEL': '--yolo'},
                    {'GEMINI_MODEL': 'a b'}, {'CLI_SESSION_RESUME': 'maybe'}, {'BREXNA_ACCESS_TOKEN': 'short'}):
            with self.subTest(env=env), self.assertRaises(ConfigError):
                Settings.from_env(env)


class DiscoveryTests(CLITestCase):
    def test_versions_capabilities_and_authentication(self):
        infos = self.manager().discover()
        self.assertTrue(all(info.available for info in infos.values()))
        self.assertEqual(infos['codex'].version, '0.999.0')
        self.assertTrue(infos['claude'].authenticated)
        self.assertTrue(infos['claude'].capabilities['streaming'])
        self.assertFalse(infos['codex'].capabilities['streaming'])
        self.assertFalse(infos['gemini'].capabilities['reasoningEffort'])
        self.assertIsNone(infos['gemini'].authenticated)
        self.assertEqual([model['id'] for model in infos['claude'].models], ['opus', 'sonnet'])
        self.assertEqual(infos['claude'].efforts, ['low', 'medium', 'high'])
        self.assertEqual(infos['codex'].model_efforts['fake-codex-large'], ['low', 'xhigh'])

    def test_logged_out(self):
        self.control('claude', 'logged_out')
        self.control('codex', 'logged_out')
        manager = self.manager()
        self.assertFalse(manager.discover()['claude'].authenticated)
        self.assertFalse(manager.discover()['codex'].authenticated)
        self.assertEqual(manager.default_id(), 'gemini')

    def test_confirmed_sign_in_beats_unknown(self):
        self.control('codex', 'logged_out')
        self.assertEqual(self.manager().default_id(), 'claude')

    def test_container_instructions(self):
        self.control('claude', 'logged_out')
        with patch.dict(os.environ, {'BREXNA_CONTAINER': '1'}):
            self.assertIn('docker compose exec brexna claude auth login',
                          self.manager().discover()['claude'].auth_detail)
            missing = self.manager(paths={**self.paths, 'codex': ''})
            with patch.object(Adapter, 'find_executable', return_value=None):
                self.assertIn('CLI_PACKAGES', missing.discover()['codex'].reason)

    def test_only_installed_cli_becomes_default(self):
        paths = {**self.paths, 'claude': str(self.root / 'no'), 'codex': str(self.root / 'no')}
        self.assertEqual(self.manager(paths=paths).default_id(), 'gemini')

    def test_configured_provider_wins(self):
        self.assertEqual(self.manager(provider='gemini').default_id(), 'gemini')

    def test_missing_configured_executable(self):
        manager = self.manager(paths={**self.paths, 'claude': str(self.root / 'absent')})
        self.assertFalse(manager.discover()['claude'].installed)
        with self.assertRaises(ProviderError) as caught:
            manager.resolve('claude')
        self.assertEqual(caught.exception.code, 'not_found')

    def test_path_search_ignores_relative_entries(self):
        folder = str(Path(self.paths['claude']).parent)
        with patch.object(Adapter, 'common_directories', return_value=[]):
            with patch.dict(os.environ, {'PATH': folder}):
                self.assertEqual(ClaudeAdapter().find_executable(), self.paths['claude'])
            previous = os.getcwd()
            os.chdir(folder)
            try:
                with patch.dict(os.environ, {'PATH': '.'}):
                    self.assertIsNone(ClaudeAdapter().find_executable())
            finally:
                os.chdir(previous)

    def test_common_directories_are_searched(self):
        folder = str(Path(self.paths['claude']).parent)
        with patch.object(Adapter, 'common_directories', return_value=[folder]), \
                patch.dict(os.environ, {'PATH': ''}):
            self.assertEqual(ClaudeAdapter().find_executable(), self.paths['claude'])

    def test_unsafe_versions_are_disabled(self):
        for kind, mode in (('claude', 'old_version'), ('codex', 'old_version'), ('gemini', 'old_version'),
                           ('codex', 'shell_enabled')):
            with self.subTest(kind=kind, mode=mode):
                self.control(kind, mode)
                manager = self.manager()
                self.assertFalse(manager.discover()[kind].available)
                with self.assertRaises(ProviderError):
                    manager.resolve(kind)
                self.control(kind)

    def test_gemini_keeps_administrator_settings(self):
        path = self.root / 'system.json'
        path.write_text(json.dumps({'telemetry': {'enabled': False}, 'tools': {'exclude': ['custom']}}))
        os.environ['GEMINI_CLI_SYSTEM_SETTINGS_PATH'] = str(path)
        from providers.gemini import restricted_settings
        merged = restricted_settings()
        self.assertEqual(merged['telemetry'], {'enabled': False})
        self.assertIn('custom', merged['tools']['exclude'])
        self.assertIn('run_shell_command', merged['tools']['exclude'])
        path.write_text('// unreadable')
        self.assertFalse(self.manager().discover()['gemini'].available)

    def test_windows_batch_shim_runs_without_a_shell(self):
        script = self.root / 'node_modules' / 'tool' / 'cli.js'
        script.parent.mkdir(parents=True)
        script.write_text('')
        (self.root / 'node.exe').write_text('')
        shim = self.root / 'tool.cmd'
        shim.write_text('"%_prog%"  "%dp0%\\node_modules\\tool\\cli.js" %*')
        self.assertEqual(Adapter.command_for(str(shim)), [str(self.root / 'node.exe'), str(script)])
        shim.write_text('echo %*')
        self.assertIsNone(Adapter.command_for(str(shim)))


class ExecutionTests(CLITestCase):
    def run_chat(self, kind, manager=None, **options):
        manager = manager or self.manager()
        adapter, info = manager.resolve(kind)
        request = ChatRequest(system='You are Brexna.\n"quoted"', prompt=options.pop('prompt', 'Hi'), **options)
        return list(manager.execute(adapter, info, request, threading.Event()))

    def test_output_parsing(self):
        for kind in ('claude', 'codex', 'gemini'):
            with self.subTest(kind=kind):
                events = self.run_chat(kind)
                self.assertEqual(events[-1], ('done', 'Hello there'))
                self.assertIn('session', [name for name, _ in events])
                self.assertNotIn('SECRET', str(events))

    def test_claude_restrictions(self):
        self.run_chat('claude', model='opus', effort='high')
        argv = self.calls('claude')[0]['argv']
        self.assertEqual(argv[argv.index('--tools') + 1], '')
        for flag in ('--safe-mode', '--strict-mcp-config', '--disable-slash-commands', '--no-session-persistence'):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index('--permission-mode') + 1], 'dontAsk')
        self.assertEqual(argv[argv.index('--model') + 1], 'opus')
        self.assertEqual(argv[argv.index('--effort') + 1], 'high')
        self.assertFalse([item for item in argv if 'dangerously' in item or item == 'bypassPermissions'])

    def test_codex_restrictions(self):
        self.run_chat('codex', model='fake-codex-large', effort='low')
        call = self.calls('codex')[0]
        argv = call['argv']
        self.assertEqual(argv[0], 'exec')
        self.assertEqual(argv[argv.index('--sandbox') + 1], 'read-only')
        for setting in ('features.shell_tool=false', 'web_search="disabled"', 'approval_policy="never"',
                        'model_reasoning_effort="low"'):
            self.assertIn(setting, argv)
        for flag in ('--ignore-user-config', '--ignore-rules', '--ephemeral'):
            self.assertIn(flag, argv)
        self.assertEqual((argv[-1], call['stdin']), ('-', 'Hi'))
        self.assertFalse([item for item in argv if 'dangerously' in item or item == '--yolo'])

    def test_gemini_restrictions(self):
        self.run_chat('gemini')
        call = self.calls('gemini')[0]
        self.assertIn('toolName = "*"', call['policy'])
        self.assertIn('You are Brexna.', call['GEMINI_SYSTEM_MD'])
        settings = json.loads(call['GEMINI_CLI_SYSTEM_SETTINGS_PATH'])
        self.assertFalse(settings['admin']['mcp']['enabled'])
        self.assertNotIn('yolo', ' '.join(call['argv']))
        self.assertEqual(list((self.root / 'workspace' / 'scratch').iterdir()), [])

    def test_working_directory_and_environment(self):
        secrets = {'BREXNA_ACCESS_TOKEN': 'x' * 20, 'DATABASE_PASSWORD': 'x', 'ANTHROPIC_API_KEY': 'x',
                   'OPENAI_API_KEY': 'x'}
        with patch.dict(os.environ, secrets):
            self.run_chat('claude')
            self.run_chat('codex')
        claude, codex = self.calls('claude')[0], self.calls('codex')[0]
        self.assertEqual(Path(claude['cwd']), (self.root / 'workspace' / 'claude').resolve())
        self.assertIn('ANTHROPIC_API_KEY', claude['env'])
        self.assertNotIn('OPENAI_API_KEY', claude['env'])
        self.assertIn('OPENAI_API_KEY', codex['env'])
        self.assertNotIn('ANTHROPIC_API_KEY', codex['env'])
        for call in (claude, codex):
            self.assertNotIn('DATABASE_PASSWORD', call['env'])
            self.assertNotIn('BREXNA_ACCESS_TOKEN', call['env'])

    def test_errors_are_classified(self):
        expected = {'auth': 'auth_required', 'usage': 'usage_limit', 'rate': 'rate_limit',
                    'model': 'invalid_model', 'network': 'network', 'denied': 'permission',
                    'sandbox': 'sandbox', 'crash': 'terminated', 'garbage': 'invalid_output',
                    'broken_json': 'invalid_output', 'empty': 'empty', 'secret': 'failed'}
        for kind in ('claude', 'codex', 'gemini'):
            manager = self.manager()
            manager.discover()
            for mode, code in expected.items():
                with self.subTest(kind=kind, mode=mode):
                    self.control(kind, mode)
                    with self.assertRaises(ProviderError) as caught:
                        self.run_chat(kind, manager)
                    self.assertEqual(caught.exception.code, code)
                    self.assertIn(manager.adapters[kind].name, caught.exception.message)
                    self.assertNotIn('sk-secret', caught.exception.message)

    def test_tool_use_stops_the_request(self):
        for kind in ('claude', 'codex', 'gemini'):
            with self.subTest(kind=kind):
                manager = self.manager()
                manager.discover()
                self.control(kind, 'tools')
                with self.assertRaises(ProviderError) as caught:
                    self.run_chat(kind, manager)
                self.assertEqual(caught.exception.code, 'unsafe_tools')

    def test_output_limit(self):
        manager = self.manager()
        manager.discover()
        self.control('claude', 'flood')
        with self.assertRaises(ProviderError) as caught:
            self.run_chat('claude', manager)
        self.assertEqual(caught.exception.code, 'output_limit')

    def test_gemini_session_cleanup_only_removes_the_matching_transcript(self):
        chats = self.root / 'home' / '.gemini' / 'tmp' / 'hash' / 'chats'
        chats.mkdir(parents=True)
        session = '12345678-aaaa-bbbb-cccc-123456789012'
        mine = chats / 'session-x-12345678.json'
        other = chats / 'session-y-12345678.json'
        mine.write_text(json.dumps({'sessionId': session}))
        other.write_text(json.dumps({'sessionId': '12345678-other'}))
        GeminiAdapter().forget_session(session, '.')
        GeminiAdapter().forget_session('../../*', '.')
        self.assertFalse(mine.exists())
        self.assertTrue(other.exists())

    def test_classifier_leaves_unknown_text_unclassified(self):
        self.assertIsNone(classify('something odd happened'))


if __name__ == '__main__':
    unittest.main()
