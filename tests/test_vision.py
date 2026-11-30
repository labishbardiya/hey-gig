import base64
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from gig.vision import (
    Frame, FrameHistory, VisionPrivacyChanged, VisionUnavailable, _Evidence,
    answer_frame, answer_live, is_camera_question, pick_live_frame,
)


JPEG = b'\xff\xd8test frame\xff\xd9'


class VisionTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.status = 200
        self.result = b'{"choices":[{"message":{"content":"A red mug."}}]}'
        test = self

        class Model(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = self.rfile.read(int(self.headers['Content-Length']))
                test.requests.append((self.path, json.loads(payload)))
                self.send_response(test.status)
                self.send_header('Location', 'https://example.invalid/redirect')
                self.end_headers()
                self.wfile.write(test.result)

            def log_message(self, *_):
                pass

        self.server = HTTPServer(('127.0.0.1', 0), Model)
        self.addCleanup(self.server.server_close)
        self.worker = threading.Thread(target=self.server.serve_forever)
        self.worker.start()
        self.addCleanup(self.worker.join)
        self.addCleanup(self.server.shutdown)

    def test_single_jpeg_and_question_sent_to_local_model(self):
        self.assertEqual(answer_frame(JPEG, ' What is this? ', port=self.server.server_port), 'A red mug.')
        path, payload = self.requests[0]
        self.assertEqual(path, '/v1/chat/completions')
        text, image = payload['messages'][1]['content']
        self.assertEqual(text['text'], 'What is this?')
        prefix, encoded = image['image_url']['url'].split(',')
        self.assertEqual(prefix, 'data:image/jpeg;base64')
        self.assertEqual(base64.b64decode(encoded), JPEG)

    def test_nvidia_authorization_failure_falls_back_to_loopback(self):
        with patch('gig.vision.read_private_value', return_value='fixture-key'), \
                patch('gig.vision.http.client.HTTPSConnection') as nvidia:
            cloud_response = nvidia.return_value.getresponse.return_value.__enter__.return_value
            cloud_response.status = 403
            answer = answer_frame(JPEG, 'What is this?', port=self.server.server_port,
                                  provider='nvidia', cloud_model='google/gemma-3-4b-it')
            self.assertEqual(answer, 'A red mug.')
            request = nvidia.return_value.request.call_args.kwargs
            self.assertEqual(json.loads(request['body'])['model'], 'google/gemma-3-4b-it')
            self.assertEqual(nvidia.call_args.args[0], 'integrate.api.nvidia.com')
            self.assertEqual(nvidia.return_value.request.call_args.kwargs['headers']['Authorization'],
                             'Bearer fixture-key')
            self.assertEqual(len(self.requests), 1)
            nvidia.reset_mock()
            answer_frame(JPEG, 'What is this?', port=self.server.server_port, provider='local')
            nvidia.assert_not_called()

    def test_invalid_inputs_do_not_reach_model(self):
        for image, question in [(b'not a jpeg', 'What is this?'), (JPEG, '  '), (JPEG, 'x' * 501)]:
            with self.assertRaises(ValueError):
                answer_frame(image, question, port=self.server.server_port)
        self.assertEqual(self.requests, [])

    def test_redirect_is_rejected(self):
        self.status = 307
        with self.assertRaises(VisionUnavailable):
            answer_frame(JPEG, 'What is this?', port=self.server.server_port)
        self.assertEqual(len(self.requests), 1)


class LiveVisionTests(unittest.TestCase):
    def setUp(self):
        self.now = time.monotonic()
        self.first = Frame(self.now - .3, JPEG)
        self.second = Frame(self.now, JPEG.replace(b'test', b'next'))
        self.blur = Frame(self.now - .15, JPEG.replace(b'test', b'blur'))
        self.metric = lambda frame: {
            self.first: _Evidence(self.first, 1.4, (40,) * 16),
            self.second: _Evidence(self.second, 1.6, (85,) * 16),
        }.get(frame)

    def test_history_is_bounded_and_cleared(self):
        history = FrameHistory()
        history.add('reading', self.now - 7, JPEG)
        for index in range(30):
            history.add('reading', self.now - .4 + index / 100, JPEG + bytes([index]))
        history.add('scene', self.now, JPEG)
        self.assertEqual(len(history.recent('reading')), 12)
        self.assertEqual(len(history.recent('scene')), 1)
        history.clear()
        self.assertEqual(history.recent('reading'), ())

    def test_clear_frame_uses_one_model_call(self):
        with patch('gig.vision._assess', side_effect=self.metric), patch(
            'gig.vision._answer_evidence', return_value='ANSWER: A red mug.',
        ) as model:
            result = answer_live('What is this?', lambda: [self.first])
        self.assertEqual(result['answer'], 'A red mug.')
        self.assertEqual(result['frames_used'], 1)
        self.assertFalse(result['recaptured'])
        self.assertEqual(model.call_count, 1)

    def test_bad_latest_frame_waits_for_clearer_view(self):
        samples = iter([[self.first, self.blur], [self.first, self.blur, self.second]])
        with patch('gig.vision._assess', side_effect=self.metric), patch(
            'gig.vision._answer_evidence', return_value='ANSWER: A green book.',
        ) as model:
            result = answer_live('What is this?', lambda: next(samples))
        self.assertEqual(result['status'], 'answered')
        self.assertTrue(result['recaptured'])
        self.assertEqual(model.call_args.args[0], [self.second])

    def test_uncertainty_retries_with_distinct_frames_once(self):
        samples = iter([[self.first], [self.first, self.second]])
        with patch('gig.vision._assess', side_effect=self.metric), patch(
            'gig.vision._answer_evidence', side_effect=['NEED_MORE:', 'ANSWER: A green book.'],
        ) as model:
            result = answer_live('What is this?', lambda: next(samples))
        self.assertEqual(result['frames_used'], 2)
        self.assertTrue(result['recaptured'])
        self.assertEqual([call.args[0] for call in model.call_args_list],
                         [[self.first], [self.first, self.second]])

    def test_bad_views_abstain_without_model_call(self):
        with patch('gig.vision.RECAPTURE_SECONDS', 0), patch(
            'gig.vision._assess', side_effect=self.metric,
        ), patch('gig.vision._answer_evidence') as model:
            result = answer_live('What is this?', lambda: [self.first, self.blur])
            self.assertIsNone(pick_live_frame(lambda: [self.first, self.blur]))
        self.assertEqual(result['status'], 'needs_view')
        self.assertEqual(result['frames_used'], 0)
        model.assert_not_called()

    def test_privacy_change_discards_model_answer(self):
        active = True

        def model(*_):
            nonlocal active
            active = False
            return 'ANSWER: This answer must never be delivered.'

        with patch('gig.vision._assess', side_effect=self.metric), patch(
            'gig.vision._answer_evidence', side_effect=model,
        ), self.assertRaises(VisionPrivacyChanged):
            answer_live('What is this?', lambda: [self.first], privacy_ok=lambda: active)

    def test_camera_routing_keeps_document_and_action_commands_separate(self):
        for command in ('What am I looking at?', 'Can you read this sign?', 'Ask the camera what color it is'):
            self.assertTrue(is_camera_question(command), command)
        for command in ('What is this PDF about?', 'Send this to Telegram', 'Remind me to check the camera'):
            self.assertFalse(is_camera_question(command), command)
