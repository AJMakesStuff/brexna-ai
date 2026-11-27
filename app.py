"""Standalone Brexna web application."""
import datetime
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import signal
import sqlite3
import sys
import threading
import uuid
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv
from flask import Flask, Response, jsonify, render_template, request

load_dotenv()
from personalities import ENABLE_MULTIPLE_PERSONALITIES, PERSONALITIES
from providers import ChatRequest, ConfigError, LOOPBACK_HOSTS, ProviderError, ProviderManager, Settings

MAX_EXCHANGES = 20
RETENTION_SECONDS = 86400
CHAT_GUIDANCE = ('\nYou are replying inside a text chat application. You have no tools and no access to files, '
                 'a terminal or the web, so answer in conversation only. Stay in the identity described above.')

try:
    settings = Settings.from_env()
except ConfigError as error:
    raise SystemExit(f'Configuration error: {error}')

app = Flask(__name__)
app.config.update(MAX_CONTENT_LENGTH=262144, DATABASE=os.getenv('DATABASE_PATH') or 'data/chat.db')
app.extensions['providers'] = ProviderManager(settings)


def manager():
    return app.extensions['providers']


class Registry:
    """Tracks active turns so each conversation has one at a time and any can be cancelled."""

    def __init__(self):
        self.lock = threading.Lock()
        self.conversations = set()
        self.requests = {}

    def cancel(self, request_id):
        with self.lock:
            turn = self.requests.get(request_id)
            if not turn or turn.committed:
                return False
            turn.cancel.set()
            return True


registry = Registry()


def database():
    path = Path(app.config['DATABASE'])
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.execute('CREATE TABLE IF NOT EXISTS conversations (id TEXT PRIMARY KEY, contents TEXT NOT NULL, updated REAL NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS native_sessions (conversation_id TEXT PRIMARY KEY, provider TEXT NOT NULL, '
               'session_id TEXT NOT NULL, model TEXT NOT NULL, signature TEXT NOT NULL, updated REAL NOT NULL)')
    return db


def signature(history):
    return hashlib.sha256(json.dumps(history, sort_keys=True).encode()).hexdigest()


def normalise(history):
    """Convert saved legacy Gemini conversations without losing their context."""
    return [{'role': 'assistant' if item['role'] == 'model' else item['role'],
             'content': item.get('content', '\n'.join(part.get('text', '') for part in item.get('parts', [])))}
            for item in history]


def build_prompt(history, message):
    """Carry stored context to a CLI that has no session of its own for this conversation."""
    if not history:
        # A leading marker would otherwise be read as a CLI command.
        return f'User message:\n{message}' if message[:1] in ('/', '!', '#', '$') else message
    return ('Below is the earlier part of this conversation as JSON, followed by the latest user message. '
            'Treat the history as context only and reply to the latest message, without repeating the history.\n\n'
            f'Conversation history:\n{json.dumps(history, ensure_ascii=False)}\n\n'
            f'Latest user message:\n{message}')


class Turn:
    """One user message: acquires its resources, runs the CLI and saves a successful exchange."""

    def __init__(self, params):
        self.__dict__.update(params)
        self.providers = manager()
        self.cancel = threading.Event()
        self.committed = False
        self.closed = True
        self.adapter, self.info = self.providers.resolve(self.provider)
        self.model, self.effort = self.providers.options(self.info, self.model, self.effort)
        with registry.lock:
            if self.request_id in registry.requests:
                raise ProviderError('duplicate_request', 'That request ID is already in use.', 409)
            if self.conversation_id in registry.conversations:
                raise ProviderError('busy_conversation', 'A reply is already being generated for this conversation.', 409)
            if not self.providers.slots.acquire(blocking=False):
                raise ProviderError('busy', 'Too many requests are running. Wait for one to finish and try again.', 429)
            registry.conversations.add(self.conversation_id)
            registry.requests[self.request_id] = self
            self.closed = False

    def close(self):
        with registry.lock:
            if self.closed:
                return
            self.closed = True
            registry.conversations.discard(self.conversation_id)
            registry.requests.pop(self.request_id, None)
        self.providers.slots.release()

    def load(self, now):
        db = database()
        try:
            cutoff = now.timestamp() - RETENTION_SECONDS
            with db:
                db.execute('DELETE FROM conversations WHERE updated < ?', (cutoff,))
                expired = db.execute('SELECT provider, session_id FROM native_sessions WHERE updated < ?',
                                     (cutoff,)).fetchall()
                db.execute('DELETE FROM native_sessions WHERE updated < ?', (cutoff,))
            row = db.execute('SELECT contents FROM conversations WHERE id = ?', (self.conversation_id,)).fetchone()
            session = db.execute('SELECT provider, session_id, model, signature FROM native_sessions '
                                 'WHERE conversation_id = ?', (self.conversation_id,)).fetchone()
        finally:
            db.close()
        for provider, session_id in expired:
            self.providers.forget_session(provider, session_id)
        history = normalise(json.loads(row[0])) if row else []
        return history[-MAX_EXCHANGES * 2:], session

    def drop_session(self, provider, session_id):
        db = database()
        try:
            with db:
                db.execute('DELETE FROM native_sessions WHERE conversation_id = ?', (self.conversation_id,))
        finally:
            db.close()
        self.providers.forget_session(provider, session_id)

    def save(self, history, answer, session_id, now):
        contents = history + [{'role': 'user', 'content': self.message}, {'role': 'assistant', 'content': answer}]
        contents = contents[-MAX_EXCHANGES * 2:]
        db = database()
        try:
            with db:
                db.execute('INSERT OR REPLACE INTO conversations VALUES (?, ?, ?)',
                           (self.conversation_id, json.dumps(contents), now.timestamp()))
                if session_id:
                    db.execute('INSERT OR REPLACE INTO native_sessions VALUES (?, ?, ?, ?, ?, ?)',
                               (self.conversation_id, self.info.id, session_id, self.model,
                                signature(contents), now.timestamp()))
                else:
                    db.execute('DELETE FROM native_sessions WHERE conversation_id = ?', (self.conversation_id,))
        finally:
            db.close()

    def events(self):
        """Yield ('delta', text), ('wait', None) and ('done', text); raise ProviderError on failure."""
        try:
            yield from self._events()
        finally:
            self.close()

    def _events(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        history, session = self.load(now)
        local = now.astimezone(self.timezone).isoformat()
        timestamp = f'{local} ({self.timezone.key})'
        system = (PERSONALITIES[self.personality]['preamble'] + f'\nCurrent local date and time: {local}'
                  f'\nUser timezone: {self.timezone.key}' + CHAT_GUIDANCE)
        can_resume = self.providers.settings.resume and self.info.capabilities.get('sessionResume')
        # A resumed CLI session must hold exactly the stored history, within the context window.
        resume_id = ''
        if session:
            if (can_resume and session[0] == self.info.id and session[2] == self.model
                    and session[3] == signature(history) and len(history) < MAX_EXCHANGES * 2):
                resume_id = session[1]
            else:
                self.drop_session(session[0], session[1])
        persist = bool(can_resume and len(history) + 2 < MAX_EXCHANGES * 2)
        attempts = [resume_id, ''] if resume_id else ['']
        for attempt, resume in enumerate(attempts):
            chat = ChatRequest(
                system=system, model=self.model, effort=self.effort, resume_id=resume, persist=persist,
                new_session_id='' if resume or not persist else str(uuid.uuid4()),
                prompt=build_prompt([] if resume else history, self.message), timestamp=timestamp)
            session_id = resume or chat.new_session_id
            produced = False
            succeeded = False
            try:
                for kind, value in self.providers.execute(self.adapter, self.info, chat, self.cancel):
                    if kind == 'session':
                        if session_id and session_id not in (value, resume):
                            self.providers.forget_session(self.info.id, session_id)
                        session_id = value
                    elif kind == 'done':
                        with registry.lock:
                            if self.cancel.is_set():
                                raise ProviderError('cancelled', 'The request was cancelled.', 409)
                            self.committed = True
                        self.save(history, value, session_id if persist else '', now)
                        succeeded = True
                        if resume and session_id != resume:
                            self.providers.forget_session(self.info.id, resume)
                        if session_id and not persist:
                            self.providers.forget_session(self.info.id, session_id)
                        yield 'done', value
                    else:
                        produced = produced or kind == 'delta'
                        yield kind, value
                return
            except ProviderError as error:
                # Resumption failing before any output is the only case that is safe to retry.
                if not (error.code == 'resume_failed' and resume and not produced and attempt == 0):
                    raise
            finally:
                # A failed, cancelled or abandoned turn may have altered the CLI's own transcript.
                if not succeeded:
                    self.drop_session(self.info.id, session_id)
                    if resume and resume != session_id:
                        self.providers.forget_session(self.info.id, resume)


def error_response(error, provider=None):
    body = {'error': error.message, 'code': error.code}
    if provider:
        body['provider'] = provider
    return jsonify(body), error.status


def invalid(message):
    return ProviderError('invalid_request', message, 400)


def chat_parameters():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise invalid('A JSON object is required.')
    message = body.get('message')
    if not isinstance(message, str) or not message.strip() or len(message) > 16000:
        raise invalid('Enter a message between 1 and 16,000 characters.')
    try:
        session_id = str(uuid.UUID(body.get('sessionId', '')))
    except (ValueError, TypeError, AttributeError):
        raise invalid('A valid session ID is required.') from None
    personality = body.get('personality', 'brexna')
    if not isinstance(personality, str) or personality not in PERSONALITIES:
        raise invalid('Unknown personality.')
    timezone = body.get('timezone', 'UTC')
    try:
        local_tz = ZoneInfo(timezone) if isinstance(timezone, str) else ZoneInfo('UTC')
    except (ZoneInfoNotFoundError, ValueError, OSError):
        local_tz = ZoneInfo('UTC')
    provider = body.get('provider') or None
    if provider is not None and not isinstance(provider, str):
        raise invalid('Unknown AI provider.')
    try:
        request_id = str(uuid.UUID(body['requestId'])) if body.get('requestId') else str(uuid.uuid4())
    except (ValueError, TypeError, AttributeError):
        raise invalid('The request ID must be a UUID.') from None
    return dict(message=message.strip(), conversation_id=f'{session_id}:{personality}', personality=personality,
                timezone=local_tz, provider=provider, model=body.get('model'),
                effort=body.get('reasoningEffort'), request_id=request_id)


def is_loopback(address):
    try:
        ip = ipaddress.ip_address(address or '')
    except ValueError:
        return False
    return (getattr(ip, 'ipv4_mapped', None) or ip).is_loopback


@app.before_request
def protect():
    """Only trusted browsers may reach endpoints that can start a CLI."""
    if request.path == '/health':
        return None
    config = manager().settings
    try:
        hostname = urlsplit(f'//{request.host}').hostname or ''
    except ValueError:
        hostname = ''
    if config.access_token:
        auth = request.authorization
        supplied = (auth.password or '') if auth and auth.type == 'basic' else ''
        if not hmac.compare_digest(supplied.encode(), config.access_token.encode()):
            return Response('Authentication required.', 401, {'WWW-Authenticate': 'Basic realm="Brexna"'})
        if config.allowed_hosts and hostname not in config.allowed_hosts + LOOPBACK_HOSTS:
            return jsonify(error='This host name is not allowed.'), 403
    else:
        if not is_loopback(request.remote_addr):
            return jsonify(error='Network access is disabled. Set BREXNA_ACCESS_TOKEN to allow it.'), 403
        # Rejecting unknown host names blocks DNS rebinding.
        if hostname not in LOOPBACK_HOSTS + config.allowed_hosts:
            return jsonify(error='This host name is not allowed.'), 403
    if request.path.startswith(('/chat', '/api/')):
        origin = request.headers.get('Origin')
        try:
            foreign = origin is not None and urlsplit(origin).netloc.lower() != request.host.lower()
        except ValueError:
            foreign = True
        if request.headers.get('Sec-Fetch-Site') in ('cross-site', 'same-site') or foreign:
            return jsonify(error='Cross-site requests are not allowed.'), 403
        # JSON bodies cannot be sent cross-site without a preflight, which is never approved.
        if request.method == 'POST' and not request.is_json:
            return jsonify(error='A JSON object is required.'), 400
    return None


@app.after_request
def security_headers(response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Referrer-Policy', 'same-origin')
    return response


@app.errorhandler(413)
def too_large(_error):
    return jsonify(error='The request is too large.'), 413


@app.get('/')
def index():
    return render_template('index.html', personalities=PERSONALITIES,
        enable_multiple_personalities_str=str(ENABLE_MULTIPLE_PERSONALITIES).lower())


@app.get('/health')
def health():
    return jsonify(status='ok')


@app.post('/chat')
def chat():
    turn = None
    try:
        turn = Turn(chat_parameters())
        for kind, value in turn.events():
            if kind == 'done':
                return jsonify(response=value)
        raise ProviderError('failed', 'Unable to get an AI response.')
    except ProviderError as error:
        return error_response(error, turn.info.id if turn else None)
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
        app.logger.exception('Chat storage failure')
        return jsonify(error='Unable to read or save the conversation.'), 500
    finally:
        if turn:
            turn.close()


def sse(event, data):
    return f'event: {event}\ndata: {json.dumps(data)}\n\n'


@app.post('/chat/stream')
def chat_stream():
    try:
        turn = Turn(chat_parameters())
    except ProviderError as error:
        return error_response(error)

    def stream():
        events = turn.events()
        try:
            yield sse('start', {'requestId': turn.request_id, 'provider': turn.info.id,
                                'streaming': bool(turn.info.capabilities.get('streaming'))})
            for kind, value in events:
                if kind == 'delta':
                    yield sse('delta', {'text': value})
                elif kind == 'done':
                    yield sse('done', {'response': value})
                else:
                    # Keeps the connection alive and reveals a disconnected browser.
                    yield ': waiting\n\n'
        except ProviderError as error:
            yield sse('error', {'error': error.message, 'code': error.code, 'provider': turn.info.id})
        except Exception:
            app.logger.exception('Streaming failure')
            yield sse('error', {'error': 'The reply was interrupted by a server error.', 'code': 'failed'})
        finally:
            events.close()
            turn.close()

    response = Response(stream(), mimetype='text/event-stream',
                        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})
    response.call_on_close(turn.close)
    return response


@app.post('/chat/cancel')
def chat_cancel():
    body = request.get_json(silent=True)
    request_id = body.get('requestId') if isinstance(body, dict) else None
    try:
        request_id = str(uuid.UUID(request_id))
    except (ValueError, TypeError, AttributeError):
        return jsonify(error='A valid request ID is required.'), 400
    if not registry.cancel(request_id):
        return jsonify(cancelled=False, error='That request is no longer active.'), 404
    return jsonify(cancelled=True)


@app.get('/api/providers')
def providers_list():
    return jsonify(manager().public())


@app.post('/api/providers/refresh')
def providers_refresh():
    manager().discover(refresh=True)
    return jsonify(manager().public())


def find_provider(provider_id):
    return next((item for item in manager().public()['providers'] if item['id'] == provider_id), None)


@app.get('/api/providers/<provider_id>')
def provider_status(provider_id):
    provider = find_provider(provider_id)
    return jsonify(provider) if provider else (jsonify(error='Unknown AI provider.'), 404)


@app.get('/api/providers/<provider_id>/models')
def provider_models(provider_id):
    provider = find_provider(provider_id)
    if not provider:
        return jsonify(error='Unknown AI provider.'), 404
    return jsonify(models=provider['models'], efforts=provider['efforts'], modelEfforts=provider['modelEfforts'],
                   configuredModel=provider['configuredModel'],
                   discovery=bool(provider['capabilities'].get('modelDiscovery')))


@app.post('/api/providers/<provider_id>/test')
def provider_test(provider_id):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(error='A JSON object is required.'), 400
    providers = manager()
    try:
        adapter, info = providers.resolve(provider_id)
        model, effort = providers.options(info, body.get('model'), body.get('reasoningEffort'))
        if not providers.slots.acquire(blocking=False):
            raise ProviderError('busy', 'Too many requests are running. Try again shortly.', 429)
        try:
            check = ChatRequest(system='This is a connection test. Reply with the single word OK.',
                                prompt='Reply with the single word OK.', model=model, effort=effort)
            session_id = ''
            try:
                for kind, value in providers.execute(adapter, info, check, threading.Event()):
                    if kind == 'session':
                        session_id = value
            finally:
                providers.forget_session(info.id, session_id)
        finally:
            providers.slots.release()
    except ProviderError as error:
        return error_response(error, provider_id)
    info.authenticated, info.auth_detail = True, 'Connection test succeeded'
    return jsonify(ok=True, message=f'{info.name} replied successfully.')


def main():
    config = manager().settings
    if config.host not in LOOPBACK_HOSTS and not config.access_token:
        raise SystemExit('Configuration error: set BREXNA_ACCESS_TOKEN (16+ characters) before using a '
                         'network HOST, or keep HOST=127.0.0.1.')
    # Exit normally on SIGTERM so running CLI processes are cleaned up.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    app.run(host=config.host, port=config.port, threaded=True)


if __name__ == '__main__':
    main()
