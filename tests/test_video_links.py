import json
import unittest
from unittest.mock import patch

from gig.video_links import _caption_events, is_video_transcript, video_link_command, youtube_id


VIDEO = 'JAo99RBfmT4'
URL = f'https://www.youtube.com/watch?v={VIDEO}'


class VideoLinkTests(unittest.TestCase):
    def test_accepts_known_youtube_link_formats_without_other_hosts(self):
        self.assertEqual(youtube_id(URL + '&list=skip'), VIDEO)
        self.assertEqual(youtube_id(f'https://youtu.be/{VIDEO}?si=ignored'), VIDEO)
        self.assertEqual(youtube_id(f'https://m.youtube.com/shorts/{VIDEO}'), VIDEO)
        self.assertIsNone(youtube_id(f'https://www.youtube.com.evil.test/watch?v={VIDEO}'))
        self.assertIsNone(youtube_id(f'https://evil.test@www.youtube.com/watch?v={VIDEO}'))
        self.assertIsNone(youtube_id(URL + '&v=another'))

    def test_public_chinese_caption_directions_are_grounded_in_timestamps(self):
        data = {'events': [
            {'tStartMs': 1500, 'segs': [{'utf8': '打两个鸡蛋。'}]},
            {'tStartMs': 1900, 'segs': [{'utf8': '打两个鸡蛋。'}]},
            {'tStartMs': 9040, 'segs': [{'utf8': '蒸十分钟。'}]},
        ]}
        guide = json.dumps({'items': [
            {'line': 2, 'source': '蒸十分钟', 'text': 'Steam for ten minutes.'},
            {'line': 2, 'source': '打两个鸡蛋', 'text': 'Beat two eggs.'},
            {'line': 1, 'source': 'unsourced', 'text': 'Add sugar.'},
        ]})
        with patch('gig.video_links._caption_track', return_value=(_caption_events(data), 'zh-Hans')) as read, \
                patch('gig.video_links.local_reply', return_value=guide) as model:
            reply = video_link_command(f'Give me the cooking instructions from Chinese in English for {URL}.')
        read.assert_called_once_with(VIDEO, 'zh')
        self.assertTrue(reply['video_link_translation'])
        self.assertIn('Public YouTube captions (zh-Hans)', reply['answer'])
        self.assertIn(URL, reply['answer'])
        self.assertIn(f'1. Beat two eggs. [0:01]({URL}&t=1s)', reply['answer'])
        self.assertIn(f'2. Steam for ten minutes. [0:09]({URL}&t=9s)', reply['answer'])
        self.assertNotIn('sugar', reply['answer'])
        prompt = model.call_args.args[0]
        self.assertEqual(prompt[1]['content'], '1. [0:01] 打两个鸡蛋。\n2. [0:09] 蒸十分钟。')
        self.assertIn('Write in English', prompt[0]['content'])

    def test_plain_link_research_does_not_enter_translation(self):
        with patch('gig.video_links._caption_track') as read:
            self.assertIsNone(video_link_command(f'Research {URL}'))
        read.assert_not_called()

    def test_unavailable_public_captions_offer_pasted_fallback(self):
        with patch('gig.video_links._caption_track', side_effect=ValueError('Caption access was restricted.')):
            reply = video_link_command(f'Translate {URL} to Hindi')
        self.assertIn('Caption access was restricted', reply['answer'])
        self.assertIn('Show transcript', reply['answer'])
        self.assertNotIn('video_link_translation', reply)

    def test_pasted_transcript_keeps_timing_and_does_not_fetch(self):
        guide = json.dumps({'items': [{'line': 1, 'source': '蒸十分钟', 'text': 'Steam for ten minutes.'}]})
        with patch('gig.video_links._caption_track') as read, \
                patch('gig.video_links.local_reply', return_value=guide) as model:
            reply = video_link_command(f'Translate {URL} to English\nTranscript:\n1:15\n蒸十分钟。')
        read.assert_not_called()
        self.assertIn('Transcript supplied in chat', reply['answer'])
        self.assertEqual(model.call_args.args[0][1]['content'], '1. [1:15] 蒸十分钟。')

    def test_inline_transcript_requires_one_recognized_video(self):
        self.assertTrue(is_video_transcript(f'Translate {URL} to English Transcript: 蒸十分钟。'))
        self.assertFalse(is_video_transcript('Translate https://example.com Transcript: 蒸十分钟。'))
        self.assertFalse(is_video_transcript(f'Translate {URL} Transcript: '))

    def test_long_transcript_reports_how_much_was_read(self):
        captions = [(0, '打两个鸡蛋。'), (30, '蒸十分钟。')]
        guide = json.dumps({'items': [{'line': 1, 'source': '打两个鸡蛋', 'text': 'Beat two eggs.'}]})
        with patch('gig.video_links._caption_track', return_value=(captions, 'zh-Hans')), \
                patch('gig.video_links.local_reply', return_value=guide), \
                patch('gig.video_links.MAX_CONTEXT_CHARS', 22), patch('gig.video_links.MAX_CONTEXT_BATCHES', 1):
            reply = video_link_command(f'Get instructions in English for {URL}')
        self.assertIn('opening 1 of 2 caption entries', reply['answer'])


if __name__ == '__main__':
    unittest.main()
