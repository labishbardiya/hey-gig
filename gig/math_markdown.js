/* Preserve TeX during Markdown parsing, including backslashes and underscores. */
window.gigMathMarkdown = function gigMathMarkdown(md) {
  const inlineMath = /^(?:\$\$(?!\s)([^\n]*?\S)\$\$|\$(?![\s$])([^\n$`]*?[^\s$`])\$(?![A-Za-z0-9_$])|\\\(([^\n]+?)\\\)|\\\[([^\n]+?)\\\])/;
  md.inline.ruler.before('escape', 'gig_math_inline', (state, silent) => {
    const first = state.src[state.pos];
    if (first !== '$' && first !== '\\') return false;
    const match = inlineMath.exec(state.src.slice(state.pos, Math.min(state.posMax, state.pos + 4096)));
    if (!match) return false;
    if (!silent) {
      const token = state.push('gig_math_inline', '', 0);
      token.content = (match[1] ?? match[2] ?? match[3] ?? match[4]).trim();
    }
    state.pos += match[0].length;
    return true;
  });

  md.block.ruler.before('fence', 'gig_math_block', (state, start, end, silent) => {
    const line = state.src.slice(state.bMarks[start] + state.tShift[start], state.eMarks[start]).trimEnd();
    const open = line.slice(0, 2);
    if (open !== '$$' && open !== '\\[') return false;
    if (state.sCount[start] - state.blkIndent >= 4) return false;
    const close = open === '$$' ? '$$' : '\\]';
    let content = line.slice(2);
    let last = start;
    if (!content) {
      for (last = start + 1; last < end && state.eMarks[last] - state.bMarks[start] <= 4096; last += 1) {
        if (state.sCount[last] < state.blkIndent && state.eMarks[last] !== state.bMarks[last]) return false;
        const next = state.src.slice(state.bMarks[last] + state.tShift[last], state.eMarks[last]).trimEnd();
        if (next === close) {
          content = state.getLines(start + 1, last, state.blkIndent, false) + close;
          break;
        }
      }
    }
    if (!content.endsWith(close) || !content.slice(0, -2).trim()) return false;
    if (!silent) {
      const token = state.push('gig_math_block', '', 0);
      token.content = content.slice(0, -2).trim();
      token.map = [start, last + 1];
      state.line = last + 1;
    }
    return true;
  }, { alt: ['paragraph', 'reference', 'blockquote'] });

  function renderMath(tex, displayMode) {
    const fallback = md.utils.escapeHtml(tex);
    if (!window.katex || !window.CSS?.supports('display', 'math') || tex.length > 4096) return fallback;
    try {
      return window.katex.renderToString(tex, {
        displayMode, output: 'mathml', trust: false, maxExpand: 250, maxSize: 12, strict: 'ignore'
      });
    } catch {
      return fallback;
    }
  }

  md.renderer.rules.gig_math_inline = (tokens, index) => renderMath(tokens[index].content, false);
  md.renderer.rules.gig_math_block = (tokens, index) =>
    '<div class="markdown-equation" tabindex="0" role="region" aria-label="Equation">' +
    renderMath(tokens[index].content, true) + '</div>\n';
};
