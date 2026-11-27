"""Configuration, provider discovery and provider-independent CLI execution."""
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import subprocess_manager
from .base import MODEL_PATTERN, ProviderError, ProviderInfo, classify, make_error
from .claude import ClaudeAdapter
from .codex import CodexAdapter
from .gemini import GeminiAdapter

log = logging.getLogger(__name__)

# Order used by AI_PROVIDER=auto. Add new adapters here.
ADAPTERS = (CodexAdapter, ClaudeAdapter, GeminiAdapter)
PROVIDER_IDS = tuple(adapter.id for adapter in ADAPTERS)
LOOPBACK_HOSTS = ('127.0.0.1', 'localhost', '::1')


class ConfigError(ValueError):
    pass


def default_workdir():
    if os.name == 'nt':
        root = os.getenv('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local'
    elif os.uname().sysname == 'Darwin':
        root = Path.home() / 'Library' / 'Caches'
    else:
        root = os.getenv('XDG_CACHE_HOME') or Path.home() / '.cache'
    return str(Path(root) / 'brexna' / 'workspace')


@dataclass
class Settings:
    provider: str = 'auto'
    model: str = ''
    models: dict = field(default_factory=dict)
    paths: dict = field(default_factory=dict)
    timeout: int = 180
    max_concurrent: int = 2
    resume: bool = True
    workdir: str = ''
    host: str = '127.0.0.1'
    port: int = 5000
    access_token: str = ''
    allowed_hosts: tuple = ()

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env

        def text(name, default=''):
            return env.get(name, '').strip() or default

        def number(name, default, low, high):
            value = text(name, str(default))
            if not re.fullmatch(r'\d{1,6}', value) or not low <= int(value) <= high:
                raise ConfigError(f'{name} must be a whole number from {low} to {high}.')
            return int(value)

        def model(name):
            value = text(name)
            if value == 'default':
                return ''
            if value and not MODEL_PATTERN.fullmatch(value):
                raise ConfigError(f'{name} is not a valid model identifier.')
            return value

        provider = text('AI_PROVIDER', 'auto').lower()
        if provider not in ('auto',) + PROVIDER_IDS:
            raise ConfigError('AI_PROVIDER must be one of: auto, ' + ', '.join(PROVIDER_IDS) + '.')
        resume = text('CLI_SESSION_RESUME', 'true').lower()
        if resume not in ('true', 'false', '1', '0', 'yes', 'no'):
            raise ConfigError('CLI_SESSION_RESUME must be true or false.')
        token = text('BREXNA_ACCESS_TOKEN')
        if token and len(token) < 16:
            raise ConfigError('BREXNA_ACCESS_TOKEN must be at least 16 characters.')
        return cls(
            provider=provider, model=model('AI_MODEL'),
            models={key: model(f'{key.upper()}_MODEL') for key in PROVIDER_IDS},
            paths={key: text(f'{key.upper()}_CLI_PATH') for key in PROVIDER_IDS},
            timeout=number('CLI_TIMEOUT', 180, 5, 3600),
            max_concurrent=number('CLI_MAX_CONCURRENT_REQUESTS', 2, 1, 16),
            resume=resume in ('true', '1', 'yes'),
            workdir=text('BREXNA_WORKDIR', default_workdir()),
            host=text('HOST', '127.0.0.1'), port=number('PORT', 5000, 1, 65535),
            access_token=token,
            allowed_hosts=tuple(host.strip().lower() for host in text('ALLOWED_HOSTS').split(',') if host.strip()))


class ProviderManager:
    def __init__(self, settings, adapters=ADAPTERS):
        self.settings = settings
        self.adapters = {cls.id: cls(settings.paths.get(cls.id, '')) for cls in adapters}
        self.slots = threading.BoundedSemaphore(settings.max_concurrent)
        self._infos = None
        self._lock = threading.Lock()

    # --- working directories -------------------------------------------------------

    def directory(self, name):
        """An isolated, private directory that holds no user files."""
        path = Path(self.settings.workdir).expanduser().resolve() / name
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        return str(path)

    # --- discovery -----------------------------------------------------------------

    def discover(self, refresh=False):
        with self._lock:
            if self._infos is None or refresh:
                with ThreadPoolExecutor(max_workers=len(self.adapters) or 1) as pool:
                    results = pool.map(self._detect, self.adapters.values())
                self._infos = {info.id: info for info in results}
            return self._infos

    def _detect(self, adapter):
        try:
            return adapter.detect(self.directory(adapter.id))
        except Exception as error:  # One broken installation must not hide the others.
            log.warning('Detection of %s failed (%s)', adapter.id, type(error).__name__)
            return ProviderInfo(adapter.id, adapter.name, reason='Detection failed. Check the installation.')

    def default_id(self):
        if self.settings.provider != 'auto':
            return self.settings.provider
        infos = list(self.discover().values())
        # A confirmed sign-in beats an unknown one, which beats a missing one.
        for matches in (lambda i: i.available and i.authenticated is True,
                        lambda i: i.available and i.authenticated is None,
                        lambda i: i.available, lambda i: i.installed):
            for info in infos:
                if matches(info):
                    return info.id
        return None

    def resolve(self, provider_id=None):
        if provider_id is not None and provider_id not in self.adapters:
            raise ProviderError('unknown_provider', 'Unknown AI provider.', 400)
        infos = self.discover()
        provider_id = provider_id or self.default_id()
        if not any(info.installed for info in infos.values()):
            raise ProviderError('no_cli', 'No supported AI CLI is installed. Open AI Provider Settings for setup '
                                'steps, then refresh providers.', 503)
        info = infos[provider_id]
        adapter = self.adapters[provider_id]
        if not info.installed:
            raise make_error('not_found' if adapter.configured_path else 'not_installed', adapter)
        if not info.available:
            raise make_error('unavailable', adapter, info.reason)
        return adapter, info

    def configured_model(self, provider_id):
        model = self.settings.models.get(provider_id, '')
        if not model and provider_id == self.default_id():
            model = self.settings.model
        return model

    def options(self, info, model=None, effort=None):
        """Validate a requested model and reasoning effort for a provider."""
        if model in (None, '', 'default'):
            model = self.configured_model(info.id)
        elif not isinstance(model, str) or not MODEL_PATTERN.fullmatch(model):
            raise ProviderError('invalid_model', 'Invalid model identifier.', 400)
        if model and not info.capabilities.get('modelSelection'):
            raise ProviderError('invalid_model', f'{info.name} does not support choosing a model.', 400)
        if effort in (None, '', 'default'):
            effort = ''
        elif not isinstance(effort, str) or effort not in info.model_efforts.get(model, info.efforts):
            raise ProviderError('invalid_effort', f'{info.name} does not support that reasoning effort.', 400)
        return model, effort

    def public(self):
        infos = self.discover()
        default = self.default_id()
        providers = []
        for info in infos.values():
            providers.append({**info.public(), 'isDefault': info.id == default,
                              'configuredModel': self.configured_model(info.id)})
        return {'providers': providers, 'default': default, 'timeout': self.settings.timeout}

    # --- execution -----------------------------------------------------------------

    def forget_session(self, provider_id, session_id):
        adapter = self.adapters.get(provider_id)
        if adapter and session_id:
            try:
                adapter.forget_session(session_id, self.directory(provider_id))
            except OSError as error:
                log.warning('Could not remove a %s session transcript (%s)', provider_id, type(error).__name__)

    def execute(self, adapter, info, request, cancel):
        """Run one chat turn.

        Yields ('session', id), ('delta', text), ('wait', None) and finally ('done', full_text).
        """
        scratch = tempfile.mkdtemp(prefix='request-', dir=self.directory('scratch'))
        try:
            request.scratch = scratch
            try:
                invocation = adapter.build(info, request)
            except (OSError, ValueError):
                raise make_error('unavailable', adapter, 'Its restricted configuration could not be written.') from None
            env = adapter.environment(executable=info.path)
            env.update(invocation.env)
            process = subprocess_manager.CLIProcess(
                invocation.argv, stdin_text=invocation.stdin, env=env, cwd=self.directory(adapter.id),
                timeout=self.settings.timeout, cancel=cancel)
            parser = adapter.parser()
            parts = []
            session_id = ''
            last_signal = time.monotonic()
            try:
                for line in process.lines():
                    deltas = []
                    if line is not None and line.lstrip().startswith('{'):
                        try:
                            event = json.loads(line)
                            if isinstance(event, dict):
                                deltas = parser.feed(event)
                        except (ValueError, TypeError, AttributeError, KeyError):
                            raise make_error('invalid_output', adapter) from None
                    if parser.error_code:
                        raise make_error(parser.error_code, adapter)
                    if parser.session_id and parser.session_id != session_id:
                        session_id = parser.session_id
                        yield 'session', session_id
                    for delta in deltas:
                        delta = adapter.clean_output(delta)
                        parts.append(delta)
                        last_signal = time.monotonic()
                        yield 'delta', delta
                    if not deltas and (line is None or time.monotonic() - last_signal >= 1):
                        last_signal = time.monotonic()
                        yield 'wait', None
            except subprocess_manager.ProcessError as error:
                code = {'os_error': 'failed'}.get(error.kind, error.kind)
                raise self._failure(code, adapter) from None
            if process.returncode != 0 or parser.error or not parser.completed:
                code = (adapter.exit_codes.get(process.returncode) or classify(parser.error)
                        or classify(parser.diagnostic) or classify(process.stderr))
                if not code:
                    if parser.error:
                        code = 'failed'
                    elif process.returncode == 0 and not parser.events:
                        code = 'invalid_output'
                    else:
                        code = 'terminated'
                raise self._failure(code, adapter, process.returncode)
            if not parts and parser.fallback:
                parts.append(adapter.clean_output(parser.fallback))
                yield 'delta', parts[0]
            text = ''.join(parts).strip()
            if not text:
                raise self._failure('empty', adapter)
            if info.authenticated is not True:
                # A real reply proves the sign-in works, so stale warnings are cleared.
                info.authenticated, info.auth_detail = True, 'Signed in'
            yield 'done', text
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    def _failure(self, code, adapter, returncode=None):
        # Never log prompts, replies or CLI output: they may contain private data.
        log.warning('%s request failed: %s (exit status %s)', adapter.id, code, returncode)
        if code == 'auth_required':
            info = self.discover().get(adapter.id)
            if info:
                info.authenticated, info.auth_detail = False, 'Sign-in required'
        return make_error(code, adapter)
