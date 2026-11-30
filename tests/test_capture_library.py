import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from gig.capture_library import Captures, search_capture_memory
from gig.library import Library
from gig.server import make_server


class CaptureTests(unittest.TestCase):
    def test_only_manual_capture_archives_a_frame(self):
        with TemporaryDirectory() as directory, patch.object(Captures, 'inspect_next'), patch.object(
                Captures, 'describe_next'):
            server = make_server('127.0.0.1', 0, 'test-token', Path(directory) / 'library.sqlite3')
            server_thread = Thread(target=server.serve_forever, daemon=True)
            server_thread.start()
            root = f'http://127.0.0.1:{server.server_port}'

            def request(path, body=None, auth=True):
                headers = {'Authorization': 'Bearer test-token'} if auth else {}
                with urlopen(Request(root + path, data=body, headers=headers), timeout=5) as response:
                    return response.status, response.read()

            try:
                jpeg = b'\xff\xd8synthetic-frame\xff\xd9'
                self.assertEqual(request('/frame/reading', jpeg), (204, b''))
                self.assertEqual(json.loads(request('/captures')[1]), [])
                with self.assertRaises(HTTPError) as unauthorized:
                    request('/captures', auth=False)
                self.assertEqual(unauthorized.exception.code, 401)

                capture = json.loads(request('/captures', b'{}')[1])
                self.assertEqual(capture['status'], 'pending')
                self.assertEqual(request(f"/captures/{capture['id']}")[1], jpeg)
                request('/privacy', b'{"paused":true,"device":"camera"}')
                with self.assertRaises(HTTPError) as paused:
                    request('/captures', b'{}')
                self.assertEqual(paused.exception.code, 423)
                self.assertEqual(len(json.loads(request('/captures')[1])), 1)
            finally:
                server.shutdown()
                server.server_close()
                server_thread.join(timeout=5)

    def test_ask_gig_captures_the_live_frame_by_text_and_voice(self):
        with TemporaryDirectory() as directory, patch.object(Captures, 'inspect_next'), patch.object(
                Captures, 'describe_next'), patch(
                    'gig.server.decode_microphone'), patch(
                    'gig.server.transcribe_conversation', return_value='Hey GIG, take a picture.'), patch(
                    'gig.server.synthesize_assistant', return_value=b'voice-confirmation'):
            server = make_server('127.0.0.1', 0, 'test-token', Path(directory) / 'library.sqlite3')
            server_thread = Thread(target=server.serve_forever, daemon=True)
            server_thread.start()
            root = f'http://127.0.0.1:{server.server_port}'

            def request(path, body=None, **extra_headers):
                headers = {'Authorization': 'Bearer test-token',
                           'X-GIG-Conversation': 'hey-gig-shared', **extra_headers}
                with urlopen(Request(root + path, data=body, headers=headers), timeout=5) as response:
                    return response.read()

            command = b'{"command":"Capture the frame."}'
            jpeg = b'\xff\xd8first-camera-frame\xff\xd9'
            newer = b'\xff\xd8newer-camera-frame\xff\xd9'
            try:
                missing = json.loads(request('/assistant/text', command))
                self.assertNotIn('capture', missing)
                self.assertIn('live camera frame', missing['answer'])

                request('/frame/reading', jpeg)
                typed = json.loads(request('/assistant/text', command))
                self.assertEqual(typed['capture'], 1)
                self.assertEqual(request('/captures/1'), jpeg)

                request('/frame/reading', newer)
                privacy = json.loads(request('/privacy'))
                spoken = json.loads(request('/assistant/tablet-voice', b'sample voice', **{
                    'X-GIG-Privacy-Epoch': privacy['microphone_epoch']}))
                self.assertEqual(spoken['capture'], 2)
                self.assertEqual(request('/captures/2'), newer)
                self.assertIn('audio', spoken)
                history = json.loads(request('/assistant/history'))
                self.assertEqual(history[-1]['action']['capture'], 2)

                request('/privacy', b'{"paused":true,"device":"camera"}')
                denied = json.loads(request('/assistant/text', command))
                self.assertEqual(denied['answer'], 'The camera is paused.')
                request('/privacy', b'{"paused":false,"device":"camera"}')
                old = json.loads(request('/assistant/text', command))
                self.assertNotIn('capture', old)
                self.assertEqual(len(json.loads(request('/captures'))), 2)
            finally:
                server.shutdown()
                server.server_close()
                server_thread.join(timeout=5)

    def test_pdf_keeps_capture_order_and_indexes_photo_evidence(self):
        with TemporaryDirectory() as directory:
            library = Library(Path(directory) / 'library.sqlite3')
            captures = Captures(library)
            first = captures.add(b'first original')
            second = captures.add(b'second original')
            with patch('gig.capture_library.image_quality', return_value='clear'), patch(
                'gig.capture_library.read_qr', return_value={'text': ''}), patch(
                    'gig.capture_library.inspect_page', return_value={'jpeg': 'cGFnZQ=='}), patch(
                        'gig.capture_library.recognize', return_value=('eng', [{'text': 'honeycrisp'}])), patch(
                            'gig.capture_library.answer_frame', return_value='An apple on a white desk'):
                captures.inspect_next(lambda: False)
                self.assertEqual(captures.snapshot()[-1]['status'], 'pending')
                captures.inspect_next(lambda: True)
                captures.inspect_next(lambda: True)
                captures.describe_next(lambda: True)

            ordered = [second['id'], first['id']]
            with patch('gig.capture_library.searchable_document', return_value=(b'%PDF-1.5', ['', ''])) as pdf:
                result = captures.create_pdf(ordered, 'photo')
            pdf.assert_called_once_with([b'second original', b'first original'], layout='sparse',
                                        page_languages=['eng', 'eng'])
            self.assertEqual(result['pages'], 2)
            matches = {hit['capture']: hit for hit in search_capture_memory(library, 'honeycrisp')}
            self.assertEqual(matches[first['id']]['pdf_pages'], [{'document': result['document'], 'page': 2}])
            self.assertIn('apple', search_capture_memory(library, 'apple')[0]['description'])

            with patch('gig.capture_library.inspect_page', return_value={'status': 'Show the corners.'}):
                with self.assertRaisesRegex(ValueError, 'Choose full photos'):
                    captures.create_pdf(ordered, 'document')
