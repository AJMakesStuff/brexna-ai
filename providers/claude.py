"""Claude Code adapter (headless print mode)."""
import json
import os
import re
from pathlib import Path

from .base import (Adapter, Invocation, Parser, MENTION_NOTE, SESSION_PATTERN,
                   login_command, neutralise_mentions, restore_mentions)

# Without these flags Claude Code cannot be restricted to plain conversation.
REQUIRED_FLAGS = {'--print', '--output-format', '--tools', '--system-prompt', '--strict-mcp-config',
                  '--safe-mode', '--disable-slash-commands'}


class ClaudeParser(Parser):
    def __init__(self):
        super().__init__()
        self.streamed = False
        self.separator = False

    def feed(self, event):
        kind = event.get('type')
        self.events += 1
        if isinstance(event.get('session_id'), str):
            self.session_id = event['session_id']
        if kind == 'system' and event.get('subtype') == 'init':
            if event.get('tools') or event.get('mcp_servers'):
                self.error_code = 'unsafe_tools'
        elif kind == 'stream_event' and not event.get('parent_tool_use_id'):
            inner = event.get('event') or {}
            block = inner.get('content_block') or {}
            if inner.get('type') == 'content_block_start':
                if block.get('type') in ('tool_use', 'server_tool_use', 'mcp_tool_use'):
                    self.error_code = 'unsafe_tools'
                elif block.get('type') == 'text' and self.streamed:
                    self.separator = True
            delta = inner.get('delta') or {}
            # Only visible text; thinking and tool input deltas are ignored.
            if inner.get('type') == 'content_block_delta' and delta.get('type') == 'text_delta' and delta.get('text'):
                prefix = '\n\n' if self.separator else ''
                self.separator = False
                self.streamed = True
                return [prefix + delta['text']]
        elif kind == 'assistant':
            content = (event.get('message') or {}).get('content') or []
            if any(part.get('type') in ('tool_use', 'server_tool_use', 'mcp_tool_use') for part in content):
                self.error_code = 'unsafe_tools'
            text = '\n\n'.join(part.get('text', '') for part in content if part.get('type') == 'text')
            if event.get('error'):
                self.error = f"{event['error']} {text}"
            elif text:
                self.fallback = (self.fallback + '\n\n' + text).strip()
        elif kind == 'result':
            result = event.get('result') if isinstance(event.get('result'), str) else ''
            if event.get('is_error') or event.get('subtype') != 'success':
                errors = ' '.join(str(item) for item in event.get('errors') or [])
                self.error = ' '.join(filter(None, [self.error, str(event.get('subtype')), result, errors,
                                                    str(event.get('api_error_status') or '')]))
            else:
                self.completed = True
                self.fallback = self.fallback or result
        return []


class ClaudeAdapter(Adapter):
    id = 'claude'
    name = 'Claude Code'
    executable = 'claude'
    environment_names = ('CLAUDE_CONFIG_DIR', 'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CODE_USE_BEDROCK',
                         'CLAUDE_CODE_USE_VERTEX', 'CLAUDE_CODE_USE_FOUNDRY', 'CLOUD_ML_REGION')
    environment_prefixes = ('ANTHROPIC_', 'AWS_', 'GOOGLE_', 'VERTEX_')

    def inspect(self, info, cwd):
        code, help_text, _ = self.run_probe(info, '--help', cwd=cwd)
        info.flags = self.help_flags(help_text) if code == 0 else set()
        missing = REQUIRED_FLAGS - info.flags
        info.available = not missing
        if missing:
            info.reason = ('Update Claude Code: this version lacks options Brexna needs to run it safely ('
                           + ', '.join(sorted(missing)) + ').')
        info.capabilities = {
            'streaming': '--include-partial-messages' in info.flags,
            'sessionResume': {'--resume', '--session-id', '--no-session-persistence'} <= info.flags,
            'systemInstructions': True,
            'modelSelection': '--model' in info.flags,
            'modelDiscovery': False,
            'reasoningEffort': '--effort' in info.flags,
        }
        # Model aliases and effort levels come from this version's own help text.
        model_help = re.search(r'--model <model>(.*?)(?=\n\s+(?:-\w, )?--)', help_text, re.S)
        if model_help:
            aliases = re.findall(r"'([a-z][a-z0-9.-]*)'", model_help.group(1).split('full name')[0])
            info.models = [{'id': alias, 'label': alias} for alias in dict.fromkeys(aliases)
                           if not alias.startswith('claude-')]
        effort_help = re.search(r'--effort <level>[^(]*\(([^)]*)\)', help_text, re.S)
        if effort_help:
            info.efforts = [item.strip() for item in effort_help.group(1).split(',')
                            if re.fullmatch(r'[a-z]+', item.strip())]
        info.capabilities['reasoningEffort'] = bool(info.efforts)
        if info.available:
            self._authentication(info, cwd)

    def _authentication(self, info, cwd):
        code, output, _ = self.run_probe(info, 'auth', 'status', cwd=cwd)
        try:
            status = json.loads(output)
            logged_in = status['loggedIn']
        except (ValueError, KeyError, TypeError):
            return
        # Only a yes/no is kept: account details never leave this method.
        info.authenticated = bool(logged_in)
        info.auth_detail = 'Signed in' if logged_in else f'Not signed in. Run "{login_command(self.id)}".'

    def build(self, info, request):
        argv = info.command + [
            '--print', '--output-format', 'stream-json', '--verbose',
            '--safe-mode', '--tools', '', '--strict-mcp-config', '--disable-slash-commands',
            '--system-prompt', request.system + MENTION_NOTE,
        ]
        if '--include-partial-messages' in info.flags:
            argv.append('--include-partial-messages')
        if '--permission-mode' in info.flags:
            argv += ['--permission-mode', 'dontAsk']
        if '--permission-prompts' in info.flags:
            argv += ['--permission-prompts', 'none']
        if '--no-chrome' in info.flags:
            argv.append('--no-chrome')
        if '--system-prompt-snapshot' in info.flags:
            # Keeps the current date and time fresh when a session is resumed.
            argv += ['--system-prompt-snapshot', 'off']
        if request.model:
            argv += ['--model', request.model]
        if request.effort:
            argv += ['--effort', request.effort]
        if request.resume_id:
            argv += ['--resume', request.resume_id]
        elif request.persist and request.new_session_id:
            argv += ['--session-id', request.new_session_id]
        elif '--no-session-persistence' in info.flags:
            argv.append('--no-session-persistence')
        return Invocation(argv, neutralise_mentions(request.prompt))

    def parser(self):
        return ClaudeParser()

    def clean_output(self, text):
        return restore_mentions(text)

    def forget_session(self, session_id, cwd):
        if not SESSION_PATTERN.fullmatch(session_id):
            return
        root = Path(os.getenv('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')
        project = re.sub(r'[^A-Za-z0-9]', '-', os.path.realpath(cwd))
        (root / 'projects' / project / f'{session_id}.jsonl').unlink(missing_ok=True)
