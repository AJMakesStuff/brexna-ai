import base64
import json
import os
import re
import threading
import time
import unittest
import uuid
from unittest.mock import patch

from app import app, database, registry
from helpers import CLITestCase


class ChatCase(CLITestCase):
    def setUp(self):
        super().setUp()
        original = app.extensions['providers']
        self.addCleanup(app.extensions.__setitem__, 'providers', original)
        app.config.update(TESTING=True, DATABASE=str(self.root / 'chat.db'))
        self.use()
        self.client = app.test_client()
        self.body = dict(message='Hello', sessionId=str(uuid.uuid4()), personality='brexna',
                         timezone='Australia/Brisbane', provider='claude')

    def use(self, **options):
        app.extensions['providers'] = self.manager(**options)
        return app.extensions['providers']

    def send(self, **changes):
        return self.client.post('/chat', json={**self.body, **changes})

    def rows(self, table):
        db = database()
        try:
            return db.execute(f'SELECT * FROM {table}').fetchall()
        finally:
            db.close()

    def history(self):
        return json.loads(self.rows('conversations')[0][1])

    def argument(self, call, name):
        return call['argv'][call['argv'].index(name) + 1]


class BasicTests(ChatCase):
    def test_page_and_health(self):
        page = self.client.get('/')
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'provider-settings-modal', page.data)
        self.assertEqual(self.client.get('/health').json, {'status': 'ok'})

    def test_validation(self):
        for body in [None, [], {}, {**self.body, 'message': 3}, {**self.body, 'sessionId': 'bad'},
                     {**self.body, 'personality': []}, {**self.body, 'provider': 'bash'},
                     {**self.body, 'provider': 5}, {**self.body, 'model': '--dangerously-skip-permissions'},
                     {**self.body, 'model': 'a; rm -rf /'}, {**self.body, 'model': ['x']},
                     {**self.body, 'reasoningEffort': 'extreme'}, {**self.body, 'requestId': 'nope'},
                     {**self.body, 'message': 'x' * 16001}]:
            with self.subTest(body=str(body)[:120]):
                self.assertEqual(self.client.post('/chat', json=body).status_code, 400)
        self.assertEqual(self.calls('claude'), [])

    def test_longest_non_english_message_is_accepted(self):
        for ascii_only in (False, True):
            body = {**self.body, 'sessionId': str(uuid.uuid4()), 'message': '\U0001F44B' * 16000}
            response = self.client.post('/chat', data=json.dumps(body, ensure_ascii=ascii_only).encode(),
                                        content_type='application/json')
            self.assertEqual(response.status_code, 200)

    def test_oversized_request_gets_a_json_error(self):
        response = self.send(padding='x' * 300000)
        self.assertEqual(response.status_code, 413)
        self.assertIn('error', response.json)

    def test_successful_reply_clears_a_stale_sign_in_warning(self):
        self.control('claude', 'logged_out')
        self.assertFalse(self.client.get('/api/providers/claude').json['authenticated'])
        self.control('claude')
        self.assertEqual(self.send().status_code, 200)
        self.assertTrue(self.client.get('/api/providers/claude').json['authenticated'])

    def test_successful_response_for_each_provider(self):
        for provider in ('claude', 'codex', 'gemini'):
            with self.subTest(provider=provider):
                response = self.send(provider=provider, sessionId=str(uuid.uuid4()))
                self.assertEqual(response.json, {'response': 'Hello there'})

    def test_personality_timezone_and_unicode(self):
        self.control('claude', reply='Café ☕ 👋\nsecond line')
        response = self.send(message='Grüße 👋\nnext line')
        self.assertEqual(response.json['response'], 'Café ☕ 👋\nsecond line')
        call = self.calls('claude')[0]
        system = self.argument(call, '--system-prompt')
        self.assertIn('Brexna', system)
        self.assertIn('+10:00', system)
        self.assertIn('Australia/Brisbane', system)
        self.assertEqual(call['stdin'], 'Grüße 👋\nnext line')
        self.send(timezone='Invalid/Zone', sessionId=str(uuid.uuid4()))
        self.assertIn('+00:00', self.argument(self.calls('claude')[1], '--system-prompt'))

    def test_user_text_is_never_an_argument_and_mentions_are_neutralised(self):
        message = '$(touch /tmp/pwned); `id` && read @/etc/passwd'
        self.send(message=message)
        call = self.calls('claude')[0]
        self.assertNotIn(message, ' '.join(call['argv']))
        self.assertNotIn('@', call['stdin'])
        self.assertIn('$(touch /tmp/pwned)', call['stdin'])
        self.assertEqual(self.history()[0]['content'], message)

    def test_no_provider_installed(self):
        self.use(paths={kind: str(self.root / 'missing') for kind in self.paths})
        response = self.send(provider=None)
        self.assertEqual(response.status_code, 503)
        self.assertIn('No supported AI CLI is installed', response.json['error'])


class ConversationTests(ChatCase):
    def test_native_resume_and_isolation(self):
        for provider in ('claude', 'codex', 'gemini'):
            with self.subTest(provider=provider):
                body = {'provider': provider, 'sessionId': str(uuid.uuid4())}
                self.send(**body)
                self.send(**body, message='Again')
                first, second = self.calls(provider)[-2:]
                self.assertTrue('--resume' in second['argv'] or 'resume' in second['argv'])
                self.assertNotIn('Hello there', second['stdin'])
                self.assertIn('Again', second['stdin'])
                self.send(provider=provider, sessionId=str(uuid.uuid4()))
                other = self.calls(provider)[-1]
                self.assertFalse({'resume', '--resume'} & set(other['argv']))
                self.assertEqual(other['stdin'], 'Hello')
        sessions = [row[2] for row in self.rows('native_sessions')]
        self.assertEqual(len(sessions), len(set(sessions)))

    def test_resume_uses_the_stored_session(self):
        self.send()
        stored = self.rows('native_sessions')[0][2]
        self.assertEqual(self.argument(self.calls('claude')[0], '--session-id'), stored)
        self.send()
        self.assertEqual(self.argument(self.calls('claude')[1], '--resume'), stored)

    def test_history_is_reconstructed_without_resume(self):
        self.use(resume=False)
        self.send(message='Remember blue')
        self.send(message='What colour?')
        second = self.calls('claude')[1]
        self.assertIn('Remember blue', second['stdin'])
        self.assertIn('Hello there', second['stdin'])
        self.assertIn('--no-session-persistence', second['argv'])
        self.assertEqual(self.rows('native_sessions'), [])

    def test_provider_switch_transfers_history(self):
        self.send(message='Remember blue')
        self.send(provider='gemini', message='What colour?')
        call = self.calls('gemini')[0]
        self.assertNotIn('--resume', call['argv'])
        self.assertIn('Remember blue', call['stdin'])
        self.assertEqual(self.rows('native_sessions')[0][1], 'gemini')
        self.send(message='And now?')
        back = self.calls('claude')[-1]
        self.assertNotIn('--resume', back['argv'])
        self.assertIn('What colour?', back['stdin'])

    def test_model_change_starts_a_new_session(self):
        self.send()
        self.send(model='opus')
        self.assertNotIn('--resume', self.calls('claude')[1]['argv'])

    def test_personalities_have_separate_conversations(self):
        from personalities import PERSONALITIES
        with patch.dict(PERSONALITIES, {'luna': {'name': 'Luna', 'preamble': 'You are Luna.'}}):
            self.send(message='Remember blue')
            self.send(personality='luna')
        call = self.calls('claude')[1]
        self.assertNotIn('Remember blue', call['stdin'])
        self.assertNotIn('--resume', call['argv'])
        self.assertIn('You are Luna.', self.argument(call, '--system-prompt'))
        self.assertEqual(len(self.rows('conversations')), 2)

    def test_failed_resume_retries_once_with_history(self):
        self.send(message='Remember blue')
        self.control('claude', 'resume_fail')
        self.assertEqual(self.send(message='Colour?').status_code, 200)
        calls = self.calls('claude')
        self.assertEqual(len(calls), 3)
        self.assertIn('--resume', calls[1]['argv'])
        self.assertNotIn('--resume', calls[2]['argv'])
        self.assertIn('Remember blue', calls[2]['stdin'])
        self.assertEqual(len(self.history()), 4)

    def test_failures_do_not_save_history(self):
        self.send()
        for mode in ('auth', 'crash', 'empty', 'partial_crash'):
            self.control('claude', mode)
            self.assertGreaterEqual(self.send().status_code, 400)
            self.assertEqual(len(self.history()), 2)
            self.assertEqual(self.rows('native_sessions'), [])
            self.control('claude')
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(len(self.history()), 4)

    def test_legacy_history_is_converted(self):
        db = database()
        with db:
            db.execute('INSERT INTO conversations VALUES (?, ?, ?)',
                       (self.body['sessionId'] + ':brexna', json.dumps([
                           {'role': 'user', 'parts': [{'text': 'Remember blue'}]},
                           {'role': 'model', 'parts': [{'text': 'Understood'}]}]), time.time()))
        db.close()
        self.assertEqual(self.send().status_code, 200)
        self.assertIn('Remember blue', self.calls('claude')[0]['stdin'])
        self.assertEqual(self.history()[:2], [
            {'role': 'user', 'content': 'Remember blue'}, {'role': 'assistant', 'content': 'Understood'}])

    def test_context_expires_after_a_day(self):
        self.send(message='Remember blue')
        session = self.rows('native_sessions')[0][2]
        workspace = str(app.extensions['providers'].directory('claude'))
        transcript = (self.root / 'home/.claude/projects' / re.sub(r'[^A-Za-z0-9]', '-', workspace)
                      / f'{session}.jsonl')
        transcript.parent.mkdir(parents=True)
        transcript.write_text('{}')
        db = database()
        with db:
            db.execute('UPDATE conversations SET updated = ?', (time.time() - 90000,))
            db.execute('UPDATE native_sessions SET updated = ?', (time.time() - 90000,))
        db.close()
        self.send(message='Colour?')
        call = self.calls('claude')[1]
        self.assertEqual(call['stdin'], 'Colour?')
        self.assertNotIn('--resume', call['argv'])
        self.assertFalse(transcript.exists())

    def test_context_is_bounded_to_twenty_exchanges(self):
        for number in range(23):
            self.assertEqual(self.send(message=f'message-{number:02}').status_code, 200)
        self.assertEqual(len(self.history()), 40)
        last = self.calls('claude')[-1]
        self.assertNotIn('--resume', last['argv'])
        self.assertNotIn('message-01', last['stdin'])
        self.assertIn('message-02', last['stdin'])
        self.assertEqual(self.rows('native_sessions'), [])


class StreamingTests(ChatCase):
    def events(self, response):
        events = []
        for block in response.get_data(as_text=True).split('\n\n'):
            if block.startswith('event: '):
                kind, data = block.split('\n', 1)
                events.append((kind[7:], json.loads(data[6:])))
        return events

    def test_streaming(self):
        for provider, deltas in (('claude', 2), ('gemini', 2), ('codex', 1)):
            with self.subTest(provider=provider):
                response = self.client.post('/chat/stream', json={**self.body, 'provider': provider})
                self.assertEqual(response.mimetype, 'text/event-stream')
                events = self.events(response)
                self.assertEqual([kind for kind, _ in events], ['start'] + ['delta'] * deltas + ['done'])
                self.assertEqual(''.join(data['text'] for kind, data in events if kind == 'delta'), 'Hello there')
                self.assertNotIn('SECRET', response.get_data(as_text=True))
        self.assertEqual(registry.requests, {})

    def test_stream_error_is_sanitised_and_not_saved(self):
        self.control('claude', 'secret')
        response = self.client.post('/chat/stream', json=self.body)
        text = response.get_data(as_text=True)
        self.assertEqual(self.events(response)[-1][0], 'error')
        self.assertNotIn('sk-secret', text)
        self.assertNotIn('Traceback', text)
        self.assertEqual(self.rows('conversations'), [])

    def test_stream_validation_uses_status_codes(self):
        self.assertEqual(self.client.post('/chat/stream', json={}).status_code, 400)

    def start_hanging(self, **changes):
        request_id = str(uuid.uuid4())
        result = {}

        def run():
            result['response'] = app.test_client().post('/chat', json={**self.body, 'requestId': request_id, **changes})
        thread = threading.Thread(target=run)
        count = len(self.calls('claude'))
        thread.start()
        deadline = time.time() + 10
        while len(self.calls('claude')) == count:
            self.assertLess(time.time(), deadline)
            time.sleep(0.02)
        return request_id, thread, result

    def test_cancellation(self):
        self.control('claude', 'hang')
        request_id, thread, result = self.start_hanging()
        self.assertEqual(self.client.post('/chat/cancel', json={'requestId': request_id}).json, {'cancelled': True})
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result['response'].status_code, 409)
        self.assertEqual(self.rows('conversations'), [])
        self.assertEqual(self.client.post('/chat/cancel', json={'requestId': request_id}).status_code, 404)
        self.assertEqual(self.client.post('/chat/cancel', json={}).status_code, 400)
        self.control('claude')
        self.assertEqual(self.send().status_code, 200)

    def test_closing_the_stream_stops_the_process(self):
        self.control('claude', 'partial_hang')
        response = self.client.post('/chat/stream', json=self.body, buffered=False)
        for chunk in response.response:
            if b'event: delta' in (chunk.encode() if isinstance(chunk, str) else chunk):
                break
        pid = self.calls('claude')[0]['pid']
        response.close()
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        self.assertEqual(self.rows('conversations'), [])
        self.assertEqual(registry.requests, {})

    def test_concurrent_requests(self):
        self.use(max_concurrent=2)
        self.control('claude', 'hang')
        first = self.start_hanging()
        same = self.send()
        self.assertEqual(same.status_code, 409)
        self.assertIn('already being generated', same.json['error'])
        second = self.start_hanging(sessionId=str(uuid.uuid4()))
        third = self.send(sessionId=str(uuid.uuid4()))
        self.assertEqual(third.status_code, 429)
        for request_id, thread, _ in (first, second):
            self.client.post('/chat/cancel', json={'requestId': request_id})
            thread.join(10)
        self.control('claude')
        self.assertEqual(self.send().status_code, 200)

    def test_timeout(self):
        manager = self.use()
        manager.discover()
        manager.settings.timeout = 1
        self.control('claude', 'hang')
        response = self.send()
        self.assertEqual(response.status_code, 504)
        self.assertEqual(self.rows('conversations'), [])


class ProviderEndpointTests(ChatCase):
    def test_discovery_and_models(self):
        data = self.client.get('/api/providers').json
        self.assertEqual({item['id'] for item in data['providers']}, {'claude', 'codex', 'gemini'})
        self.assertEqual(data['default'], 'codex')
        self.assertNotIn('private@example.com', json.dumps(data))
        models = self.client.get('/api/providers/codex/models').json
        self.assertEqual([item['id'] for item in models['models']], ['fake-codex-large'])
        self.assertTrue(models['discovery'])
        self.assertEqual(self.client.get('/api/providers/claude').json['version'], '2.9.9')
        self.assertEqual(self.client.get('/api/providers/bash').status_code, 404)
        self.assertEqual(self.client.get('/api/providers/bash/models').status_code, 404)

    def test_connection_test(self):
        response = self.client.post('/api/providers/claude/test', json={})
        self.assertTrue(response.json['ok'])
        self.assertEqual(self.client.get('/api/providers/claude').json['authDetail'],
                         'Connection test succeeded')
        self.control('claude', 'auth')
        response = self.client.post('/api/providers/claude/test', json={})
        self.assertEqual(response.status_code, 502)
        self.assertIn('claude auth login', response.json['error'])
        self.assertEqual(self.client.post('/api/providers/bash/test', json={}).status_code, 400)

    def test_refresh_detects_new_installations(self):
        self.use(paths={**self.paths, 'gemini': str(self.root / 'later')})
        states = lambda data: {item['id']: item['installed'] for item in data['providers']}
        self.assertFalse(states(self.client.get('/api/providers').json)['gemini'])
        later = self.root / 'later'
        later.write_text((self.root / 'gemini' / 'gemini').read_text())
        later.chmod(0o755)
        self.assertTrue(states(self.client.post('/api/providers/refresh', json={}).json)['gemini'])

    def test_browser_cannot_choose_executables(self):
        self.send(path='/bin/sh', executable='/bin/sh', args=['-c', 'id'])
        self.assertNotIn('/bin/sh', self.calls('claude')[0]['argv'])


class SecurityTests(ChatCase):
    def test_cross_site_requests_are_rejected(self):
        for headers in ({'Origin': 'https://evil.example'}, {'Origin': 'null'},
                        {'Sec-Fetch-Site': 'cross-site'}, {'Origin': 'http://localhost:9999'}):
            for path in ('/chat', '/chat/stream', '/chat/cancel', '/api/providers/refresh',
                         '/api/providers/claude/test'):
                with self.subTest(headers=headers, path=path):
                    self.assertEqual(self.client.post(path, json=self.body, headers=headers).status_code, 403)
        self.assertEqual(self.calls('claude'), [])
        self.assertEqual(self.client.post('/chat', json=self.body,
                                          headers={'Origin': 'http://localhost'}).status_code, 200)

    def test_simple_form_posts_are_rejected(self):
        for path in ('/chat', '/api/providers/refresh', '/api/providers/claude/test'):
            response = self.client.post(path, data=json.dumps(self.body), content_type='text/plain')
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.calls('claude'), [])

    def test_malformed_origin_is_rejected(self):
        response = self.client.post('/chat', json=self.body, headers={'Origin': 'http://['})
        self.assertEqual(response.status_code, 403)

    def test_dns_rebinding_and_network_clients_are_rejected(self):
        self.assertEqual(self.client.get('/api/providers', headers={'Host': 'evil.example'}).status_code, 403)
        remote = {'REMOTE_ADDR': '192.168.1.20'}
        self.assertEqual(self.client.post('/chat', json=self.body, environ_overrides=remote).status_code, 403)

    def test_access_token(self):
        self.use(access_token='correct-horse-battery')
        remote = {'REMOTE_ADDR': '192.168.1.20'}
        self.assertEqual(self.client.get('/', environ_overrides=remote).status_code, 401)
        self.assertEqual(self.client.get('/health', environ_overrides=remote).status_code, 200)
        auth = lambda token: {'Authorization': 'Basic ' + base64.b64encode(f'me:{token}'.encode()).decode()}
        self.assertEqual(self.client.get('/', headers=auth('wrong'), environ_overrides=remote).status_code, 401)
        good = self.client.post('/chat', json=self.body, headers=auth('correct-horse-battery'),
                                environ_overrides=remote)
        self.assertEqual(good.status_code, 200)

    def test_network_host_needs_a_token(self):
        from app import main
        self.use(host='0.0.0.0')
        with self.assertRaises(SystemExit), patch.object(app, 'run') as run:
            main()
        run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
