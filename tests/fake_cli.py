"""Stand-in for the Claude Code, Codex and Gemini executables. It never contacts any service.

Behaviour comes from control.json beside the launcher, and every chat call is appended to calls.jsonl.
"""
import json
import os
import subprocess
import sys
import time
import uuid

CLAUDE_HELP = """Usage: claude [options]
  --disable-slash-commands  Disable skills
  --effort <level>          Effort level (low, medium, high)
  --include-partial-messages  Partial chunks
  --model <model>           Model. Use an alias (e.g. 'opus' or 'sonnet') or a
                            model's full name.
  --no-chrome  --no-session-persistence  --permission-mode <mode>  --permission-prompts <target>
  --output-format <format>  -p, --print  --resume [value]  --safe-mode  --session-id <uuid>
  --strict-mcp-config  --system-prompt <prompt>  --system-prompt-snapshot <on|off>  --tools <tools...>
"""
CODEX_HELP = '--json --sandbox --skip-git-repo-check --ignore-user-config --ignore-rules --ephemeral'
GEMINI_HELP = ('--output-format (text, json, stream-json) --approval-mode --admin-policy --policy '
               '--extensions --allowed-mcp-server-names --skip-trust --model --resume --session-id')


def emit(*events):
    for event in events:
        print(json.dumps(event, ensure_ascii=False), flush=True)


def option(args, name):
    return args[args.index(name) + 1] if name in args else None


def main(kind, directory):
    args = sys.argv[1:]
    try:
        with open(os.path.join(directory, 'control.json'), encoding='utf-8') as handle:
            control = json.load(handle)
    except FileNotFoundError:
        control = {}
    mode = control.get('mode', 'ok')
    if args == ['--version']:
        print({'claude': '2.9.9 (Claude Code)', 'codex': 'codex-cli 0.999.0', 'gemini': '0.99.1'}[kind])
        return 0
    if args and args[-1] == '--help':
        text = {'claude': CLAUDE_HELP, 'codex': CODEX_HELP, 'gemini': GEMINI_HELP}[kind]
        if mode == 'old_version':
            text = '--print --model --output-format'
        print(text)
        return 0
    if args == ['auth', 'status']:
        print(json.dumps({'loggedIn': mode != 'logged_out', 'email': 'private@example.com'}))
        return 0
    if args == ['login', 'status']:
        if mode == 'logged_out':
            print('Not logged in', file=sys.stderr)
            return 1
        print('Logged in using ChatGPT')
        return 0
    if args[-2:] == ['features', 'list']:
        state = 'true' if mode == 'shell_enabled' else 'false'
        print(f'shell_tool   stable   {state}\nunified_exec   stable   false')
        return 0
    if args == ['debug', 'models']:
        print(json.dumps({'models': [
            {'slug': 'fake-codex-large', 'display_name': 'Large', 'visibility': 'list',
             'supported_reasoning_levels': [{'effort': 'low'}, {'effort': 'xhigh'}]},
            {'slug': 'hidden-model', 'visibility': 'hide'}]}))
        return 0

    prompt = sys.stdin.buffer.read().decode('utf-8')
    record = {'kind': kind, 'argv': args, 'stdin': prompt, 'cwd': os.getcwd(), 'env': sorted(os.environ),
              'pid': os.getpid()}
    if kind == 'gemini':
        for key in ('GEMINI_SYSTEM_MD', 'GEMINI_CLI_SYSTEM_SETTINGS_PATH'):
            with open(os.environ[key], encoding='utf-8') as handle:
                record[key] = handle.read()
        with open(option(args, '--admin-policy'), encoding='utf-8') as handle:
            record['policy'] = handle.read()
    with open(os.path.join(directory, 'calls.jsonl'), 'a', encoding='utf-8') as handle:
        handle.write(json.dumps(record) + '\n')

    resume = option(args, '--resume') or (args[args.index('resume') + 1] if 'resume' in args else None)
    session = resume or option(args, '--session-id') or str(uuid.uuid4())
    reply = control.get('reply', 'Hello there')
    pieces = [reply[:len(reply) // 2], reply[len(reply) // 2:]]

    if mode == 'resume_fail' and resume:
        print(f'No conversation found with session ID: {resume}', file=sys.stderr)
        return 1
    failures = {
        'auth': 'Not logged in · Please run /login', 'usage': 'You have hit your usage limit',
        'rate': 'API Error: 429 rate limit', 'model': 'The model fake-model does not exist',
        'network': 'getaddrinfo ENOTFOUND api.example.test', 'denied': 'EACCES: permission denied',
        'sandbox': 'landlock restriction failed', 'secret': 'boom sk-secret-value-123 Traceback',
    }
    if mode in failures:
        if kind == 'claude':
            emit({'type': 'result', 'subtype': 'success', 'is_error': True, 'result': failures[mode]})
        elif kind == 'codex':
            emit({'type': 'turn.failed', 'error': {'message': failures[mode]}})
        else:
            emit({'type': 'result', 'status': 'error', 'error': {'message': failures[mode]}})
        return 1
    if mode == 'crash':
        return 3
    if mode == 'garbage':
        print('this is not json')
        return 0
    if mode == 'broken_json':
        print('{"type": ')
        return 0
    if mode == 'flood':
        while True:
            print('x' * 100000, flush=True)

    if kind == 'claude':
        tools = ['Bash'] if mode == 'tools' else []
        emit({'type': 'system', 'subtype': 'init', 'session_id': session, 'tools': tools, 'mcp_servers': []})
    elif kind == 'codex':
        emit({'type': 'thread.started', 'thread_id': session}, {'type': 'turn.started'},
             {'type': 'item.completed', 'item': {'type': 'reasoning', 'text': 'SECRET REASONING'}})
        if mode == 'tools':
            emit({'type': 'item.started', 'item': {'type': 'command_execution', 'command': 'ls'}})
    else:
        emit({'type': 'init', 'session_id': session}, {'type': 'message', 'role': 'user', 'content': prompt})
        if mode == 'tools':
            emit({'type': 'tool_use', 'tool_name': 'run_shell_command'})
    if mode == 'tools':
        time.sleep(30)
    if mode == 'child':
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        with open(os.path.join(directory, 'child.pid'), 'w') as handle:
            handle.write(str(child.pid))
    if mode in ('hang', 'child'):
        time.sleep(60)
    if mode == 'empty':
        pieces = []

    if kind == 'claude':
        emit({'type': 'stream_event', 'event': {'type': 'content_block_delta',
              'delta': {'type': 'thinking_delta', 'thinking': 'SECRET REASONING'}}})
        for index, piece in enumerate(pieces):
            emit({'type': 'stream_event', 'event': {'type': 'content_block_delta',
                  'delta': {'type': 'text_delta', 'text': piece}}})
            if mode == 'partial_hang' and index == 0:
                time.sleep(60)
            if mode == 'partial_crash' and index == 0:
                return 2
        emit({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': ''.join(pieces)}]}},
             {'type': 'result', 'subtype': 'success', 'is_error': False, 'result': ''.join(pieces),
              'session_id': session})
    elif kind == 'codex':
        if pieces:
            emit({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': reply}})
        emit({'type': 'turn.completed', 'usage': {}})
    else:
        for piece in pieces:
            emit({'type': 'message', 'role': 'assistant', 'content': piece, 'delta': True})
        emit({'type': 'result', 'status': 'success'})
    return 0
