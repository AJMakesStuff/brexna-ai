"""Shared fixtures: fake CLI launchers in a temporary home directory."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from providers import ProviderManager, Settings

TESTS = Path(__file__).resolve().parent


@unittest.skipIf(os.name == 'nt', 'Fake CLI launchers need POSIX executable scripts')
class CLITestCase(unittest.TestCase):
    installed = ('claude', 'codex', 'gemini')

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        # No test may read or delete anything in the real home directory.
        environment = patch.dict(os.environ, {'HOME': str(self.root / 'home')})
        environment.start()
        self.addCleanup(environment.stop)
        for name in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'GEMINI_CLI_HOME', 'GEMINI_CLI_SYSTEM_SETTINGS_PATH',
                     'GEMINI_API_KEY', 'GOOGLE_API_KEY'):
            os.environ.pop(name, None)
        os.environ['GEMINI_CLI_SYSTEM_SETTINGS_PATH'] = str(self.root / 'no-system-settings.json')
        self.paths = {}
        for kind in ('claude', 'codex', 'gemini'):
            folder = self.root / kind
            folder.mkdir()
            launcher = folder / kind
            self.paths[kind] = str(launcher)
            if kind in self.installed:
                self.install(kind)

    def install(self, kind):
        launcher = Path(self.paths[kind])
        launcher.write_text(
            f'#!{sys.executable}\nimport sys\nsys.path.insert(0, {str(TESTS)!r})\nimport fake_cli\n'
            f'sys.exit(fake_cli.main({kind!r}, {str(launcher.parent)!r}))\n', encoding='utf-8')
        launcher.chmod(0o755)

    def manager(self, **options):
        options.setdefault('paths', self.paths)
        options.setdefault('workdir', str(self.root / 'workspace'))
        options.setdefault('timeout', 20)
        return ProviderManager(Settings(**options))

    def control(self, kind, mode='ok', **extra):
        (self.root / kind / 'control.json').write_text(json.dumps({'mode': mode, **extra}), encoding='utf-8')

    def calls(self, kind):
        path = self.root / kind / 'calls.jsonl'
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []
