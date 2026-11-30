import io
import json
import tempfile
import threading
import unittest
import wave
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from gig.server import make_server
from gig.voice import synthesize_readout


def wav_fixture():
    output = io.BytesIO()
    with wave.open(output, 'wb') as audio:
        audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        audio.writeframes(b'\0' * 320)
    return output.getvalue()


class VoiceReadoutTests(unittest.TestCase):
    def test_long_markdown_reply_keeps_later_text_and_omits_source_urls(self):
        answer = '## Findings\n\n' + 'Repeated detail. ' * 45
        answer += '\n\nThe final conclusion.\n\n## Sources\n[Source](https://example.org)'
        with patch('gig.voice._synthesize_assistant_text', return_value=wav_fixture()) as voice:
            result = synthesize_readout(answer)
        spoken = ' '.join(call.args[0] for call in voice.call_args_list)
        self.assertGreater(voice.call_count, 1)
        self.assertIn('The final conclusion.', spoken)
        self.assertNotIn('https://', spoken)
        with wave.open(io.BytesIO(result), 'rb') as audio:
            self.assertEqual(audio.getnframes(), 160 * voice.call_count)

    def test_authenticated_output_works_with_microphone_paused(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        server = make_server('127.0.0.1', 0, 'test-token', folder + '/test.sqlite3')
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f'http://127.0.0.1:{server.server_port}'

        def post(path, data, *, authorized=True):
            headers = {'Content-Type': 'application/json'}
            if authorized:
                headers['Authorization'] = 'Bearer test-token'
            return urlopen(Request(url + path, json.dumps(data).encode(), headers), timeout=5)

        with post('/privacy', {'paused': True, 'device': 'microphone'}) as response:
            self.assertEqual(response.status, 204)
        with self.assertRaises(HTTPError) as unauthorized:
            post('/voice/read', {'text': 'Private reply'}, authorized=False)
        self.assertEqual(unauthorized.exception.code, 401)
        with patch('gig.server.synthesize_readout', return_value=wav_fixture()) as voice:
            with post('/voice/read', {'text': 'Your PDF is ready.'}) as response:
                self.assertEqual(response.headers.get_content_type(), 'audio/wav')
                self.assertEqual(response.read(), wav_fixture())
            voice.assert_called_once_with('Your PDF is ready.')
