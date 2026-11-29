import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from gig.agent_tools import build_mcp
from gig.library import Library
from gig.personal_memory import PersonalMemory

BLOCK = 'block-00000000-0000-0000-0000-000000000001'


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

    def test_limit_failure_rolls_back(self):
        for number in range(7):
            self.memory.set(f'key_{number}', 'A' * 240)
        before = self.memory.snapshot()
        with self.assertRaises(ValueError):
            self.memory.set('excess', 'B' * 240)
        self.assertEqual(self.memory.snapshot(), before)

    @patch.dict(os.environ, {'GIG_LETTA_URL': 'http://127.0.0.1:8283', 'GIG_LETTA_BLOCK_ID': BLOCK,
                             'GIG_LETTA_API_KEY': 'fixture-token'})
    @patch('gig.personal_memory.http.client.HTTPConnection')
    def test_letta_only_mirrors_preferences_and_updates_after_delete(self, transport):
        transport.return_value.getresponse.return_value.status = 200
        self.library.add_document(b'PDF bytes', 1, page_texts=['Private scan content'])
        self.memory.set('reply_style', 'concise')
        self.assertTrue(self.memory.sync_letta())
        self.assertTrue(self.memory.sync_letta())
        transport.assert_called_once_with('127.0.0.1', 8283, timeout=3)
        method, path, payload, headers = transport.return_value.request.call_args.args
        self.assertEqual((method, path), ('PATCH', '/v1/blocks/' + BLOCK))
        self.assertIn(b'concise', payload)
        self.assertNotIn(b'Private scan content', payload)
        self.assertEqual(headers['Authorization'], 'Bearer fixture-token')
        self.memory.delete('reply_style')
        self.assertTrue(self.memory.sync_letta())
        self.assertIn(b'"value": "{}"', transport.return_value.request.call_args.args[2])

    @patch.dict(os.environ, {'GIG_LETTA_URL': 'https://public.example', 'GIG_LETTA_BLOCK_ID': BLOCK})
    @patch('gig.personal_memory.http.client.HTTPSConnection')
    def test_no_cloud_memory_sync(self, transport):
        self.assertFalse(self.memory.sync_letta())
        transport.assert_not_called()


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
            self.assertEqual(names, {'search_scans', 'list_reminders', 'get_preferences'})
            result = await client.call_tool('search_scans', {'query': 'promises', 'document_id': document_id})
            self.assertEqual(result.data, [{'document': document_id, 'page': 2, 'text': 'Camera promises'}])
            result = await client.call_tool('get_preferences', {})
            self.assertEqual(result.data, {'reply_style': 'concise'})
        draft = Mock(return_value={'revision': 1, 'approval_required': True})
        async with Client(build_mcp(library, propose_upload=draft)) as client:
            names = {tool.name for tool in await client.list_tools()}
            self.assertEqual(names, {'search_scans', 'list_reminders', 'get_preferences', 'draft_drive_upload'})
            result = await client.call_tool('draft_drive_upload', {'document_id': document_id})
            self.assertEqual(result.data, {'revision': 1, 'approval_required': True})
            draft.assert_called_once_with(document_id)
