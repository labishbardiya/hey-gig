import json
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen

from gig.library import Library
from gig.server import make_server
from gig.telegram_chat import TelegramChat


class SharedConversationTests(unittest.TestCase):
    def test_private_chat_and_companion_share_drafts_and_history(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        path = temp + '/library.db'
        adapter = None

        def connect_telegram(library, reply):
            nonlocal adapter
            with patch.dict(os.environ, {'GIG_TELEGRAM_OWNER_CHAT_ID': '12345'}):
                adapter = TelegramChat(library, reply)
            return adapter

        with patch('gig.server.TelegramChat', side_effect=connect_telegram):
            server = make_server('127.0.0.1', 0, 'test-access-token', path)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f'http://127.0.0.1:{server.server_port}'
        headers = {'Authorization': 'Bearer test-access-token',
                   'Content-Type': 'application/json', 'X-GIG-Conversation': 'hey-gig-shared'}

        def request(path, command=None, *, payload=None):
            data = {'command': command} if command is not None else payload
            body = json.dumps(data).encode() if data is not None else None
            with urlopen(Request(url + path, data=body, headers=headers), timeout=5) as response:
                raw = response.read()
                return json.loads(raw) if raw else None

        def update(update_id, chat_id, text):
            return {'update_id': update_id, 'message': {'chat': {'type': 'private', 'id': chat_id}, 'text': text}}

        self.assertEqual(request('/assistant/text', 'Call')['pending']['field'], 'recipient')
        with patch('gig.telegram_chat.telegram_request') as provider:
            adapter.process('fake-key', update(1, 99999, 'Leave a voicemail'))
            adapter.process('fake-key', update(2, 12345, '+15555550100'))
            adapter.process('fake-key', update(2, 12345, '+15555550100'))
            provider.assert_called_once()
            self.assertIn('What should I ask', provider.call_args.args[2]['text'])
        result = request('/assistant/text', 'Confirm our appointment')
        self.assertEqual(result['call_draft']['recipient'], '+15555550100')
        turns = request('/assistant/history')
        self.assertEqual([turn['source'] for turn in turns], ['app', 'telegram', 'app'])
        self.assertEqual(turns[-1]['action']['call_draft'], result['call_draft'])

        library = Library(path)
        pdf = b'%PDF-telegram-fixture'
        document = library.add_document(pdf, 1, page_texts=['File fixture'])
        with patch('gig.telegram_chat.send_telegram') as attach, patch('gig.telegram_chat.telegram_request') as provider:
            adapter.process('fake-key', update(3, 12345, 'Can you provide me the latest PDF that you have?'))
            attach.assert_called_once_with(pdf, f'hey-gig-{document}.pdf', '12345')
            provider.assert_not_called()

        confirmed = 'https://drive.google.com/file/d/confirmed-labish/view'
        with patch('gig.telegram_chat.send_telegram') as attach, \
                patch('gig.telegram_chat.telegram_request', return_value=[]) as provider, \
                patch('gig.telegram_chat._telegram_token', return_value='fake-key'), \
                patch('gig.delivery.drive_configured', return_value=True), \
                patch('gig.delivery.upload_pdf', return_value=confirmed) as upload:
            adapter.process('fake-key', update(4, 12345, 'What are your capabilities?'))
            self.assertIn('Make a PDF with Labish written on it', provider.call_args.args[2]['text'])
            adapter.process('fake-key', update(5, 12345, 'Can you send me a PDF with Labish written on it?'))
            document = library.conversation_document('telegram')
            self.assertEqual(library.document_preview(document)[0]['text'], 'Labish')
            attach.assert_called_once_with(library.document(document), f'hey-gig-{document}.pdf', '12345')
            newer = library.add_document(b'%PDF-another', 1, page_texts=['Unrelated new PDF'])
            self.assertEqual(request('/assistant/text', f'Give me PDF {newer}')['pdf'], newer)
            adapter.process('fake-key', update(6, 12345, 'Upload that one'))
            draft = request('/workspace')['deliveries'][0]
            self.assertEqual((draft['document_id'], draft['state']), (document, 'pending'))
            adapter.step()
            upload.assert_not_called()
            self.assertNotIn(confirmed, str(provider.call_args_list))
            request('/delivery/decision', payload={'id': draft['id'], 'decision': 'approve'})
            for _ in range(30):
                adapter.deliveries.step()
                if adapter.deliveries.drive_link(document):
                    break
                time.sleep(.01)
            adapter.step()
            adapter.step()
            upload.assert_called_once_with(library.document(document), f'hey-gig-{document}.pdf')
            matching = [call for call in provider.call_args_list if call.args[1] == 'sendMessage'
                        and confirmed in call.args[2]['text']]
            self.assertEqual(len(matching), 1)
            self.assertEqual(matching[0].args[2]['chat_id'], '12345')
            adapter.process('fake-key', update(7, 12345,
                'Can you access the drive link of the last thing I posted on my Google Drive?'))
            self.assertIn('uploaded through Hey GIG', provider.call_args.args[2]['text'])
            self.assertIn(confirmed, provider.call_args.args[2]['text'])

    def test_greeting_and_pdf_requests_use_actions_instead_of_search(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        path = temp + '/library.db'
        server = make_server('127.0.0.1', 0, 'test-access-token', path)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        headers = {'Authorization': 'Bearer test-access-token', 'Content-Type': 'application/json',
                   'X-GIG-Conversation': 'hey-gig-shared'}
        url = f'http://127.0.0.1:{server.server_port}/assistant/text'

        def ask(command):
            with urlopen(Request(url, data=json.dumps({'command': command}).encode(), headers=headers),
                         timeout=5) as response:
                return json.load(response)

        library = Library(path)
        old_pdf = library.add_document(b'%PDF-test', 1, page_texts=['Old PDF mention of email'])
        with patch('gig.server.local_reply') as reply:
            self.assertIn('What’s on your mind', ask('hi')['answer'])
            self.assertEqual(ask('can you provide me the latest pdf that you have')['pdf'], old_pdf)
            with patch('gig.delivery.drive_configured', return_value=True):
                drafted = ask('can you write the word "email" on white sheet in form of pdf and then '
                              'send it on google drive and provide the link to that page')
            reply.assert_not_called()
        self.assertIn('Created PDF', drafted['answer'])
        self.assertNotIn('drive_link', drafted)
        with library.connect() as db:
            delivery = db.execute('SELECT document_id,state FROM deliveries WHERE id=?',
                                  (drafted['delivery'],)).fetchone()
            self.assertEqual(delivery['state'], 'pending')
            self.assertNotEqual(delivery['document_id'], old_pdf)
        self.assertEqual(library.document_preview(delivery['document_id'])[0]['text'], 'email')
        self.assertTrue(library.document(delivery['document_id']).startswith(b'%PDF-'))

    def test_telegram_mirror_sends_new_app_turns_to_the_paired_chat(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        library = Library(temp + '/library.db')
        library.add_turn('app', 'Historical app question', 'Historical answer')
        with patch.dict(os.environ, {'GIG_TELEGRAM_OWNER_CHAT_ID': '12345',
                                     'GIG_TELEGRAM_MIRROR_APP': '1'}):
            adapter = TelegramChat(library, None)
            with patch('gig.telegram_chat.telegram_request') as send:
                adapter.mirror_tablet_turn('test-key')
                send.assert_not_called()
                library.add_turn('telegram', 'Telegram origin', 'Already in Telegram')
                library.add_turn('app', 'New app question', 'New app answer')
                adapter.mirror_tablet_turn('test-key')
                adapter.mirror_tablet_turn('test-key')
                send.assert_called_once()
                payload = send.call_args.args[2]
                self.assertEqual(payload['chat_id'], '12345')
                self.assertIn('New app question', payload['text'])
                self.assertIn('New app answer', payload['text'])

    def test_workspace_context_recalls_related_older_turns(self):
        from gig.calls import Calls
        from gig.delivery import Deliveries
        from gig.workspace_memory import workspace_context

        temp = self.enterContext(tempfile.TemporaryDirectory())
        library = Library(temp + '/library.db')
        Calls(library)
        Deliveries(library)
        library.add_turn('telegram', 'Our project codeword is hibiscus', 'Understood.')
        for index in range(7):
            library.add_turn('app', f'Other question {index}', 'Other answer')
        context = workspace_context(library, None, 'Tell me about hibiscus')
        self.assertIn('hibiscus', context['related_older_conversation'][0]['prompt'])

    def test_workspace_context_follows_actual_scan_deliveries(self):
        from gig.delivery import Deliveries
        from gig.workspace_memory import workspace_context

        temp = self.enterContext(tempfile.TemporaryDirectory())
        library = Library(temp + '/library.db')
        delivery = Deliveries(library)
        match = library.add_document(b'PDF', 1, page_texts=['Hibiscus project'])
        unrelated = library.add_document(b'PDF', 1, page_texts=['Apple project'])
        with patch('gig.delivery.drive_configured', return_value=True):
            delivery.draft({'channel': 'drive', 'document': match})
            delivery.draft({'channel': 'drive', 'document': unrelated})
        context = workspace_context(library, None, 'Hibiscus')
        self.assertEqual(context['document_deliveries'],
                         [{'document': match, 'channel': 'drive', 'state': 'pending'}])

    def test_research_detail_belongs_to_its_activity(self):
        with tempfile.TemporaryDirectory() as temp:
            library = Library(temp + '/library.db')
            library.save_evidence('Same heading', {'sources': [{'title': 'First'}]})
            library.save_evidence('Same heading', {'sources': [{'title': 'Second'}]})
            newest, older = library.snapshot()['activity']
            self.assertEqual(library.research_for_activity(older['id'])['sources'][0]['title'], 'First')
            self.assertEqual(library.research_for_activity(newest['id'])['sources'][0]['title'], 'Second')
