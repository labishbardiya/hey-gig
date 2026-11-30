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
