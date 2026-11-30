import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gig.library import Library
from gig.telegram_chat import TelegramChat
from gig.telegram_contacts import ContactOutbox


class TelegramContactsTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.library = Library(Path(folder) / 'workspace.sqlite3')
        self.outbox = ContactOutbox(self.library)
        self.contact = {'type': 'private', 'id': 456, 'first_name': 'Asha', 'username': 'asha_test'}

    def test_same_bot_accepts_start_and_stop_without_exposing_workspace(self):
        assistant = Mock()
        with patch('gig.telegram_chat.paired_telegram_chat', return_value='123'), \
                patch('gig.telegram_chat.telegram_request') as telegram:
            adapter = TelegramChat(self.library, assistant)
            adapter.contacts = self.outbox
            for identifier, text in enumerate(['/start invite', 'List private scans', '/stop'], 1):
                adapter.process('test-token', {'update_id': identifier, 'message': {
                    'chat': self.contact, 'text': text,
                }})
                if identifier == 1:
                    self.assertEqual(self.outbox.resolve('@asha_test')[0], '456')
        self.assertEqual(telegram.call_count, 2)
        self.assertEqual(self.outbox.snapshot()[0], [])
        assistant.assert_not_called()

    @patch('gig.telegram_contacts.telegram_configured', return_value=True)
    def test_exact_draft_is_sent_once_and_only_after_approval(self, _configured):
        self.outbox.opt(self.contact, True)
        body = 'Class moved to 4 PM.\nSee you there.'
        draft = self.outbox.draft('Asha', body)
        send = Mock(return_value={'message_id': 42})
        self.outbox.step(send)
        send.assert_not_called()
        self.outbox.decide({'id': draft['telegram_message'], 'decision': 'approve'})
        self.outbox.step(send)
        self.outbox.step(send)
        send.assert_called_once_with('456', body)
        message = self.outbox.snapshot()[1][0]
        self.assertEqual((message['state'], message['result']), ('sent', '42'))

    @patch('gig.telegram_contacts.telegram_configured', return_value=True)
    def test_opt_out_blocks_a_queued_message(self, _configured):
        self.outbox.opt(self.contact, True)
        draft = self.outbox.draft('@asha_test', 'Test')
        self.outbox.decide({'id': draft['telegram_message'], 'decision': 'approve'})
        self.outbox.opt(self.contact, False)
        send = Mock()
        self.outbox.step(send)
        send.assert_not_called()
        self.assertEqual(self.outbox.snapshot()[1][0]['state'], 'failed')
