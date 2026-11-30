"""A bounded graph of saved workspace records and their recorded relationships."""
import json

_NODE_GROUPS = (
    ('document', 'SELECT id, id AS label FROM documents ORDER BY id DESC LIMIT 12', 'Scan '),
    ('capture', 'SELECT id, id AS label FROM captures ORDER BY id DESC LIMIT 12', 'Capture '),
    ('delivery', 'SELECT id, channel || \' · \' || state AS label FROM deliveries ORDER BY id DESC LIMIT 12', ''),
    ('research', 'SELECT id, question AS label FROM evidence ORDER BY id DESC LIMIT 12', ''),
    ('activity', 'SELECT id, message AS label FROM activity ORDER BY id DESC LIMIT 12', ''),
    ('conversation', 'SELECT id, prompt AS label FROM conversation ORDER BY id DESC LIMIT 12', ''),
    ('reminder', "SELECT id, title AS label FROM reminders WHERE state != 'cancelled' ORDER BY id DESC LIMIT 12", ''),
    ('routine', 'SELECT id, name AS label FROM routines ORDER BY id DESC LIMIT 12', ''),
    ('agent-routine', 'SELECT name AS id, name AS label FROM agent_routines ORDER BY name LIMIT 12', ''),
    ('preference', 'SELECT key AS id, key AS label FROM personal_preferences ORDER BY key LIMIT 12', ''),
)


def memory_graph(library):
    nodes = {}
    edges = []

    def connect(source, target, relation):
        if source in nodes and target in nodes:
            edges.append({'source': source, 'target': target, 'relation': relation})

    with library.connect() as db:
        db.execute('BEGIN')
        for kind, query, prefix in _NODE_GROUPS:
            for row in db.execute(query):
                identifier = f'{kind}:{row["id"]}'
                nodes[identifier] = {
                    'id': identifier,
                    'kind': kind,
                    'label': (prefix + str(row['label'] or 'Untitled'))[:120],
                }
        pairs = (
            ('document', 'capture', 'created from',
             'SELECT DISTINCT document_id, capture_id FROM document_captures WHERE document_id IN ({})'),
            ('delivery', 'document', 'delivers',
             'SELECT id, document_id FROM deliveries WHERE id IN ({})'),
            ('activity', 'research', 'records',
             'SELECT activity_id, evidence_id FROM activity_research WHERE activity_id IN ({})'),
        )
        for source, target, relation, query in pairs:
            ids = [key.split(':', 1)[1] for key in nodes if key.startswith(source + ':')]
            for left, right in db.execute(query.format(','.join('?' for _ in ids)), ids):
                connect(f'{source}:{left}', f'{target}:{right}', relation)
        ids = [key.split(':', 1)[1] for key in nodes if key.startswith('conversation:')]
        placeholders = ','.join('?' for _ in ids)
        for turn, payload in db.execute(
            f'SELECT turn_id, payload FROM conversation_action WHERE turn_id IN ({placeholders})', ids,
        ):
            action = json.loads(payload)
            references = {action.get('focused_document'), action.get('pdf')}
            for document in sorted(item for item in references if type(item) is int):
                connect(f'conversation:{turn}', f'document:{document}', 'refers to')

    return {'nodes': list(nodes.values()), 'edges': edges}
