"""Read a public web source and select text excerpts for the companion."""
import hashlib
import ipaddress
import json
import math
import os
import re
import socket
import subprocess
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

MAX_BYTES = 1_000_000
MAX_REDIRECTS = 3
DOWNLOAD_SECONDS = 8
MAX_SOURCE_TEXT = 5000
MAX_EVIDENCE_BLOCKS = 4
MAX_EXCERPT_CHARS = 1100
STOP_WORDS = {'the', 'are', 'what', 'how', 'this', 'and', 'with', 'does', 'can', 'who', 'where'}
WORD = re.compile(r'[\w\u0900-\u0963\u0971-\u097f]+')

SCRAPLING_READER = """
import json, sys
from scrapling import Selector
page = Selector(sys.stdin.buffer.read(), huge_tree=False)
region = page.css('main, [role="main"]') or page.css('article') or page.css('#content') or page.css('body')
ignored = ('script', 'style', 'noscript', 'nav', 'header', 'footer')
blocks = [block for node in region for block in node.css('p, h1, h2, h3, li')]
text = '\\n'.join(node.get_all_text(separator=' ', strip=True, ignore_tags=ignored)
                 for node in blocks or region)
print(json.dumps({'title': page.css('title::text').get() or '', 'text': text}))
"""


def _public_ip(address):
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped or ip.sixtofour or ip.teredo:
            return False
        # Well-known NAT64 prefixes can translate to a non-public IPv4 address.
        if ip in ipaddress.ip_network('64:ff9b::/96') or ip in ipaddress.ip_network('64:ff9b:1::/48'):
            return False
    return ip.is_global and not (ip.is_reserved or ip.is_multicast)


def _resolve(url):
    if not isinstance(url, str) or len(url) > 2048 or re.search(r'[\x00-\x20\x7f\\]', url):
        raise ValueError('Enter a public HTTP or HTTPS URL.')
    try:
        parts = urlsplit(url)
        if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username is not None:
            raise ValueError('Enter a public HTTP or HTTPS URL without credentials.')
        port = 443 if parts.scheme == 'https' else 80
        if parts.port not in (None, port):
            raise ValueError('Use the standard HTTP or HTTPS port.')
        # Reject address literals and non-DNS spellings, keeping curl and the
        # validation logic in agreement about the hostname.
        host = parts.hostname.rstrip('.').encode('idna').decode('ascii')
        if not re.fullmatch(r'[a-zA-Z0-9.-]+', host) or '.' not in host:
            raise ValueError('Use a public website hostname.')
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if re.fullmatch(r'[\d.]+', host):
                raise ValueError('Use a public website hostname.') from None
        else:
            raise ValueError('Use a public website hostname.')
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise ValueError('Could not resolve the public website.') from exc
    addresses = {entry[4][0] for entry in records}
    if not addresses or not all(_public_ip(address) for address in addresses):
        raise ValueError('This website does not resolve only to public network addresses.')
    address = min(addresses, key=lambda value: (':' in value, value))
    bind = f'[{address}]' if ':' in address else address
    path = quote(parts.path or '/', safe="/%:@!$&'()*+,;=-._~")
    query = quote(parts.query, safe="/?%:@!$&'()*+,;=-._~")
    return urlunsplit((parts.scheme, host, path, query, '')), f'{host}:{port}:{bind}'


def _download(url):
    deadline = time.monotonic() + DOWNLOAD_SECONDS
    with tempfile.TemporaryDirectory(prefix='hey-gig-research-') as temporary:
        output = Path(temporary) / 'page.html'
        for _ in range(MAX_REDIRECTS + 1):
            target, resolve = _resolve(url)
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('Research download budget expired')
                fetched = subprocess.run(
                    ['curl', '--disable', '--silent', '--show-error', '--noproxy', '*',
                     '--globoff', '--proto', '=http,https', '--resolve', resolve,
                     '--max-time', f'{min(7, remaining):.3f}', '--max-filesize', str(MAX_BYTES),
                     '--output', str(output), '--write-out', '%{json}', '--', target],
                    capture_output=True, check=True, timeout=remaining,
                )
                metadata = json.loads(fetched.stdout)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                raise ValueError('The public page could not be fetched within the download limits.') from exc
            if metadata['response_code'] in (301, 302, 303, 307, 308) and metadata.get('redirect_url'):
                url = metadata['redirect_url']
                continue
            if metadata['response_code'] != 200:
                raise ValueError(f"Website returned HTTP {metadata['response_code']}.")
            mime = (metadata.get('content_type') or '').split(';', 1)[0].strip().lower()
            if mime not in ('text/html', 'application/xhtml+xml'):
                raise ValueError('Choose a public HTML page.')
            if output.stat().st_size > MAX_BYTES:
                raise ValueError('The page exceeds the research download limit.')
            return target, output.read_bytes()
    raise ValueError('The page redirects too many times.')


def is_browser_challenge(title):
    return bool(re.match(
        r'^(?:checking your browser|verifying (?:your browser|you are human)|just a moment|'
        r'attention required!.*cloudflare|security verification|recaptcha\b)',
        title.strip(), re.IGNORECASE,
    ))


def _extract(html):
    runtime = Path(os.environ.get('GOD_SCRAPE_RUNTIME',
                                  '~/.local/share/god-scrape/venv')).expanduser()
    try:
        extracted = subprocess.run(
            [str(runtime / 'bin/python'), '-c', SCRAPLING_READER],
            input=html, capture_output=True, check=True, timeout=5,
        )
        result = json.loads(extracted.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError('Page extraction failed. Check the Mac god-scrape installation.') from exc
    if is_browser_challenge(result['title']):
        raise ValueError('This website requires browser verification. Share a readable public source or search for an alternative.')
    lines = list(dict.fromkeys(' '.join(line.split()) for line in result['text'].splitlines() if line.strip()))
    if not lines:
        raise ValueError('No readable text was found on this page.')
    return result['title'][:200], lines


def _tokens(text):
    return [word for word in WORD.findall(text.casefold()) if word not in STOP_WORDS]


def _evidence(lines, question, url):
    if not lines:
        return []
    words = WORD.findall(question.casefold())
    joined = {''.join(words[start:start + width])
              for width in (2, 3) for start in range(len(words) - width + 1)
              if len(''.join(words[start:start + width])) >= 9
              and words[start] not in STOP_WORDS and words[start + width - 1] not in STOP_WORDS}
    vocabulary = set(_tokens(' '.join(lines))) if joined else set()
    matched_compounds = joined & vocabulary
    terms = sorted(set(_tokens(question)) | matched_compounds)
    if terms:
        blocks = [Counter(_tokens(line)) for line in lines]
        lengths = [sum(block.values()) for block in blocks]
        average_length = sum(lengths) / len(blocks) or 1
        weights = {}
        for term in terms:
            frequency = sum(term in block for block in blocks)
            weight = math.log1p((len(blocks) - frequency + 0.5) / (frequency + 0.5))
            weights[term] = 3 * weight if term in matched_compounds else weight
        ranked = []
        for index, block in enumerate(blocks):
            normalization = 1.2 * (0.25 + 0.75 * lengths[index] / average_length)
            score = sum(weights[term] * 2.2 * block[term] / (block[term] + normalization)
                        for term in terms if term in block)
            if score:
                ranked.append((-score, index))
        selected = sorted(index for _, index in sorted(ranked)[:MAX_EVIDENCE_BLOCKS])
    else:
        selected = list(range(min(len(lines), MAX_EVIDENCE_BLOCKS)))
    if not selected:
        return []
    excerpt_size = MAX_EXCERPT_CHARS // len(selected) - 1
    evidence = []
    for index in selected:
        line = lines[index]
        offset = 0
        if len(line) > excerpt_size:
            for match in WORD.finditer(line):
                if match.group().casefold() in terms:
                    offset = max(0, match.start() - excerpt_size // 3)
                    break
        portion = line[offset:offset + excerpt_size].strip()
        digest = hashlib.sha256(f'{url}\0{index}\0{portion}'.encode()).hexdigest()[:16]
        evidence.append({'id': digest, 'block': index + 1, 'text': portion})
    return evidence


def read_public_source(url, question=''):
    """Return verbatim evidence and its public source URL."""
    if not isinstance(question, str) or len(question) > 400:
        raise ValueError('Keep the research question under 400 characters.')
    resolved_url, html = _download(url)
    title, lines = _extract(html)
    body = '\n'.join(lines)
    evidence = _evidence(lines, question, resolved_url)
    return {
        'requested_url': url,
        'retrieved_at': datetime.now(timezone.utc).isoformat(),
        'reader': 'scrapling',
        'answer': '\n'.join(block['text'] for block in evidence)
                  or 'No excerpt matched the question. Review the source text below.',
        'sources': [{'url': resolved_url, 'title': title, 'text': body[:MAX_SOURCE_TEXT],
                     'truncated': len(body) > MAX_SOURCE_TEXT, 'evidence': evidence}],
    }


def compare_sources(urls, question='', *, indexed=None):
    """Return separate excerpts for up to three user-selected public pages."""
    if (not isinstance(urls, list) or not 1 <= len(urls) <= 3
            or any(not isinstance(url, str) or not url.strip() for url in urls)):
        raise ValueError('Enter one to three public page URLs.')
    sources, failures = [], []
    urls = list(dict.fromkeys(url.strip() for url in urls))
    with ThreadPoolExecutor(max_workers=len(urls)) as workers:
        pending = [workers.submit(read_public_source, url, question) for url in urls]
        for url, future in zip(urls, pending):
            try:
                result = future.result()
            except ValueError as error:
                failures.append({'url': url, 'reason': str(error)})
                if not indexed or url not in indexed:
                    continue
                title, text = indexed[url]
                if is_browser_challenge(title):
                    continue
                try:
                    resolved, _ = _resolve(url)
                except ValueError:
                    continue
                lines = [line.strip() for line in text.splitlines() if line.strip()
                         and not re.fullmatch(r'\s*\S+@\S+\.\S+\s*', line)]
                evidence = _evidence(lines, question, resolved)
                result = {'answer': '\n'.join(block['text'] for block in evidence),
                          'sources': [{'url': resolved, 'title': title, 'evidence': evidence,
                                       'via': 'public search index'}]}
            source = result['sources'][0]
            if any(previous['url'] == source['url'] for previous in sources):
                continue
            sources.append({**source, 'excerpt': result['answer']})
    if not sources:
        raise ValueError(failures[0]['reason'])
    matched = sum(bool(source['evidence']) for source in sources)
    if question.strip():
        answer = f'Found matching excerpts in {matched} of {len(sources)} public sources.'
    else:
        answer = f'Read {len(sources)} public sources.'
    return {'answer': answer, 'sources': sources, 'failures': failures, 'matched_sources': matched}


def discover_public_sources(question):
    """Discover candidate URLs with the god-scrape Agent Reach installation."""
    runtime = Path(os.environ.get('GOD_SCRAPE_RUNTIME',
                                  '~/.local/share/god-scrape/venv')).expanduser()
    search = runtime / 'bin' / 'agent-reach'
    try:
        response = subprocess.run(
            [str(search), 'web', 'search', question, '--limit', '3', '--timeout', '10'],
            capture_output=True, check=True, timeout=13,
        )
        data = json.loads(response.stdout)
        items = data['items'] if data.get('ok') else []
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        raise ValueError('Public web search is temporarily unavailable. Try again or provide a source URL.') from exc
    urls = {}
    for item in items:
        url = item.get('url', '')
        if isinstance(url, str) and re.match(r'^https?://', url) and url not in urls:
            title = item.get('title') or ''
            content = item.get('text') or ''
            urls[url] = (str(title)[:250], str(content)[:MAX_SOURCE_TEXT])
    if not urls:
        raise ValueError('Public search found no usable sources. Try adding an institution or a specific topic.')
    return dict(list(urls.items())[:3])


def research_question(library, command):
    requested = re.fullmatch(
        r'(?:(?:can|could|would) you |please )?(?:research|look up|find public (?:information|sources))'
        r'(?: (?:about|on|for))?(?: (.+))?', command.strip(), re.I)
    if not requested:
        return None
    question = (requested[1] or '').strip().rstrip('?.!')
    if not question:
        return {'answer': 'What should I research? A name plus an institution or topic helps me find the right sources.'}
    try:
        urls = re.findall(r'https?://[^\s<>()]+', question)
        if urls:
            result = compare_sources(list(dict.fromkeys(urls))[:3], question)
        else:
            indexed = discover_public_sources(question)
            result = compare_sources(list(indexed), question, indexed=indexed)
    except ValueError as error:
        return {'answer': str(error)}
    sources = [{key: item[key] for key in ('url', 'title', 'excerpt', 'evidence', 'via') if key in item}
               for item in result['sources']]
    if not result['matched_sources']:
        return {'answer': 'I could not find a passage that answers the question. Try adding the person’s name or institution, or share another public source.'}
    sources = [source for source in sources if source.get('evidence')]
    findings = ['## Findings']
    references = ['## Sources']
    for index, source in enumerate(sources, 1):
        title = markdown_literal(source['title'] or f'Source {index}')
        note = ' (via public search index)' if source.get('via') else ''
        references.append(f'{index}. [{title}](<{source["url"]}>){note}')
        for block in source['evidence'][:2]:
            excerpt = re.sub(r'\S+@\S+\.\S+', '[email omitted]', block['text'])
            excerpt = excerpt[:260] + ('…' if len(excerpt) > 260 else '')
            findings.append(f'- {markdown_literal(excerpt)} [{index}]')
    report = '\n'.join(findings) + '\n\n' + '\n'.join(references)
    library.save_evidence(question, {'answer': result['answer'], 'markdown': report, 'sources': sources})
    return {'answer': report}


def markdown_literal(value):
    """Treat page excerpts and titles as text inside a report."""
    return re.sub(r'([\\`*_[\]<>!~|$])', r'\\\1', ' '.join(value.split()))
