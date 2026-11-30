"""Bounded public lookup and static inspection for the shared assistant."""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from gig.research import markdown_literal, research_question

_PREFIX = r'(?:(?:can|could|would) you |please )?'
_SKILLS = re.compile(_PREFIX + r'(?:(?:show|list|find) (?:the |installed )?skills|'
                     r'(?:which|what) (?:installed )?skills? (?:should I use|can help|fit))'
                     r'(?: (?:for|with|to) (?P<task>.+?))?[?.!]*$', re.I)
_REPOSITORY = re.compile(
    _PREFIX + r'(?:inspect|analy[sz]e|reverse[- ]engineer|explain) (?:the )?'
    r'(?:(?:public )?(?:GitHub )?(?:repo|repository)\s+)?'
    r'(?:https://(?:www\.)?github\.com/)?(?P<owner>[A-Za-z0-9-]{1,39})/'
    r'(?P<name>[A-Za-z0-9_.-]{1,100})/?(?:\s+(?P<question>[^\n]+?))?[?.!]*$', re.I,
)
_PUBLIC = re.compile(_PREFIX + r'(?:research|look up|search the (?:public )?web for|'
                     r'find public (?:information|sources))(?:\s+|$)', re.I)
_CURRENT = re.compile(r'\b(?:current|latest|newest|recent|today|released|version|documentation)\b', re.I)
_QUESTION = re.compile(r'^(?:what|which|who|when|where|how|is|are|does)\b', re.I)
_PRIVATE = re.compile(r'\b(?:my|ours?|private|personal|workspace|this (?:scan|document)|'
                      r'password|api key|token|secret|medical record)\b|'
                      r'\b(?:nvapi-|gh[oprsu]_|sk-)[\w-]+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', re.I)
_OFFENSIVE = re.compile(r'\b(?:exploit(?:ation|s)?|bypass|payload|shellcode|vulnerab\w*|'
                        r'persistence|evade|intrusion|privilege escalation|credential steal\w*)\b', re.I)
_TERM = re.compile(r'[a-z0-9]{3,}')
_COMMON = set('and are can for from how the this use what who with'.split())
_IMPLEMENTATION_PATHS = {
    'package.json', 'pyproject.toml', 'cargo.toml', 'go.mod', 'dockerfile', 'compose.yml',
    'compose.yaml', 'src', 'lib', 'app', 'tests', 'docs', 'packages', 'examples',
}


def discover_skills(query, roots=None):
    """Find matching installed descriptions without executing their instructions."""
    roots = roots if roots is not None else (Path.home() / '.codex/skills', Path.home() / '.agents/skills')
    terms = set(_TERM.findall(query.casefold())) - _COMMON
    matches = {}
    for root in roots:
        for path in sorted(root.glob('*/SKILL.md')):
            try:
                if not path.resolve().is_relative_to(root.resolve()):
                    continue
                with path.open(encoding='utf-8') as file:
                    frontmatter = file.read(4096).split('---', 2)
            except (OSError, ValueError):
                continue
            if len(frontmatter) != 3 or frontmatter[0].strip():
                continue
            name = re.search(r'^name:\s*(\S+)\s*$', frontmatter[1], re.M)
            description = re.search(r'^description:[ \t]*(.+)', frontmatter[1], re.M)
            if not name or not description:
                continue
            name, description = name[1], description[1].strip('\"\' ')
            score = (3 * len(terms.intersection(_TERM.findall(name.casefold())))
                     + len(terms.intersection(_TERM.findall(description.casefold()))))
            if score or not terms:
                matches.setdefault(name, (score, description[:300]))
    return [(name, description) for name, (_, description) in
            sorted(matches.items(), key=lambda item: (-item[1][0], item[0]))[:5]]


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _github(path, *, raw=False):
    headers = {'User-Agent': 'Hey-GIG-public-repository-reader',
               'Accept': 'application/vnd.github.raw+json' if raw else 'application/vnd.github+json'}
    request = Request('https://api.github.com' + path, headers=headers)
    try:
        with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=5) as response:
            data = response.read(240_001)
    except HTTPError as error:
        if error.code == 404:
            return None
        if error.code in (403, 429):
            raise ValueError('GitHub public repository lookup is currently limited. Try again shortly.') from error
        raise ValueError('GitHub did not return these public repository records.') from error
    except (URLError, OSError) as error:
        raise ValueError('Could not reach GitHub to read this public repository.') from error
    if raw:
        return data[:20_000].decode('utf-8', errors='replace')
    if len(data) > 240_000:
        raise ValueError('This repository listing exceeds the inspection limit.')
    try:
        return json.loads(data)
    except (ValueError, UnicodeError) as error:
        raise ValueError('GitHub did not return readable repository records.') from error


def inspect_public_repository(owner, name, question=''):
    """Read an unauthenticated GitHub inventory. Repository contents are never executed."""
    if (not re.fullmatch(r'[A-Za-z0-9-]{1,39}', owner)
            or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', name) or name in ('.', '..')):
        raise ValueError('Use a public GitHub repository in the form owner/name.')
    if _OFFENSIVE.search(question):
        raise ValueError('Repository inspection is available for architecture, features, and dependencies.')
    name = name.removesuffix('.git')
    if not name or name in ('.', '..'):
        raise ValueError('Use a public GitHub repository in the form owner/name.')
    slug = f'{owner}/{name}'
    path = '/repos/' + slug
    url = 'https://github.com/' + slug
    repository = _github(path)
    if not isinstance(repository, dict) or repository.get('private') is not False:
        raise ValueError('I could not find that public GitHub repository. Check the owner and repository name.')
    with ThreadPoolExecutor(max_workers=2) as workers:
        contents = workers.submit(_github, path + '/contents')
        readme = workers.submit(_github, path + '/readme', raw=True)
        entries = contents.result() or []
        docs = readme.result() or ''
    selected = [entry for entry in entries if isinstance(entry, dict)
                and isinstance(entry.get('name'), str)
                and entry['name'].casefold() in _IMPLEMENTATION_PATHS and entry.get('type') != 'symlink'][:8]
    lines = [(' '.join(line.split())).lstrip('#* ').strip()
             for line in docs.splitlines()[:300]
             if re.match(r'^\s*(?:#{1,6}\s|[A-Za-z])', line)]
    terms = (set(_TERM.findall(question.casefold())) - _COMMON)
    lines = list(dict.fromkeys(line for line in lines if 12 < len(line) < 280))
    lines = sorted(lines, key=lambda line: len(terms.intersection(_TERM.findall(line.casefold()))),
                   reverse=True)[:4]
    language = markdown_literal(str(repository.get('language') or 'Unlisted'))
    branch = quote(str(repository.get('default_branch') or 'HEAD'), safe='')
    description = markdown_literal(str(repository.get('description') or 'No description supplied.')[:300])
    findings = [f'## {markdown_literal(slug)}', description, f'- Primary language: {language}']
    if selected:
        labels = []
        for entry in selected:
            kind = 'tree' if entry.get('type') == 'dir' else 'blob'
            labels.append(f'[{markdown_literal(entry["name"])}]({url}/{kind}/{branch}/{quote(entry["name"])})')
        findings.append('- Root files and directories: ' + ', '.join(labels))
    if lines:
        findings.extend(['\n### What the README describes', *('- ' + markdown_literal(line) for line in lines)])
    findings.extend(['\n### Where to start',
                     'Use the README to map supported features, then trace the relevant entry point and tests.',
                     f'\n[Public repository]({url})'])
    evidence = [{'title': slug, 'url': url,
                 'evidence': [{'text': line} for line in lines] or [{'text': description}]}]
    return {'answer': '\n'.join(findings), 'sources': evidence}


def should_check_public(command, answer):
    """Only escalate clearly uncertain, current public-topic questions automatically."""
    return bool(re.match(r"^\s*(?:(?:I (?:don't|do not) know|I(?:’m|'m| am) (?:not sure|unsure)|"
                         r"I (?:could not|couldn't|can’t|can't) (?:verify|confirm|find))\b)",
                         answer, re.I)
                and len(command) <= 400 and _QUESTION.search(command.strip())
                and _CURRENT.search(command) and not _PRIVATE.search(command)
                and not _OFFENSIVE.search(command) and '://' not in command)


def research_escalation(library, command, *, allow_web=False):
    """Route skill discovery, public repo inspection, and bounded web lookup."""
    command = command.strip()
    if len(command) > 400:
        return None
    skill = _SKILLS.fullmatch(command)
    if skill:
        matches = discover_skills(skill['task'] or '')
        if not matches:
            return {'answer': 'I found no matching installed skill. Tell me what you need the skill to do.'}
        rows = [f'- **{markdown_literal(name)}** — {markdown_literal(description)}' for name, description in matches]
        return {'answer': '## Installed skills\n\n' + '\n'.join(rows), 'tool_used': 'skill discovery'}
    repo = _REPOSITORY.fullmatch(command)
    if repo:
        try:
            result = inspect_public_repository(repo['owner'], repo['name'], repo['question'] or '')
        except ValueError as error:
            return {'answer': str(error), 'tool_used': 'public repository inspection'}
        library.save_evidence(command, {
            'answer': 'Public repository inventory', 'markdown': result['answer'], 'sources': result['sources'],
        })
        return {'answer': result['answer'], 'research': True, 'tool_used': 'public repository inspection'}
    explicit = _PUBLIC.match(command)
    if explicit and _PRIVATE.search(command):
        return {'answer': 'Remove private details and ask again about the public topic.'}
    if explicit and _OFFENSIVE.search(command):
        return {'answer': 'I can help research public documentation, features, and defensive practices.'}
    if explicit or allow_web:
        if _PRIVATE.search(command) or _OFFENSIVE.search(command):
            return None
        query = ('Research ' + command[explicit.end():].strip() if explicit else 'Research ' + command).strip()
        output = research_question(library, query)
        if output and output['answer'].startswith('## Findings'):
            return {**output, 'research': True, 'tool_used': 'God Scrape'}
        return output if explicit else None
    return None
