"""Render or flatten assistant Markdown for surfaces with different capabilities."""
from html import escape
import re
from urllib.parse import urlsplit


SCIENCE_OUTPUT = (
    'Use $...$ for inline math and $$ on separate lines for displayed equations. '
    r'Write chemical formulas with upright symbols, subscripts and charges, for example $\mathrm{H}_{2}\mathrm{O}$ and $\mathrm{SO}_{4}^{2-}$. '
)


_INLINE_MATH = re.compile(
    r'\$\$(?!\s)([^\n]*?\S)\$\$|\$(?![\s$])([^\n$`]*?[^\s$`])\$(?![A-Za-z0-9_$])'
    r'|\\\(([^\n]+?)\\\)|\\\[([^\n]+?)\\\]'
)
_MATH_LIMIT = 4096


def is_markdown(text):
    return bool(_INLINE_MATH.search(text) or re.search(
        r'(?m)^(?:#{1,6}\s|\s*[-*+]\s|\s*\d+\.\s|>{1,2}\s|```|\|.+\|$|\$\$\s*$|\\\[\s*$)'
        r'|\*\*.+?\*\*|\[[^\]]+\]\(https?://', text))


def _public_link(value):
    try:
        url = urlsplit(value)
        return url.scheme in {'http', 'https'} and bool(url.hostname) and url.username is None and url.password is None
    except ValueError:
        return False


def _inline_math(state, silent):
    start = state.pos
    if state.src[start] not in '$\\':
        return False
    match = _INLINE_MATH.match(state.src, start, min(state.posMax, start + _MATH_LIMIT))
    if not match:
        return False
    if not silent:
        state.push('gig_math_inline', '', 0).content = next(group for group in match.groups() if group).strip()
    state.pos = match.end()
    return True


def _block_math(state, start, end, silent):
    def line_at(index):
        return state.src[state.bMarks[index] + state.tShift[index]:state.eMarks[index]].rstrip()

    line = line_at(start)
    opening = line[:2]
    if opening not in ('$$', r'\[') or state.sCount[start] - state.blkIndent >= 4:
        return False
    closing = '$$' if opening == '$$' else r'\]'
    content = line[2:]
    last = start
    if not content:
        for last in range(start + 1, end):
            if state.eMarks[last] - state.bMarks[start] > _MATH_LIMIT:
                return False
            if state.sCount[last] < state.blkIndent and line_at(last):
                return False
            if line_at(last) == closing:
                content = state.getLines(start + 1, last, state.blkIndent, False) + closing
                break
    if not content.endswith(closing) or not content[:-2].strip() or len(content) > _MATH_LIMIT:
        return False
    if not silent:
        token = state.push('gig_math_block', '', 0)
        token.content = content[:-2].strip()
        token.map = [start, last + 1]
        state.line = last + 1
    return True


def telegram_rich_html(text):
    """Use the Bot API's supported rich tags with untrusted HTML and media disabled."""
    from markdown_it import MarkdownIt

    render = MarkdownIt('commonmark', {'html': False}).enable('table')
    render.validateLink = _public_link
    render.disable('image')
    render.inline.ruler.before('escape', 'gig_math_inline', _inline_math)
    render.block.ruler.before('fence', 'gig_math_block', _block_math,
                             {'alt': ['paragraph', 'reference', 'blockquote']})
    render.add_render_rule('gig_math_inline', lambda self, tokens, index, *_:
                           f'<tg-math>{escape(tokens[index].content)}</tg-math>')
    render.add_render_rule('gig_math_block', lambda self, tokens, index, *_:
                           f'<tg-math-block>{escape(tokens[index].content)}</tg-math-block>\n')
    return render.render(text)


def spoken_markdown(text):
    if not is_markdown(text):
        return text
    text = re.sub(r'(?m)^#{1,6}\s*Sources\s*$[\s\S]*$', '', text)
    text = re.sub(r'\[([^\]]+)\]\(<?https?://[^)]+\)', r'\1', text)
    text = re.sub(r'(?m)^\s*(?:#{1,6}\s+|[-*+]\s+|>\s+)', '', text)
    text = re.sub(r'\[(\d+)\]', '', text)
    return re.sub(r'\*\*|__|`{1,3}', '', text).strip() or text
