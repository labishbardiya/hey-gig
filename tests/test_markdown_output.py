import unittest
from unittest.mock import patch

from gig.markdown_output import is_markdown, spoken_markdown
from gig.research import markdown_literal
from gig.telegram_chat import TelegramRequestError, send_assistant_reply


class MarkdownOutputTests(unittest.TestCase):
    def test_research_excerpt_is_literal_and_speech_omits_markup(self):
        excerpt = "<b>**Name**</b> [a](javascript:example)"
        literal = markdown_literal(excerpt)
        self.assertIn(r"\<b\>\*\*Name\*\*", literal)
        self.assertTrue(is_markdown("## Findings\n\n- **An answer** [1]"))
        self.assertEqual(spoken_markdown(
            "## Findings\n\n- **An answer** [1]\n\n## Sources\n\n1. [Source](https://example.org)"
        ).split(), ["Findings", "An", "answer"])

    def test_markdown_sent_as_rich_reply_without_untrusted_html_or_images(self):
        with patch('gig.telegram_chat.telegram_request') as send:
            send_assistant_reply('fixture', '123',
                '## Results\n\n- **One**\n- [Source](https://example.org)\n\n'
                '<script>alert(1)</script>\n\n![External](https://example.org/track.gif)')
        method = send.call_args.args[1]
        html = send.call_args.args[2]['rich_message']['html']
        self.assertEqual(method, 'sendRichMessage')
        self.assertIn('<h2>Results</h2>', html)
        self.assertIn('<strong>One</strong>', html)
        self.assertIn('<a href="https://example.org">', html)
        self.assertNotIn('<script>', html)
        self.assertNotIn('<img', html)

    def test_old_telegram_endpoint_falls_back_to_plain_text(self):
        with patch('gig.telegram_chat.telegram_request', side_effect=[
                TelegramRequestError('sendRichMessage', 404), {'message_id': 1}]) as send:
            send_assistant_reply('fixture', '123', '## Report\n\nTest.')
        self.assertEqual([call.args[1] for call in send.call_args_list],
                         ['sendRichMessage', 'sendMessage'])
