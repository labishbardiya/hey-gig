import json
import socket
import subprocess
import threading
import unittest
from unittest.mock import patch

from gig.research import _download, _evidence, _resolve, compare_sources, research_question


class ResearchEgressTests(unittest.TestCase):
    def test_evidence_preserves_verbatim_late_matches_and_stable_citations(self):
        paragraph = 'Generic introduction. ' * 90 + 'The route reaches जयपुर in 7 hours.'
        lines = ['Unrelated information.', paragraph, 'जयपुर is in Rajasthan.']
        url = 'https://example.org/route'
        evidence = _evidence(lines, 'जयपुर 7 hours', url)
        self.assertEqual([block['block'] for block in evidence], [2, 3])
        self.assertIn('in 7 hours', evidence[0]['text'])
        self.assertIn(evidence[0]['text'], paragraph)
        self.assertEqual(evidence, _evidence(lines, 'जयपुर 7 hours', url))
        self.assertEqual(_evidence(lines, 'Nothingmatches', url), [])

    def test_research_discovers_cites_and_stores_indexed_evidence(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path

        from gig.library import Library

        url = 'https://jklu.example/faculty/profile'
        excerpt = 'Corporate trainer, GeeksforGeeks'
        with TemporaryDirectory() as folder, \
                patch('gig.research.discover_public_sources', return_value={
                    url: ('Faculty profile', 'Teaching biography\n' + excerpt),
                }), \
                patch('gig.research.read_public_source', side_effect=ValueError('HTTP 403')), \
                patch('gig.research._resolve', return_value=(url, 'pinned')):
            library = Library(Path(folder) / 'library.db')
            result = research_question(library, 'Research about geeks for geeks')
            self.assertIn(excerpt, result['answer'])
            self.assertIn(url, result['answer'])
            self.assertIn('via public search index', result['answer'])
            entry = library.snapshot()['activity'][0]
            self.assertEqual(library.research_for_activity(entry['id'])['sources'][0]['url'], url)

    def test_sources_run_concurrently_and_keep_success_in_input_order(self):
        first = 'https://example.org/first'
        second = 'https://example.org/second'
        failure = 'https://example.org/failure'
        barrier = threading.Barrier(3)

        def load(url, _):
            barrier.wait(2)
            if url == failure:
                raise ValueError('Page unavailable')
            return {'answer': 'excerpt', 'sources': [{'url': url, 'evidence': [url] if url == first else []}]}

        with patch('gig.research.read_public_source', side_effect=load):
            result = compare_sources([first, failure, second], 'test')
        self.assertEqual([source['url'] for source in result['sources']], [first, second])
        self.assertEqual(result['matched_sources'], 1)
        self.assertEqual(result['failures'], [{'url': failure, 'reason': 'Page unavailable'}])

    def test_public_dns_answer_is_pinned(self):
        answer = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))
        with patch('gig.research.socket.getaddrinfo', return_value=[answer]):
            self.assertEqual(
                _resolve('https://research.example/a#ignored'),
                ('https://research.example/a', 'research.example:443:93.184.216.34'),
            )

    def test_private_dns_answer_and_credentialed_url_are_rejected(self):
        public = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))
        private = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('192.168.1.10', 443))
        with patch('gig.research.socket.getaddrinfo', return_value=[public, private]):
            with self.assertRaisesRegex(ValueError, 'public network'):
                _resolve('https://research.example/')
        with self.assertRaisesRegex(ValueError, 'without credentials'):
            _resolve('https://user@research.example/')

    def test_redirect_is_validated_before_a_second_request(self):
        public = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))
        response = {'response_code': 302, 'redirect_url': 'http://127.0.0.1/'}
        with patch('gig.research.socket.getaddrinfo', return_value=[public]), patch(
            'gig.research.subprocess.run',
            return_value=subprocess.CompletedProcess([], 0, json.dumps(response).encode()),
        ) as fetch:
            with self.assertRaisesRegex(ValueError, 'website hostname'):
                _download('https://research.example/')
            self.assertEqual(fetch.call_count, 1)
            self.assertNotIn('--location', fetch.call_args.args[0])
