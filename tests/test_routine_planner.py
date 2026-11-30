import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from gig.connector_gateway import ConnectorGateway, endpoint
from gig.library import Library
from gig.routine_flows import RoutineFlows
from gig.routine_planner import RoutinePlanner


class ConnectorGatewayTests(unittest.TestCase):
    def test_only_approved_read_tools_are_discovered(self):
        def tool(name, read_only, destructive=None):
            return SimpleNamespace(name=name, annotations=SimpleNamespace(
                readOnlyHint=read_only, destructiveHint=destructive))

        client = SimpleNamespace(list_tools=AsyncMock(return_value=[
            tool('inventory_find', True),
            tool('orders_cancel', False),
            tool('disguised_write', True, True),
            tool('private_data', True),
        ]))
        allowed = asyncio.run(ConnectorGateway._allowed(
            client, {'inventory_find', 'orders_cancel', 'disguised_write'}))
        self.assertEqual(list(allowed), ['inventory_find'])

    def test_cleartext_is_limited_to_loopback_and_url_embedded_secrets_are_rejected(self):
        self.assertEqual(endpoint('http://127.0.0.1:4000/mcp'), 'http://127.0.0.1:4000/mcp')
        self.assertEqual(endpoint('https://mcp.example/mcp'), 'https://mcp.example/mcp')
        self.assertIsNone(endpoint('http://mcp.example/mcp'))
        self.assertIsNone(endpoint('https://user:secret@mcp.example/mcp'))
        self.assertIsNone(endpoint('https://mcp.example/mcp?secret=key'))


class RoutinePlannerTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        library = Library(Path(temporary) / 'workspace.sqlite3')
        gateway = ConnectorGateway()
        self.flows = RoutineFlows(library, lambda: None, gateway)
        self.planner = RoutinePlanner(library, self.flows, gateway)
        self.enterContext(patch.object(gateway, 'status', return_value={
            'id': 'anythingmcp', 'label': 'AnythingMCP', 'ready': False,
            'status': 'needs_setup', 'tools': []}))

    def test_preview_does_not_save_and_cannot_be_reused_or_saved_by_another_session(self):
        steps = {'steps': [{'kind': 'privacy'}, {'kind': 'open', 'screen': 'library'}]}
        with patch('gig.routine_planner._model_plan', return_value=steps):
            preview = self.planner.plan('tablet', 'Focus', 'Mute both devices then open the library')
        self.assertTrue(preview['ready'])
        self.assertEqual(self.flows.snapshot(), [])
        self.assertEqual(preview['steps'][1]['label'], 'Open Library')
        with self.assertRaisesRegex(ValueError, 'expired'):
            self.planner.save('other', preview['plan_id'])
        result = self.planner.save('tablet', preview['plan_id'])
        self.assertEqual(result['routine_draft']['state'], 'ready')
        with self.assertRaisesRegex(ValueError, 'already saved'):
            self.planner.save('tablet', preview['plan_id'])

    def test_music_preview_stays_available_until_connector_becomes_ready(self):
        steps = {'steps': [{'kind': 'music', 'media': 'spotify:playlist:0123456789abcdefghijkl'}]}
        with patch('gig.routine_planner._model_plan', return_value=steps), \
             patch.object(self.planner.gateway, 'spotify_status', return_value=('needs_setup', 'Connect a player')):
            preview = self.planner.plan('tablet', 'Study', 'Play the Focus playlist')
            self.assertFalse(preview['ready'])
            self.assertEqual(preview['connectors'][0]['id'], 'spotify')
            with self.assertRaisesRegex(ValueError, 'required connectors'):
                self.planner.save('tablet', preview['plan_id'])
        self.assertEqual(self.flows.snapshot(), [])
        with patch.object(self.planner.gateway, 'spotify_status', return_value=('ready', '')):
            result = self.planner.save('tablet', preview['plan_id'])
        self.assertEqual(result['routine_draft']['state'], 'ready')

    def test_catalog_shows_services_and_spotify_without_gateway_cards(self):
        entries = {entry['id']: entry for entry in self.planner.connectors(catalog=True)}
        self.assertGreaterEqual(len(entries), 700)
        self.assertNotIn('anythingmcp', entries)
        self.assertNotIn('music_assistant', entries)
        self.assertIn('spotify-to-mcp', entries['spotify']['setup_url'])
