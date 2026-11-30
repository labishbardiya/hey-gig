import json
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from gig.library import Library
from gig.server import make_server


class MemoryGraphTests(unittest.TestCase):
    def test_graph_shows_only_recorded_relationships_and_requires_access(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = folder + '/library.sqlite3'
        server = make_server('127.0.0.1', 0, 'test-key', path)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f'http://127.0.0.1:{server.server_port}/memory/graph'
        with self.assertRaises(HTTPError) as error:
            urlopen(url, timeout=5)
        self.assertEqual(error.exception.code, 401)

        def fetch():
            with urlopen(Request(url, headers={'Authorization': 'Bearer test-key'}), timeout=5) as response:
                return json.load(response)

        self.assertEqual(fetch(), {'nodes': [], 'edges': []})
        library = Library(path)
        document = library.add_document(b'%PDF-test', 1, page_texts=['Private OCR content'])
        library.add_turn('app', 'Open the lab notes', 'Private conversation answer', {'pdf': document})
        library.save_evidence('Research a source', {})
        with library.connect() as db:
            db.execute("INSERT INTO captures (jpeg) VALUES (?)", (b'photo',))
            db.execute("INSERT INTO document_captures VALUES (?, 1, 1)", (document,))
            db.execute("INSERT INTO deliveries (document_id, channel, recipient) VALUES (?, 'drive', 'secret-id')",
                       (document,))
        graph = fetch()
        self.assertEqual({edge['relation'] for edge in graph['edges']},
                         {'created from', 'refers to', 'records', 'delivers'})
        self.assertNotIn('secret-id', str(graph))
        self.assertNotIn('Private OCR content', str(graph))
        self.assertNotIn('Private conversation answer', str(graph))
