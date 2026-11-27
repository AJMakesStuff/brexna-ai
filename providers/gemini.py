"""Google Gemini CLI adapter (headless mode)."""
import json
import os
from pathlib import Path

from .base import (Adapter, Invocation, Parser, MENTION_NOTE, SESSION_PATTERN, WINDOWS,
                   neutralise_mentions, restore_mentions)

REQUIRED_FLAGS = {'--output-format', '--approval-mode', '--admin-policy'}
DENY_ALL_POLICY = '[[rule]]\ntoolName = "*"\ndecision = "deny"\npriority = 999\n'
RESTRICTED_SETTINGS = {
    'tools': {'exclude': ['run_shell_command', 'write_file', 'replace', 'read_file', 'read_many_files',
                          'list_directory', 'glob', 'search_file_content', 'grep_search', 'web_fetch',
                          'google_web_search', 'save_memory', 'activate_skill', 'invoke_agent']},
    'mcp': {'allowed': []},
    'admin': {'mcp': {'enabled': False}, 'extensions': {'enabled': False}, 'skills': {'enabled': False}},
    'skills': {'enabled': False},
    'hooksConfig': {'enabled': False},
    'experimental': {'enableAgents': False},
    # A file name that does not exist, so no GEMINI.md context is loaded.
    'context': {'fileName': 'BREXNA_NO_CONTEXT.md'},
}


def system_settings_path():
    configured = os.getenv('GEMINI_CLI_SYSTEM_SETTINGS_PATH')
    if configured:
        return Path(configured)
    if WINDOWS:
        return Path(os.getenv('PROGRAMDATA', r'C:\ProgramData')) / 'gemini-cli' / 'settings.json'
    if os.uname().sysname == 'Darwin':
        return Path('/Library/Application Support/GeminiCli/settings.json')
    return Path('/etc/gemini-cli/settings.json')


def merge(base, restrictions):
    merged = dict(base)
    for key, value in restrictions.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge(merged[key], value)
        elif key == 'exclude' and isinstance(merged.get(key), list):
            merged[key] = merged[key] + [item for item in value if item not in merged[key]]
        else:
            merged[key] = value
    return merged


def restricted_settings():
    """Brexna's restrictions layered over any administrator settings, which are kept."""
    path = system_settings_path()
    existing = {}
    if path.exists():
        existing = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(existing, dict):
            raise ValueError('Unexpected system settings')
    return merge(existing, RESTRICTED_SETTINGS)


class GeminiParser(Parser):
    def feed(self, event):
        kind = event.get('type')
        self.events += 1
        if kind == 'init':
            self.session_id = str(event.get('session_id') or '')
        elif kind == 'message' and event.get('role') == 'assistant' and event.get('content'):
            return [str(event['content'])]
        elif kind in ('tool_use', 'tool_result'):
            self.error_code = 'unsafe_tools'
        elif kind == 'error' and event.get('severity') == 'error':
            self.diagnostic = str(event.get('message') or '')
        elif kind == 'result':
            if event.get('status') == 'success':
                self.completed = True
            else:
                error = event.get('error') or {}
                self.error = f"{error.get('type', '')} {error.get('message', '')} result error"
        return []


class GeminiAdapter(Adapter):
    id = 'gemini'
    name = 'Gemini CLI'
    executable = 'gemini'
    environment_prefixes = ('GEMINI_', 'GOOGLE_')
    exit_codes = {41: 'auth_required', 44: 'sandbox'}

    def inspect(self, info, cwd):
        code, help_text, _ = self.run_probe(info, '--help', cwd=cwd)
        info.flags = self.help_flags(help_text) if code == 0 else set()
        missing = REQUIRED_FLAGS - info.flags
        if 'stream-json' not in help_text:
            missing.add('stream-json output')
        info.capabilities = {
            'streaming': True, 'sessionResume': {'--resume', '--session-id'} <= info.flags,
            'systemInstructions': True, 'modelSelection': '--model' in info.flags,
            'modelDiscovery': False, 'reasoningEffort': False,
        }
        if missing:
            info.reason = ('Update Gemini CLI: this version lacks options Brexna needs to run it safely ('
                           + ', '.join(sorted(missing)) + ').')
            return
        try:
            restricted_settings()
        except (OSError, ValueError):
            info.reason = ('Disabled for safety: the Gemini system settings file cannot be read as JSON, so '
                           'Brexna cannot add its tool restrictions without discarding administrator settings.')
            return
        info.available = True
        home = Path(os.getenv('GEMINI_CLI_HOME') or Path.home()) / '.gemini'
        if os.getenv('GEMINI_API_KEY') or os.getenv('GOOGLE_API_KEY'):
            info.authenticated, info.auth_detail = True, 'API key found in the environment'
        elif (home / 'oauth_creds.json').is_file():
            info.authenticated, info.auth_detail = True, 'Saved Google sign-in found (not verified)'

    def build(self, info, request):
        scratch = Path(request.scratch)
        files = {
            'system.md': request.system + MENTION_NOTE,
            'policy.toml': DENY_ALL_POLICY,
            'settings.json': json.dumps(restricted_settings()),
        }
        for name, content in files.items():
            (scratch / name).write_text(content, encoding='utf-8')
        argv = info.command + ['--output-format', 'stream-json', '--approval-mode', 'default',
                               '--admin-policy', str(scratch / 'policy.toml')]
        if '--policy' in info.flags:
            argv += ['--policy', str(scratch / 'policy.toml')]
        if '--extensions' in info.flags:
            argv += ['--extensions', 'none']
        if '--allowed-mcp-server-names' in info.flags:
            argv += ['--allowed-mcp-server-names', 'brexna-no-servers']
        if '--skip-trust' in info.flags:
            # The working directory is Brexna's own empty directory.
            argv.append('--skip-trust')
        if request.model:
            argv += ['--model', request.model]
        if request.resume_id:
            argv += ['--resume', request.resume_id]
        elif request.persist and request.new_session_id:
            argv += ['--session-id', request.new_session_id]
        env = {'GEMINI_SYSTEM_MD': str(scratch / 'system.md'),
               'GEMINI_CLI_SYSTEM_SETTINGS_PATH': str(scratch / 'settings.json')}
        return Invocation(argv, neutralise_mentions(request.prompt), env)

    def parser(self):
        return GeminiParser()

    def clean_output(self, text):
        return restore_mentions(text)

    def forget_session(self, session_id, cwd):
        # Gemini saves every headless run; only transcripts containing this exact ID are removed.
        if not SESSION_PATTERN.fullmatch(session_id):
            return
        root = Path(os.getenv('GEMINI_CLI_HOME') or Path.home()) / '.gemini' / 'tmp'
        for path in root.glob(f'*/chats/*{session_id[:8]}*.json*'):
            try:
                if session_id in path.read_text(encoding='utf-8', errors='replace'):
                    path.unlink(missing_ok=True)
            except OSError:
                pass
