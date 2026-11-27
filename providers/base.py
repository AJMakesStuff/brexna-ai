"""Shared provider types, executable discovery and error classification."""
import glob
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from . import subprocess_manager

WINDOWS = os.name == 'nt'
MODEL_PATTERN = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]{0,99}')
SESSION_PATTERN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{7,99}')

# Environment variables every CLI may need. Everything else is withheld unless a
# provider asks for it, so unrelated secrets never reach a subprocess.
BASE_ENVIRONMENT = {
    'PATH', 'PATHEXT', 'HOME', 'USER', 'LOGNAME', 'USERNAME', 'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH',
    'APPDATA', 'LOCALAPPDATA', 'PROGRAMDATA', 'PROGRAMFILES', 'PROGRAMFILES(X86)', 'SYSTEMROOT',
    'SYSTEMDRIVE', 'WINDIR', 'COMSPEC', 'COMPUTERNAME', 'TMP', 'TEMP', 'TMPDIR', 'LANG', 'LANGUAGE',
    'TZ', 'SHELL', 'TERM', 'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY', 'ALL_PROXY', 'SSL_CERT_FILE',
    'SSL_CERT_DIR', 'NODE_EXTRA_CA_CERTS', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME',
    'XDG_STATE_HOME', 'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS', '__CF_USER_TEXT_ENCODING',
}


class ProviderError(Exception):
    def __init__(self, code, message, status=502):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


# code: (HTTP status, message). {name} and {login} are filled in per provider.
ERRORS = {
    'not_installed': (503, '{name} is not installed or could not be found. Install it, then refresh providers in AI Provider Settings.'),
    'not_found': (503, 'The {name} executable was not found. Check the configured executable path and refresh providers.'),
    'unavailable': (503, '{name} is unavailable. {detail}'),
    'unsupported_version': (503, 'This {name} version is not supported. Update {name} and refresh providers.'),
    'auth_required': (502, '{name} needs authentication. {login} Then send your message again.'),
    'usage_limit': (429, '{name} reports that your usage limit or quota is exhausted. Wait for it to reset or check your plan.'),
    'rate_limit': (429, '{name} is rate limited or overloaded. Try again shortly.'),
    'invalid_model': (502, '{name} rejected the model. It may be misspelled, unsupported or unavailable to your account. Choose another model or the provider default.'),
    'network': (502, '{name} could not reach its online service. Check the internet connection and try again.'),
    'timeout': (504, '{name} timed out. Try again, or raise CLI_TIMEOUT.'),
    'cancelled': (409, 'The request was cancelled.'),
    'terminated': (502, '{name} stopped unexpectedly before finishing. Try again; if it persists, test it in a terminal.'),
    'invalid_output': (502, '{name} returned output Brexna could not read. Update {name} and refresh providers.'),
    'output_limit': (502, '{name} produced too much output, so the request was stopped.'),
    'empty': (502, '{name} returned no text. Try rephrasing your message.'),
    'permission': (503, 'Permission was denied while running {name}. Check the file permissions of its executable and configuration.'),
    'sandbox': (502, '{name} could not start within its sandbox restrictions. Check its sandbox support on this system.'),
    'unsafe_tools': (502, '{name} tried to enable or use tools, which Brexna does not allow. The request was stopped.'),
    'resume_failed': (502, '{name} could not resume the conversation. Send your message again.'),
    'failed': (502, '{name} could not complete the request. Test the connection in AI Provider Settings or run it in a terminal.'),
}

# Order matters: the first matching category wins.
CLASSIFIERS = (
    ('resume_failed', r'no conversation found|(session|thread|rollout)[^\n]{0,80}(not found|does not exist)|(invalid|unknown) session|no rollout found|error resuming session'),
    ('unsupported_version', r'unknown (option|argument|flag)|unexpected argument|unrecognized (option|argument)'),
    ('usage_limit', r'usage limit|quota|credit balance|billing|insufficient_quota|hit your (\w+ )?limit|limit reached'),
    ('rate_limit', r'rate.?limit|too many requests|\b429\b|overloaded|\b529\b|resource_exhausted'),
    ('auth_required', r'not logged in|/login|\blog ?in again|please (log|sign) ?in|unauthori[sz]ed|\b401\b|authentication|invalid (api key|x-api-key|authentication)|api key not valid|token (has )?expired|oauth token|set an auth method|failed to sign in|invalid_grant'),
    ('invalid_model', r'model[^\n]{0,120}(not found|not exist|does not exist|invalid|not supported|unsupported|unavailable|not available|may not have access|no access)|(unknown|invalid|unsupported) model|model_not_found|issue with the selected model'),
    ('network', r'enotfound|econnrefused|econnreset|etimedout|eai_again|network|connection (error|refused|reset|failed|closed)|fetch failed|unable to connect|stream disconnected|error sending request|offline'),
    ('sandbox', r'sandbox|landlock|seccomp|bubblewrap|\bbwrap\b'),
    ('permission', r'permission denied|eacces|eperm|operation not permitted'),
)

# (npm package, sign-in command, sign-in command inside the Docker container)
SETUP = {
    'claude': ('@anthropic-ai/claude-code', 'claude auth login',
               'docker compose exec brexna claude auth login'),
    'codex': ('@openai/codex', 'codex login', 'docker compose exec brexna codex login --device-auth'),
    'gemini': ('@google/gemini-cli', 'gemini', 'docker compose exec -e NO_BROWSER=true brexna gemini'),
}


def in_container():
    return os.getenv('BREXNA_CONTAINER') == '1'


def login_command(provider_id):
    return SETUP[provider_id][2 if in_container() else 1]


def install_help(provider_id, name):
    package = SETUP[provider_id][0]
    step = (f'add {package} to CLI_PACKAGES in .env and run "docker compose up --build -d"' if in_container()
            else f'run "npm install -g {package}"')
    return f'To install {name}, {step}. Then sign in with "{login_command(provider_id)}".'


def make_error(code, adapter, detail=''):
    status, template = ERRORS.get(code, ERRORS['failed'])
    login = f'Run "{login_command(adapter.id)}" in a terminal.'
    message = template.format(name=adapter.name, login=login, detail=detail).strip()
    return ProviderError(code, message, status)


def classify(text):
    """Map raw CLI diagnostics to an error code. The raw text is never shown or logged."""
    lowered = (text or '').lower()
    for code, pattern in CLASSIFIERS:
        if re.search(pattern, lowered):
            return code
    return None


@dataclass
class ChatRequest:
    system: str
    prompt: str
    model: str = ''
    effort: str = ''
    resume_id: str = ''
    new_session_id: str = ''
    persist: bool = False
    # Private, per-request scratch directory for files a CLI needs.
    scratch: str = ''
    timestamp: str = ''


@dataclass
class Invocation:
    argv: list
    stdin: str
    env: dict = field(default_factory=dict)


@dataclass
class ProviderInfo:
    id: str
    name: str
    installed: bool = False
    available: bool = False
    version: str = ''
    path: str = ''
    command: list = field(default_factory=list)
    authenticated: object = None
    auth_detail: str = 'Authentication status unknown'
    reason: str = ''
    capabilities: dict = field(default_factory=dict)
    models: list = field(default_factory=list)
    efforts: list = field(default_factory=list)
    model_efforts: dict = field(default_factory=dict)
    flags: set = field(default_factory=set)

    def public(self):
        data = {key: getattr(self, key) for key in (
            'id', 'name', 'installed', 'available', 'version', 'path', 'authenticated',
            'reason', 'capabilities', 'models', 'efforts')}
        data.update(authDetail=self.auth_detail, modelEfforts=self.model_efforts)
        return data


class Parser:
    """Turns a CLI's JSON events into assistant text. Subclasses implement feed()."""

    def __init__(self):
        self.session_id = ''
        self.completed = False
        self.error = ''
        self.error_code = ''
        # Non-fatal messages, used only to classify a request that failed.
        self.diagnostic = ''
        self.events = 0
        self.fallback = ''

    def feed(self, event):
        raise NotImplementedError


class Adapter:
    id = ''
    name = ''
    executable = ''
    environment_names = ()
    environment_prefixes = ()
    # Process exit statuses with a documented meaning.
    exit_codes = {}

    def __init__(self, configured_path='', timeout=20):
        self.configured_path = configured_path
        self.probe_timeout = timeout

    # --- environment and discovery -------------------------------------------------

    def environment(self, source=None, executable=''):
        source = os.environ if source is None else source
        env = {}
        for key, value in source.items():
            upper = key.upper()
            if key.endswith('_CLI_PATH'):
                continue
            if (upper in BASE_ENVIRONMENT or upper.startswith('LC_') or upper in self.environment_names
                    or upper.startswith(self.environment_prefixes)):
                env[key] = value
        entries = [entry for entry in source.get('PATH', os.defpath).split(os.pathsep) if os.path.isabs(entry)]
        if executable:
            # Node-based CLIs often live beside the interpreter that must run them.
            directory = os.path.dirname(os.path.abspath(executable))
            if directory not in entries:
                entries.append(directory)
        env['PATH'] = os.pathsep.join(entries)
        return env

    @staticmethod
    def common_directories():
        home = str(Path.home())
        if WINDOWS:
            appdata = os.getenv('APPDATA', os.path.join(home, 'AppData', 'Roaming'))
            local = os.getenv('LOCALAPPDATA', os.path.join(home, 'AppData', 'Local'))
            return [os.path.join(home, '.local', 'bin'), os.path.join(appdata, 'npm'),
                    os.path.join(local, 'pnpm'), os.path.join(local, 'Volta', 'bin'),
                    os.path.join(local, 'Microsoft', 'WinGet', 'Links'), os.path.join(home, '.bun', 'bin'),
                    os.path.join(home, 'scoop', 'shims')]
        directories = [os.path.join(home, *parts) for parts in (
            ('.local', 'bin'), ('.npm-global', 'bin'), ('.claude', 'local'), ('.bun', 'bin'),
            ('.volta', 'bin'), ('.yarn', 'bin'), ('.cargo', 'bin'), ('.local', 'share', 'pnpm'),
            ('Library', 'pnpm'), ('n', 'bin'))]
        directories += ['/usr/local/bin', '/opt/homebrew/bin', '/usr/bin', '/home/linuxbrew/.linuxbrew/bin']
        directories += sorted(glob.glob(os.path.join(home, '.nvm', 'versions', 'node', '*', 'bin')), reverse=True)
        return directories

    def find_executable(self):
        if self.configured_path:
            path = os.path.abspath(os.path.expanduser(self.configured_path))
            if os.path.isfile(path) and (WINDOWS or os.access(path, os.X_OK)):
                return path
            return None
        # Ignore relative PATH entries so a file in the working directory is never run.
        entries = [entry for entry in os.getenv('PATH', os.defpath).split(os.pathsep) if os.path.isabs(entry)]
        for directory in entries + self.common_directories():
            names = [self.executable]
            if WINDOWS:
                names = [self.executable + extension for extension in ('.exe', '.cmd', '.bat')]
            for name in names:
                path = os.path.join(directory, name)
                if os.path.isfile(path) and (WINDOWS or os.access(path, os.X_OK)):
                    return path
        return None

    @staticmethod
    def command_for(path):
        """Return the argv prefix for an executable without involving a command shell."""
        if not path.lower().endswith(('.cmd', '.bat')):
            return [path]
        # npm's Windows shims are batch files. Run their JavaScript entry point directly,
        # because cmd.exe would re-interpret argument characters.
        try:
            text = Path(path).read_text(encoding='utf-8', errors='replace')
        except OSError:
            return None
        match = re.search(r'"%(?:~dp0|dp0%)\\?([^"\r\n]+\.(?:js|cjs|mjs))"', text)
        if not match:
            return None
        directory = os.path.dirname(path)
        script = os.path.normpath(os.path.join(directory, *match.group(1).split('\\')))
        node = os.path.join(directory, 'node.exe')
        if not os.path.isfile(node):
            node = shutil.which('node')
        return [node, script] if node and os.path.isfile(script) else None

    def run_probe(self, info, *args, cwd=None):
        try:
            return subprocess_manager.run(info.command + list(args), cwd=cwd, timeout=self.probe_timeout,
                                          env=self.environment(executable=info.path))
        except subprocess_manager.ProcessError as error:
            return None, '', error.kind

    def detect(self, cwd):
        info = ProviderInfo(self.id, self.name)
        path = self.find_executable()
        if not path:
            info.reason = ('Executable not found at the configured path.' if self.configured_path
                           else install_help(self.id, self.name))
            return info
        info.path = path
        info.installed = True
        info.command = self.command_for(path)
        if not info.command:
            info.reason = ('This batch-file launcher cannot be run safely. Set the executable path to '
                           'the native .exe or reinstall the CLI with npm.')
            return info
        code, output, errors = self.run_probe(info, '--version', cwd=cwd)
        if code != 0:
            info.reason = ('Permission denied while running the executable.' if errors == 'permission'
                           else 'The executable did not report its version. Check that it runs in a terminal.')
            return info
        match = re.search(r'\d+\.\d+(?:\.\d+)?(?:[-.][\w.]+)?', output)
        info.version = match.group(0) if match else output.strip()[:60]
        self.inspect(info, cwd)
        return info

    def inspect(self, info, cwd):
        """Set availability, capabilities, authentication and models."""
        raise NotImplementedError

    @staticmethod
    def help_flags(text):
        return set(re.findall(r'(?<![\w-])--[A-Za-z][\w-]*', text))

    # --- chat ----------------------------------------------------------------------

    def build(self, info, request):
        raise NotImplementedError

    def parser(self):
        raise NotImplementedError

    def clean_output(self, text):
        return text

    def forget_session(self, session_id, cwd):
        """Delete the transcript the CLI saved for a session Brexna created."""


def neutralise_mentions(text):
    """Stop CLIs from expanding "@path" into the contents of a local file."""
    return text.replace('@', '＠')


def restore_mentions(text):
    return text.replace('＠', '@')


MENTION_NOTE = '\nThe character ＠ in messages stands for the ordinary at sign.'
