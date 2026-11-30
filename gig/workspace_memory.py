"""Bounded retrieval across the Hey GIG workspace for the shared assistant."""
import re

from gig.capture_library import search_capture_memory

_STOP = set('about been can could did does for from have how its just last me'
            ' my please show tell that the their then there these they this'
            ' what when where which who will with would you your'.split())
_WORD = re.compile(r'[^\W\d_]{3,}')


def workspace_context(library, memory, question):
    words = sorted(set(_WORD.findall(question.casefold())) - _STOP)[:8]
    state = library.snapshot()
    recent = library.conversation(6)
    photos = search_capture_memory(library, question)
    scans = library.search_document_memory(question, limit=3) if words else []
    referenced = sorted({hit['document'] for hit in scans} |
                        {link['document'] for photo in photos for link in photo['pdf_pages']})[:6]
    with library.connect() as db:
        older = []
        if words:
            conditions = ' OR '.join(
                'instr(lower(prompt), ?) > 0 OR instr(lower(answer), ?) > 0'
                for _ in words)
            params = [recent[0]['id'] if recent else 0]
            for word in words:
                params.extend((word, word))
            older = [dict(row) for row in db.execute(
                f'SELECT prompt, answer, source FROM conversation WHERE id < ? AND ({conditions}) '
                'ORDER BY id DESC LIMIT 4', params)]
        tables = {row['name'] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('calls','deliveries','agent_routines')")}
        calls = [dict(row) for row in db.execute(
            'SELECT id, status FROM calls ORDER BY id DESC LIMIT 5')] if 'calls' in tables else []
        deliveries = [dict(row) for row in db.execute(
            'SELECT id, document_id, channel, state FROM deliveries ORDER BY id DESC LIMIT 5'
        )] if 'deliveries' in tables else []
        routines = [dict(row) for row in db.execute(
            'SELECT name, state FROM agent_routines ORDER BY name LIMIT 12'
        )] if 'agent_routines' in tables else []
        document_links = []
        if referenced and 'deliveries' in tables:
            placeholders = ','.join('?' for _ in referenced)
            document_links = [dict(row) for row in db.execute(
                f'SELECT document_id AS document, channel, state FROM deliveries '
                f'WHERE document_id IN ({placeholders}) ORDER BY id DESC LIMIT 6', referenced)]
    ranked = []
    for entry in library.recent_evidence():
        sources = []
        for item in entry.get('sources', [])[:3]:
            passages = [p.get('text', '')[:400] for p in item.get('evidence', [])[:2]]
            sources.append({'title': item.get('title'), 'url': item.get('url'), 'passages': passages})
        searchable = entry['question'] + ' ' + ' '.join(
            (source['title'] or '') + ' ' + ' '.join(source['passages']) for source in sources)
        score = len(set(words) & set(_WORD.findall(searchable.casefold())))
        if score:
            ranked.append((score, {'question': entry['question'], 'sources': sources}))

    def turns(rows):
        return [{'prompt': row['prompt'], 'answer': row['answer'][:650], 'source': row['source']} for row in rows]

    return {
        'preferences': memory.snapshot() if memory else {},
        'conversation': turns(recent),
        'related_older_conversation': turns(older),
        'research': [entry for _, entry in sorted(ranked, key=lambda hit: hit[0], reverse=True)[:2]],
        'photos': photos,
        'scans': scans,
        'document_deliveries': document_links,
        'recent_documents': state['documents'][:5],
        'reminders': [{'title': row['title'], 'due': row['due']}
                      for row in state['reminders'] if row['state'] == 'scheduled'][:12],
        'routines': [*routines, *[{'name': row['name'], 'action': row['action']} for row in state['routines'][:12]]],
        'calls': calls,
        'deliveries': deliveries,
        'activity': [row['message'] for row in state['activity'][:8]],
    }
