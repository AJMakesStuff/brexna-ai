"""OpenAI Codex CLI adapter (codex exec)."""
import json
import os
from pathlib import Path

from .base import Adapter, Invocation, Parser, SESSION_PATTERN, login_command

REQUIRED_FLAGS = {'--json', '--sandbox', '--skip-git-repo-check', '--ignore-user-config', '--ignore-rules'}
# Every override turns a capability off. The shell must be verifiably off (see inspect).
DISABLED_FEATURES = ('shell_tool', 'unified_exec', 'apps', 'plugins', 'tool_suggest', 'view_image',
                     'image_generation', 'hooks', 'memories', 'multi_agent', 'multi_agent_v2',
                     'code_mode', 'computer_use', 'browser_use', 'skills')
TOOL_ITEMS = {'command_execution', 'file_change', 'mcp_tool_call', 'web_search', 'collab_tool_call'}
DEFAULT_EFFORTS = ['low', 'medium', 'high']


def lockdown_options():
    options = []
    for feature in DISABLED_FEATURES:
        options += ['-c', f'features.{feature}=false']
    for setting in ('web_search="disabled"', 'tools.view_image=false', 'approval_policy="never"',
                    'project_doc_max_bytes=0'):
        options += ['-c', setting]
    return options


class CodexParser(Parser):
    def __init__(self):
        super().__init__()
        self.messages = 0

    def feed(self, event):
        kind = event.get('type')
        self.events += 1
        if kind == 'thread.started':
            self.session_id = str(event.get('thread_id') or '')
        elif kind in ('item.started', 'item.updated', 'item.completed'):
            item = event.get('item') or {}
            item_type = item.get('type')
            if item_type in TOOL_ITEMS:
                self.error_code = 'unsafe_tools'
            # Reasoning, plans and diagnostics are never shown.
            elif item_type == 'agent_message' and kind == 'item.completed' and item.get('text'):
                prefix = '\n\n' if self.messages else ''
                self.messages += 1
                return [prefix + item['text']]
        elif kind == 'turn.completed':
            self.completed = True
        elif kind == 'turn.failed':
            self.error += ' ' + str((event.get('error') or {}).get('message') or 'turn failed')
        elif kind == 'error':
            # Often a transient reconnect notice; only fatal if the turn never completes.
            self.diagnostic = str(event.get('message') or '')
        return []


class CodexAdapter(Adapter):
    id = 'codex'
    name = 'Codex CLI'
    executable = 'codex'
    environment_prefixes = ('OPENAI_', 'CODEX_')

    def inspect(self, info, cwd):
        code, help_text, _ = self.run_probe(info, 'exec', '--help', cwd=cwd)
        info.flags = self.help_flags(help_text) if code == 0 else set()
        missing = REQUIRED_FLAGS - info.flags
        resume_code, _, _ = self.run_probe(info, 'exec', 'resume', '--help', cwd=cwd)
        info.capabilities = {
            'streaming': False, 'sessionResume': resume_code == 0, 'systemInstructions': True,
            'modelSelection': True, 'modelDiscovery': False, 'reasoningEffort': True,
        }
        if missing:
            info.reason = ('Update Codex CLI: this version lacks options Brexna needs to run it safely ('
                           + ', '.join(sorted(missing)) + ').')
            return
        code, features, _ = self.run_probe(info, *lockdown_options(), 'features', 'list', cwd=cwd)
        states = {parts[0]: parts[-1].lower() for parts in (line.split() for line in features.splitlines())
                  if len(parts) >= 2}
        if code != 0 or states.get('shell_tool') != 'false':
            info.reason = ('Disabled for safety: Brexna could not verify that this Codex version turns off '
                           'its shell tool. Update Codex CLI and refresh providers.')
            return
        info.available = True
        self._models(info, cwd)
        code, output, errors = self.run_probe(info, 'login', 'status', cwd=cwd)
        if code == 0:
            info.authenticated, info.auth_detail = True, 'Signed in'
        elif code is not None and 'not logged in' in (output + errors).lower():
            info.authenticated, info.auth_detail = False, f'Not signed in. Run "{login_command(self.id)}".'

    def _models(self, info, cwd):
        info.efforts = list(DEFAULT_EFFORTS)
        code, output, _ = self.run_probe(info, 'debug', 'models', cwd=cwd)
        if code != 0:
            return
        try:
            catalog = json.loads(output[output.index('{'):])['models']
            for model in catalog:
                slug = model.get('slug')
                if not isinstance(slug, str) or model.get('visibility', 'list') != 'list':
                    continue
                info.models.append({'id': slug, 'label': str(model.get('display_name') or slug)})
                efforts = [level.get('effort') if isinstance(level, dict) else level
                           for level in model.get('supported_reasoning_levels') or []]
                efforts = [effort for effort in efforts if isinstance(effort, str) and effort.isalpha()]
                if efforts:
                    info.model_efforts[slug] = efforts
                    info.efforts += [effort for effort in efforts if effort not in info.efforts]
        except (ValueError, KeyError, TypeError, AttributeError):
            return
        info.capabilities['modelDiscovery'] = bool(info.models)

    def build(self, info, request):
        argv = info.command + ['exec', '--json', '--skip-git-repo-check', '--ignore-user-config',
                               '--ignore-rules', '--sandbox', 'read-only']
        argv += lockdown_options()
        # TOML basic strings accept JSON escaping, except that surrogate pairs are
        # invalid (so non-ASCII text is sent as is) and DEL must be escaped.
        instructions = json.dumps(request.system, ensure_ascii=False).replace('\x7f', '\\u007f')
        argv += ['-c', 'developer_instructions=' + instructions]
        if request.effort:
            argv += ['-c', f'model_reasoning_effort="{request.effort}"']
        if request.model:
            argv += ['--model', request.model]
        prompt = request.prompt
        if request.resume_id:
            argv += ['resume', request.resume_id]
            if request.timestamp:
                prompt = f'[Current local date and time: {request.timestamp}]\n\n{prompt}'
        elif not request.persist and '--ephemeral' in info.flags:
            argv.append('--ephemeral')
        argv.append('-')
        return Invocation(argv, prompt)

    def parser(self):
        return CodexParser()

    def forget_session(self, session_id, cwd):
        if not SESSION_PATTERN.fullmatch(session_id):
            return
        root = Path(os.getenv('CODEX_HOME') or Path.home() / '.codex') / 'sessions'
        for path in root.rglob(f'rollout-*-{session_id}.jsonl'):
            path.unlink(missing_ok=True)
