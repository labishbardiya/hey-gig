"""Integration checks for the shared supervisor and connector checkpoints."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.request import Request, urlopen

from gig.library import Library
from gig.routine_flows import RoutineFlows
from gig.server import make_server
from gig.telegram_chat import TelegramChat

try:
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage
except ImportError:
    FakeMessagesListChatModel = None


@unittest.skipIf(FakeMessagesListChatModel is None, 'Install requirements-agent-tools.txt')
class SupervisorTests(unittest.TestCase):
    @patch.dict(os.environ, {'GIG_SUPERVISOR_URL': 'http://127.0.0.1:18767/v1'})
    def test_public_review_uses_separate_agent_and_returns_receipts(self):
        from gig.supervisor import run_supervisor

        class Model(FakeMessagesListChatModel):
            def bind_tools(self, tools, **kwargs):
                return self

        def use(name, args, identifier):
            return AIMessage(content='', tool_calls=[{'name': name, 'args': args, 'id': identifier}])

        model = Model(responses=[
            use('research', {'question': 'Java 25'}, 'public_lookup'),
            use('review_public_evidence', {}, 'verify'),
            AIMessage(content='The cited source has details. Publication date is missing.'),
            AIMessage(content='Here is my final answer.'),
        ])
        directory = self.enterContext(tempfile.TemporaryDirectory())
        library = Library(Path(directory) / 'test.db')
        findings = '## Findings\n\nThe documentation is available.\n\n## Sources\n\nhttps://example.org'
        result = run_supervisor(library, None, 'Find and review public evidence on Java 25', 'app',
                                {'research': lambda _: {'answer': findings, 'research': True}}, model=model)
        self.assertIn(findings, result['answer'])
        self.assertIn('Publication date is missing.', result['answer'])
        self.assertEqual(result['tool_execution'], [{'tool': 'research', 'status': 'returned'},
                                                   {'tool': 'review_public_evidence', 'status': 'returned'}])

    def test_skill_discovery_reports_only_installed_matches(self):
        from gig.supervisor import run_supervisor

        class Model(FakeMessagesListChatModel):
            def bind_tools(self, tools, **kwargs):
                return self

        model = Model(responses=[
            AIMessage(content='', tool_calls=[{'name': 'find_installed_skills',
                                               'args': {'task': 'summarize website'},
                                               'id': 'skills'}]),
            AIMessage(content='An invented skill.'),
        ])
        directory = self.enterContext(tempfile.TemporaryDirectory())
        library = Library(Path(directory) / 'test.db')
        with patch('gig.research_escalation.discover_skills', return_value=[('god-scrape', 'Read public pages')]):
            result = run_supervisor(library, None, 'What capability fits website reading?', 'app', {}, model=model)
        self.assertIn('**god-scrape**', result['answer'])
        self.assertNotIn('invented', result['answer'])

    def test_canonical_pdf_survives_telegram_followup_and_requires_drive_approval(self):
        class Model(FakeMessagesListChatModel):
            def bind_tools(self, tools, **kwargs):
                return self

        def use(name, args, identifier):
            return AIMessage(content='', tool_calls=[{'name': name, 'args': args, 'id': identifier}])

        model = Model(responses=[
            use('documents', {'operation': 'create', 'text': 'Fixture'}, 'create1'),
            AIMessage(content='I saved that PDF.'),
            use('documents', {'operation': 'upload'}, 'upload1'),
            AIMessage(content='An approval is needed.'),
        ])
        directory = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(directory) / 'test.db'
        adapter = None

        def create_adapter(library, reply):
            nonlocal adapter
            adapter = TelegramChat(library, reply)
            return adapter

        with patch.dict(os.environ, {'GIG_SUPERVISOR': '1', 'GIG_TELEGRAM_OWNER_CHAT_ID': '12345'}), \
                patch('gig.server.TelegramChat', side_effect=create_adapter):
            server = make_server('127.0.0.1', 0, 'test', path)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        headers = {'Authorization': 'Bearer test', 'X-GIG-Conversation': 'hey-gig-shared',
                   'Content-Type': 'application/json'}
        endpoint = f'http://127.0.0.1:{server.server_port}'
        with patch('gig.supervisor.local_model', return_value=model), \
                patch('gig.telegram_chat.telegram_request') as telegram, \
                patch('gig.delivery.drive_configured', return_value=True), \
                patch('gig.delivery.upload_pdf') as upload:
            with urlopen(Request(endpoint + '/assistant/text', data=json.dumps({
                    'command': 'Make a document saying Fixture'
            }).encode(), headers=headers), timeout=10) as response:
                created = json.load(response)
            self.assertEqual(created['assistant_engine'], 'deepagents')
            self.assertEqual(created['tool_execution'], [{'tool': 'documents', 'status': 'returned'}])
            adapter.process('fixture', {'update_id': 1, 'message': {
                'chat': {'type': 'private', 'id': 12345}, 'text': 'Put the one you just made on Drive'
            }})
            self.assertIn('approve', telegram.call_args.args[2]['text'].lower())
            upload.assert_not_called()
        with urlopen(Request(endpoint + '/workspace', headers=headers), timeout=5) as response:
            state = json.load(response)
        self.assertEqual(state['deliveries'][0]['document_id'], created['pdf'])
        self.assertEqual(state['deliveries'][0]['state'], 'pending')
        self.assertEqual([turn['source'] for turn in state['conversation']], ['app', 'telegram'])
        self.assertEqual(state['conversation'][0]['action']['tool_execution'],
                         [{'tool': 'documents', 'status': 'returned'}])

    def test_music_draft_resumes_from_checkpoint_after_reopening_backend(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(directory) / 'test.db'
        gateway = Mock()
        gateway.spotify_status.return_value = ('needs_setup', '')
        flows = RoutineFlows(Library(path), lambda: None, gateway)
        uri = 'spotify:playlist:0123456789abcdefghijkl'
        prepared = flows.command('prepare', 'Study', [{'kind': 'music', 'media': uri}])
        self.assertEqual(prepared['routine_draft']['state'], 'waiting')
        self.assertEqual(flows.command('resume', 'Study', None)['routine_draft']['state'], 'waiting')

        gateway.spotify_status.return_value = ('ready', '')
        reopened = RoutineFlows(Library(path), lambda: None, gateway)
        resumed = reopened.command('resume', 'Study', None)
        self.assertEqual(resumed['routine_draft']['state'], 'ready')
        gateway.play_spotify.assert_not_called()
        answer = reopened.command('run', 'Study', None)['answer']
        self.assertIn('sent playback request', answer)
        gateway.play_spotify.assert_called_once_with(uri)
