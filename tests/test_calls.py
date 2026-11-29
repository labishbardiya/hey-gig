import json
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from gig.calls import Calls, CallProvider
from gig.library import Library


class CallTests(unittest.TestCase):
    def test_cancellation_uses_response_snapshot_and_normalizes_provider_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = CallProvider('fixture')
            calls = Calls(Library(Path(tmp) / 'library.sqlite3'), candidate)
            calls.draft({'mode': 'live', 'recipient': 'Fixture', 'phone': '+12025550123', 'task': 'Say hello'})
            calls.act({'id': 1, 'action': 'approve'})
            with patch.object(candidate, 'create', return_value={
                'id': 'fixture', 'status': 'queued', 'result_status': 'pending',
            }):
                calls.step(now=1)
            self.assertTrue(calls.snapshot()['calls'][0]['can_cancel'])
            calls.act({'id': 1, 'action': 'cancel'})
            with patch.object(candidate, 'cancel', return_value={
                'id': 'fixture', 'status': 'canceled', 'result_status': 'not_applicable',
            }) as cancel, patch.object(candidate, 'read') as read:
                calls.step(now=2)
            cancel.assert_called_once_with('fixture')
            read.assert_not_called()
            call = calls.snapshot()['calls'][0]
            self.assertEqual(call['status'], 'cancelled')
            self.assertFalse(call['can_cancel'])
            self.assertFalse(call['cancel_requested'])

    def test_provider_refusal_returns_current_state_and_disables_cancellation(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = CallProvider('fixture')
            calls = Calls(Library(Path(tmp) / 'library.sqlite3'), candidate)
            calls.draft({'mode': 'live', 'recipient': 'Fixture', 'phone': '+12025550123', 'task': 'Say hello'})
            calls.act({'id': 1, 'action': 'approve'})
            with patch.object(candidate, 'create', return_value={
                'id': 'fixture', 'status': 'queued', 'result_status': 'pending',
            }):
                calls.step(now=1)
            calls.act({'id': 1, 'action': 'cancel'})
            rejection = HTTPError('http://example.test/v2/calls/fixture/cancel', 409, '', {}, None)
            with patch.object(candidate, 'cancel', side_effect=rejection), patch.object(candidate, 'read', return_value={
                'id': 'fixture', 'status': 'in_progress', 'result_status': 'pending',
            }):
                calls.step(now=2)
            call = calls.snapshot()['calls'][0]
            self.assertEqual(call['status'], 'in_progress')
            self.assertIn('could not cancel', call['error'])
            self.assertFalse(call['can_cancel'])
            with self.assertRaises(ValueError):
                calls.act({'id': 1, 'action': 'cancel'})

    def test_create_retries_timeout_with_identical_request(self):
        provider = CallProvider('fixture')
        call = {'phone': '+12025550123', 'task': 'Say hello', 'request_key': 'approved-call'}
        with patch.object(provider, 'request', side_effect=[TimeoutError(), {'id': 'accepted'}]) as request:
            self.assertEqual(provider.create(call), {'id': 'accepted'})
        first, second = request.call_args_list
        self.assertEqual(first, second)
        self.assertEqual(first.args[2], 'approved-call')
        self.assertEqual(first.kwargs['timeout'], 30)

    def test_v2_contract_approval_and_status_after_restart(self):
        requests = []

        class Provider(BaseHTTPRequestHandler):
            def reply(self, code, result):
                body = json.dumps(result).encode()
                self.send_response(code)
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append((self.path, self.headers['Authorization'], self.headers['Idempotency-Key'], payload))
                self.reply(202, {'id': 'call_local_sample', 'status': 'accepted', 'result_status': 'pending'})

            def do_GET(self):
                requests.append(self.path)
                self.reply(200, {'id': 'call_local_sample', 'call_id': 'billing_sample',
                                 'status': 'completed', 'call_outcome': 'busy',
                                 'result_status': 'unavailable', 'transcript': []})

            def log_message(self, *_):
                pass

        mock = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
        thread = threading.Thread(target=mock.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(mock.server_close)
        self.addCleanup(mock.shutdown)
        with tempfile.TemporaryDirectory() as tmp:
            library = Library(Path(tmp) / 'library.sqlite3')
            client = CallProvider('fixture-key', f'http://127.0.0.1:{mock.server_port}')
            calls = Calls(library, client)
            draft = {'mode': 'live', 'recipient': 'Fixture', 'phone': '+12025550123', 'task': 'Say hello'}
            calls.draft(draft)
            calls.step(now=1)
            self.assertEqual(requests, [])
            calls.act({'id': 1, 'action': 'approve'})
            with self.assertRaises(ValueError):
                calls.act({'id': 1, 'action': 'approve'})
            calls.step(now=2)
            route, auth, key, payload = requests[0]
            self.assertEqual((route, auth, payload['phone'], payload['task']),
                             ('/v2/calls', 'Bearer fixture-key', draft['phone'], draft['task']))
            self.assertEqual(key, payload['metadata']['workflow_run_id'])
            self.assertFalse(payload['result_schema']['additionalProperties'])
            calls = Calls(library, client)
            calls.step(now=20)
            calls.step(now=40)
            self.assertEqual(len(requests), 2)
            self.assertEqual(requests[1], '/v2/calls/call_local_sample')
            call, = calls.snapshot()['calls']
            self.assertEqual((call['status'], call['outcome'], call['billing_id']),
                             ('completed', 'busy', 'billing_sample'))

    def test_demo_deny_cancel_and_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = Calls(Library(Path(tmp) / 'library.sqlite3'))
            for _ in range(3):
                calls.draft({'mode': 'demo', 'recipient': 'Test', 'task': 'Ask about office hours'})
            calls.act({'id': 1, 'action': 'deny'})
            calls.act({'id': 2, 'action': 'approve'})
            calls.act({'id': 2, 'action': 'cancel'})
            calls.act({'id': 3, 'action': 'approve'})
            for now in (1, 5, 9):
                calls.step(now=now)
            self.assertEqual([row['status'] for row in calls.snapshot()['calls']],
                             ['completed', 'cancelled', 'denied'])
            self.assertIn('simulated', calls.snapshot()['calls'][0]['transcript'])
