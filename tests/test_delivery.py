import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from gig.delivery import Deliveries
from gig.document_commands import document_command
from gig.library import Library
from gig.messaging import MessagingError


class DeliveryTests(unittest.TestCase):
    def test_telegram_pdf_command_uses_paired_recipient_and_keeps_approval(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch('gig.delivery.telegram_configured', return_value=True), \
                patch('gig.delivery.paired_telegram_chat', return_value='12345'), \
                patch('gig.delivery.send_telegram', return_value='42') as send:
            library = Library(Path(folder) / 'db.sqlite3')
            pdf = b'%PDF-selected'
            chosen = library.add_document(pdf, 1)
            library.add_document(b'%PDF-unrelated', 1)
            deliveries = Deliveries(library)
            result = document_command(library, deliveries, 'Send that PDF to me via Telegram',
                                      active_document=chosen)
            self.assertEqual(result['focused_document'], chosen)
            drafts = deliveries.snapshot()
            self.assertEqual((drafts[0]['recipient'], drafts[0]['state']), ('12345', 'pending'))
            deliveries.step()
            send.assert_not_called()
            deliveries.decide({'id': result['delivery'], 'decision': 'approve'})
            deliveries.step()
            send.assert_called_once_with(pdf, f'hey-gig-{chosen}.pdf', '12345')

    def test_delivery_requires_approval_and_whatsapp_only_creates_handoff(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch('gig.delivery.drive_configured', return_value=True), \
                patch('gig.delivery.telegram_configured', return_value=True), \
                patch('gig.delivery.send_telegram', return_value='123') as telegram, \
                patch('gig.delivery.upload_pdf', return_value='https://drive.google.com/file/d/test/view') as upload:
            library = Library(Path(folder) / 'db.sqlite3')
            document = library.add_document(b'%PDF-test', 1)
            delivery = Deliveries(library)
            drive = {'document': document, 'channel': 'drive'}
            whats = {'document': document, 'channel': 'whatsapp', 'recipient': '+12025550123'}
            with self.assertRaises(ValueError):
                delivery.draft(whats)
            delivery.draft(drive)
            delivery.step()
            upload.assert_not_called()
            delivery.decide({'id': 1, 'decision': 'approve'})
            with self.assertRaises(ValueError):
                delivery.decide({'id': 1, 'decision': 'approve'})
            with ThreadPoolExecutor(2) as workers:
                list(workers.map(lambda _: delivery.step(), range(2)))
            upload.assert_called_once_with(b'%PDF-test', 'hey-gig-1.pdf')
            delivery.draft(whats)
            delivery.decide({'id': 2, 'decision': 'approve'})
            delivery.step()
            handoff = delivery.snapshot()[0]
            self.assertEqual(handoff['state'], 'handoff')
            self.assertTrue(handoff['result'].startswith('https://wa.me/12025550123?'))
            telegram.assert_not_called()
            draft = {'document': document, 'channel': 'telegram', 'recipient': '-10012345'}
            delivery.draft(draft)
            delivery.decide({'id': 3, 'decision': 'deny'})
            delivery.step()
            telegram.assert_not_called()
            delivery.draft(draft)
            delivery.decide({'id': 4, 'decision': 'approve'})
            delivery.step()
            telegram.assert_called_once_with(b'%PDF-test', 'hey-gig-1.pdf', '-10012345')

    def test_paired_recipient_is_drafted_and_rejection_reason_is_retained(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch('gig.delivery.telegram_configured', return_value=True), \
                patch('gig.delivery.paired_telegram_chat', return_value='12345'), \
                patch('gig.delivery.send_telegram', side_effect=MessagingError('Telegram could not find that chat.')) as send:
            library = Library(Path(folder) / 'db.sqlite3')
            document = library.add_document(b'%PDF-test', 1)
            deliveries = Deliveries(library)
            identifier = deliveries.draft({'document': document, 'channel': 'telegram', 'recipient': 'paired'})
            deliveries.step()
            send.assert_not_called()
            self.assertEqual(deliveries.snapshot()[0]['recipient'], '12345')
            deliveries.decide({'id': identifier, 'decision': 'approve'})
            deliveries.step()
            self.assertEqual(deliveries.snapshot()[0]['state'], 'failed')
            self.assertEqual(deliveries.snapshot()[0]['result'], 'Telegram could not find that chat.')
            send.assert_called_once_with(b'%PDF-test', 'hey-gig-1.pdf', '12345')
