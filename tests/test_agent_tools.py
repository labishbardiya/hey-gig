import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from gig.agent_tools import build_mcp
from gig.library import Library
from gig.personal_memory import PersonalMemory, memory_command

AGENT = 'agent-00000000-0000-0000-0000-000000000001'


class PersonalMemoryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.library = Library(Path(folder.name) / 'library.sqlite3')
        self.memory = PersonalMemory(self.library)

    def test_reopen_update_and_forget(self):
        self.assertEqual(self.memory.set('spoken_language', 'हिन्दी'), {'spoken_language': 'हिन्दी'})
        reopened = PersonalMemory(Library(self.library.path))
        self.assertEqual(reopened.get('spoken_language'), 'हिन्दी')
        self.assertEqual(reopened.set('spoken_language', 'Hinglish'), {'spoken_language': 'Hinglish'})
        self.assertEqual(reopened.delete('spoken_language'), {})
        self.assertIsNone(self.memory.get('spoken_language'))

    def test_spoken_edits_update_the_same_fact_and_hide_the_value_from_history(self):
        first = memory_command(self.memory, 'Remember that my project is Terra.')
        self.assertEqual(first['history_prompt'], 'Remember my project.')
        memory_command(self.memory, 'Remember my project is Aster.')
        recalled = memory_command(self.memory, 'What’s my project?')
        self.assertIn('Aster', recalled['answer'])
        self.assertNotIn('Aster', recalled['history_answer'])
        memory_command(self.memory, 'Forget my project.')
        self.assertIsNone(memory_command(self.memory, 'What is my project?'))
        self.assertEqual(self.memory.snapshot(), {})

    def test_memory_command_rejects_credentials(self):
        result = memory_command(self.memory, 'Remember my API key is nvapi-demo.')
        self.assertNotIn('nvapi-demo', str(result))
        self.assertEqual(self.memory.snapshot(), {})

    def test_limit_failure_rolls_back(self):
        for number in range(7):
            self.memory.set(f'key_{number}', 'A' * 240)
        before = self.memory.snapshot()
        with self.assertRaises(ValueError):
            self.memory.set('excess', 'B' * 240)
        self.assertEqual(self.memory.snapshot(), before)

    @patch.dict(os.environ, {'GIG_LETTA_URL': 'ws://127.0.0.1:4500/ws', 'GIG_LETTA_AGENT_ID': AGENT})
    @patch('gig.personal_memory._write_letta_memory', return_value=True)
    def test_letta_only_mirrors_preferences_and_updates_after_delete(self, write):
        self.library.add_document(b'PDF bytes', 1, page_texts=['Private scan content'])
        self.memory.set('reply_style', 'concise')
        self.assertTrue(self.memory.sync_letta())
        self.assertTrue(self.memory.sync_letta())
        write.assert_called_once_with('ws://127.0.0.1:4500/ws', AGENT, '{"reply_style":"concise"}')
        self.memory.delete('reply_style')
        self.assertTrue(self.memory.sync_letta())
        write.assert_called_with('ws://127.0.0.1:4500/ws', AGENT, '{}')

    @patch.dict(os.environ, {'GIG_LETTA_URL': 'wss://public.example/ws', 'GIG_LETTA_AGENT_ID': AGENT})
    @patch('gig.personal_memory._write_letta_memory')
    def test_no_cloud_memory_sync(self, write):
        self.assertFalse(self.memory.sync_letta())
        write.assert_not_called()


class FastMCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_read_tools_and_bound_draft_against_actual_client(self):
        try:
            from fastmcp import Client
        except ImportError:
            self.skipTest('Install requirements-agent-tools.txt to test MCP.')
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        library = Library(Path(folder.name) / 'library.sqlite3')
        document_id = library.add_document(b'PDF bytes', 2, page_texts=['Opening', 'Camera promises'])
        memory = PersonalMemory(library)
        memory.set('reply_style', 'concise')
        async with Client(build_mcp(library, memory=memory)) as client:
            names = {tool.name for tool in await client.list_tools()}
            self.assertEqual(names, {'search_scans', 'list_reminders', 'get_preferences', 'search_workspace'})
            result = await client.call_tool('search_scans', {'query': 'promises', 'document_id': document_id})
            self.assertEqual(result.data, [{'document': document_id, 'page': 2, 'text': 'Camera promises'}])
            result = await client.call_tool('get_preferences', {})
            self.assertEqual(result.data, {'reply_style': 'concise'})
            result = await client.call_tool('search_workspace', {'query': 'Camera promises'})
            self.assertEqual(result.data['scans'][0]['document'], document_id)
        draft = Mock(return_value={'revision': 1, 'approval_required': True})
        async with Client(build_mcp(library, propose_upload=draft)) as client:
            names = {tool.name for tool in await client.list_tools()}
            self.assertEqual(names, {'search_scans', 'list_reminders', 'get_preferences', 'search_workspace', 'draft_drive_upload'})
            result = await client.call_tool('draft_drive_upload', {'document_id': document_id})
            self.assertEqual(result.data, {'revision': 1, 'approval_required': True})
            draft.assert_called_once_with(document_id)
