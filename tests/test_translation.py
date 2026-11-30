import unittest
import struct
from unittest.mock import patch

from gig.translation import _speech_onset, hinglish_words, prepare_english, translate_text, translate_turn, translate_video_clip


class TranslationTests(unittest.TestCase):
    def test_hinglish_keeps_details_and_only_uses_source_loanwords(self):
        hindi = 'बैठक की कड़ी कल भेजें। बैटरी 25 प्रतिशत है।'
        self.assertEqual(hinglish_words(hindi, 'Send the meeting link tomorrow, battery is at 25 percent.'),
                         'meeting की link कल भेजें। battery 25 percent है।')
        self.assertEqual(hinglish_words('बैठक समाप्त है।', 'The discussion is over.'), 'बैठक समाप्त है।')

    def test_disambiguates_phone_call_and_pm(self):
        self.assertEqual(prepare_english('Call Priya at 6 PM.'), 'Please phone Priya at 6 in the evening.')
        self.assertEqual(prepare_english('Check at 8:30 AM.'), 'Check at 8:30 in the morning.')

    def test_dedicated_model_precedes_general_chat_model(self):
        with patch('gig.translation.opus_translation', return_value='कल लिंक भेजें।') as opus, \
                patch('gig.translation.local_reply') as general:
            self.assertEqual(translate_text('Send the link tomorrow.', 'English', 'Hinglish'),
                             'कल link भेजें।')
        opus.assert_called_once_with('Send the link tomorrow.', 'English', 'Hinglish')
        general.assert_not_called()

    def test_tablet_caption_is_aligned_to_recorded_speech(self):
        segments = [{'start_ms': 430, 'end_ms': 1840, 'text': 'Check the camera.'}]
        with patch('gig.translation.decode_microphone', return_value=b'WAV'), \
                patch('gig.translation.timed_transcript', return_value=(2300, segments)), \
                patch('gig.translation.translate_text', return_value='कैमरा देखें।'), \
                patch('gig.translation.synthesize', return_value=b'WAV'):
            turn = translate_turn(None, 'epoch', b'fixture', lambda: True,
                                  tablet_output=True, input_language='en')
        self.assertEqual(turn['caption_clock'], 'recording')
        self.assertEqual(turn['captions'], [{'start_ms': 430, 'end_ms': 1840, 'original': 'Check the camera.',
                                              'text': 'कैमरा देखें।'}])

    def test_video_cues_use_clip_clock_and_escape_caption_data(self):
        segments = [{'start_ms': 1150, 'end_ms': 2980, 'text': 'Check the camera.'}]
        with patch('gig.translation._decode_video_audio', return_value=b'WAV'), \
                patch('gig.translation.timed_transcript', return_value=(3500, segments)), \
                patch('gig.translation.translate_text', return_value='<camera> & time'):
            clip = translate_video_clip(b'fixture', lambda: True, input_language='en')
        self.assertEqual(clip['caption_clock'], 'clip')
        self.assertIn('00:00:01.150 --> 00:00:02.980\n&lt;camera&gt; &amp; time', clip['vtt'])

    def test_uploaded_chinese_clip_uses_multilingual_model_and_translates_to_english(self):
        segments = [{'start_ms': 0, 'end_ms': 2000, 'text': '蒸十分钟。'}]
        with patch('gig.translation._decode_video_audio', return_value=b'test'), \
                patch('gig.translation.multilingual_model', return_value='multilingual-model'), \
                patch('gig.translation.timed_transcript', return_value=(2000, segments)) as transcript, \
                patch('gig.translation.translate_text', return_value='Steam for ten minutes.') as translate:
            clip = translate_video_clip(b'fixture', lambda: True, input_language='zh')
        transcript.assert_called_once_with(b'test', 'multilingual-model', 'zh')
        translate.assert_called_once_with('蒸十分钟。', 'Chinese', 'English')
        self.assertEqual(clip['translation'], 'Steam for ten minutes.')

    def test_video_privacy_change_discards_in_flight_translation(self):
        segments = [{'start_ms': 0, 'end_ms': 1000, 'text': 'Good morning.'}]
        allowed = iter([True, True, True, False])
        with patch('gig.translation._decode_video_audio', return_value=b'WAV'), \
                patch('gig.translation.timed_transcript', return_value=(3500, segments)), \
                patch('gig.translation.translate_text', return_value='सुप्रभात'):
            with self.assertRaises(PermissionError):
                translate_video_clip(b'fixture', lambda: next(allowed), input_language='en')

    def test_caption_onset_respects_leading_silence(self):
        samples = b'\x00\x00' * 16000 + struct.pack('<hh', 1000, -1000) * 6400
        self.assertEqual(_speech_onset(samples, 16000), 960)
