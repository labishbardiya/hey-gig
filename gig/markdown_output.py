"""Render or flatten assistant Markdown for surfaces with different capabilities."""
import re
from urllib.parse import urlsplit


def is_markdown(text):
    return bool(re.search(r'(?m)^(?:#{1,6}\s|\s*[-*+]\s|\s*\d+\.\s|>{1,2}\s|```|\|.+\|$)|\*\*.+?\*\*|\[[^\]]+\]\(https?://',
                          text))


def _public_link(value):
    try:
        url = urlsplit(value)
        return url.scheme in {'http', 'https'} and bool(url.hostname) and url.username is None and url.password is None
    except ValueError:
        return False


def telegram_rich_html(text):
    """Use the Bot API's supported rich tags with untrusted HTML and media disabled."""
    from markdown_it import MarkdownIt

    render = MarkdownIt('commonmark', {'html': False}).enable('table')
    render.validateLink = _public_link
    render.disable('image')
    return render.render(text)


def spoken_markdown(text):
    if not is_markdown(text):
        return text
    text = re.sub(r'(?m)^#{1,6}\s*Sources\s*$[\s\S]*$', '', text)
    text = re.sub(r'\[([^\]]+)\]\(<?https?://[^)]+\)', r'\1', text)
    text = re.sub(r'(?m)^\s*(?:#{1,6}\s+|[-*+]\s+|>\s+)', '', text)
    text = re.sub(r'\[(\d+)\]', '', text)
    return re.sub(r'\*\*|__|`{1,3}', '', text).strip() or text
