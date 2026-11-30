import unittest
from unittest.mock import patch

from gig.markdown_output import is_markdown, spoken_markdown, telegram_rich_html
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

    def test_rich_math_chemistry_and_literal_examples(self):
        sample = (
            r'Inline $\mathrm{H}_{2}\mathrm{O}$ and \(a < b\)' '\n'
            '$$\n' r'\frac{1}{2}' '\n$$\n\n'
            r'Prices $5 and $10 and the example `$x$` are literal.' '\n\n'
            + markdown_literal('Untrusted $<script>$ text')
        )
        html = telegram_rich_html(sample)
        self.assertTrue(is_markdown(r'$\mathrm{CO}_{2}$'))
        self.assertIn(r'<tg-math>\mathrm{H}_{2}\mathrm{O}</tg-math>', html)
        self.assertIn('<tg-math>a &lt; b</tg-math>', html)
        self.assertIn(r'<tg-math-block>\frac{1}{2}</tg-math-block>', html)
        self.assertIn('Prices $5 and $10 and the example <code>$x$</code>', html)
        self.assertIn('Untrusted $&lt;script&gt;$ text', html)
        self.assertEqual(html.count('<tg-math>'), 2)

    def test_long_reply_is_not_truncated_on_legacy_telegram(self):
        first = '## Report' + ('\n\n' + 'One paragraph with emoji 🧪. ' * 76) * 6
        text = first + '\n\nFinal source and conclusion.'

        def send(token, method, payload):
            if method == 'sendRichMessage':
                raise TelegramRequestError(method, 404)
            self.assertLessEqual(len(payload['text'].encode('utf-16-le')) // 2, 4000)
            return {'message_id': 1}

        with patch('gig.telegram_chat.telegram_request', side_effect=send) as request:
            send_assistant_reply('fixture', '123', text)
        rich = request.call_args_list[0].args[2]['rich_message']['html']
        self.assertIn('Final source and conclusion.', rich)
        self.assertEqual(''.join(call.args[2]['text'] for call in request.call_args_list[1:]), text)
