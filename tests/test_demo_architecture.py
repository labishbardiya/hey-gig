import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen

from gig.delivery import Deliveries
from gig.document_commands import document_command
from gig.library import Library
from gig.server import make_server


class DemoArchitectureTests(unittest.TestCase):
    def test_spoken_delivery_binds_this_scan_and_reuses_confirmed_link(self):
        with TemporaryDirectory() as folder, \
                patch('gig.delivery.drive_configured', return_value=True), \
                patch('gig.delivery.telegram_configured', return_value=True), \
                patch('gig.delivery.upload_pdf', return_value='https://drive.google.com/file/d/example/view') as upload, \
                patch('gig.delivery.send_telegram', return_value='700') as send:
            library = Library(Path(folder) / 'workspace.sqlite3')
            active = library.add_document(b'%PDF-first', 1, page_texts=['Demo venue information'])
            library.add_document(b'%PDF-other', 1, page_texts=['Another scan'])
            delivery = Deliveries(library)
            draft = document_command(library, delivery, 'Upload this PDF to Drive', active_document=active)
            delivery.step()
            upload.assert_not_called()
            delivery.decide({'id': draft['delivery'], 'decision': 'approve'})
            delivery.step()
            upload.assert_called_once_with(b'%PDF-first', f'hey-gig-{active}.pdf')
            result = document_command(library, delivery, f'Get the Drive link for scan {active}')
            self.assertEqual(result['drive_link'], 'https://drive.google.com/file/d/example/view')
            result = document_command(library, delivery, f'Send scan {active} on Telegram to -10012345')
            delivery.step()
            send.assert_not_called()
            delivery.decide({'id': result['delivery'], 'decision': 'approve'})
            delivery.step()
            send.assert_called_once_with(b'%PDF-first', f'hey-gig-{active}.pdf', '-10012345')

    def test_authenticated_assistant_routes_camera_and_cited_document_memory(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'workspace.sqlite3'
            library = Library(path)
            document = library.add_document(b'%PDF-example', 2, page_texts=['Venue first', 'Rigel payment terms'])
            token = 'test-' * 8
            server = make_server('127.0.0.1', 0, token, path)
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()

            def ask(command, **extra):
                request = Request(
                    f'http://127.0.0.1:{server.server_port}/assistant/text',
                    data=json.dumps({'command': command}).encode(),
                    headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json', **extra},
                )
                with urlopen(request, timeout=4) as response:
                    return json.load(response)

            try:
                with patch('gig.server.answer_live', return_value={
                    'answer': 'Red', 'status': 'answered', 'frames_used': 1,
                }) as vision:
                    answer = ask('What color is it?', **{'X-GIG-Use-Camera': '1'})
                    self.assertEqual(answer['frames_used'], 1)
                    self.assertEqual(vision.call_count, 1)
                    answer = ask('What does this PDF say about Rigel?', **{
                        'X-GIG-Use-Camera': '1', 'X-GIG-Active-Document': str(document),
                    })
                    self.assertEqual(answer['document_sources'][0]['page'], 2)
                    self.assertEqual(answer['document_sources'][0]['document'], document)
                    self.assertEqual(vision.call_count, 1)
            finally:
                server.shutdown()
                server.server_close()
                worker.join()
