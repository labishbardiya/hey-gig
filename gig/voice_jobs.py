"""Persistent, revision-bound Drive proposals created by voice."""
import json
import re


SCHEMA = """
CREATE TABLE IF NOT EXISTS voice_proposals (
    session TEXT NOT NULL,
    revision INTEGER NOT NULL,
    document INTEGER NOT NULL REFERENCES documents(id),
    documents TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('pending', 'superseded', 'approved', 'denied')),
    delivery INTEGER UNIQUE REFERENCES deliveries(id),
    PRIMARY KEY (session, revision)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_pending_voice_proposal
    ON voice_proposals (session) WHERE state = 'pending';
"""


class VoiceJobs:
    def __init__(self, library, deliveries):
        self.library = library
        self.deliveries = deliveries
        with library.connect() as db:
            db.executescript(SCHEMA)

    @staticmethod
    def _validate_session(session):
        if not isinstance(session, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', session):
            raise ValueError('Use a valid conversation ID.')

    @staticmethod
    def _latest(db, session):
        return db.execute("""
            SELECT p.*, d.state AS delivery_state, d.result AS delivery_result
            FROM voice_proposals p LEFT JOIN deliveries d ON d.id = p.delivery
            WHERE p.session = ? ORDER BY p.revision DESC LIMIT 1
        """, (session,)).fetchone()

    @staticmethod
    def _view(row):
        if row is None:
            return None
        return {
            'revision': row['revision'],
            'document': row['document'],
            'title': f'Scan {row["document"]}',
            'documents': json.loads(row['documents']),
            'state': row['delivery_state'] or row['state'],
            'delivery': row['delivery'],
            'result': row['delivery_result'],
        }

    def current(self, session):
        self._validate_session(session)
        with self.library.connect() as db:
            return self._view(self._latest(db, session))

    def _insert(self, db, session, previous, document, documents):
        revision = 1 if previous is None else previous['revision'] + 1
        if previous is not None and previous['state'] == 'pending':
            db.execute("""UPDATE voice_proposals SET state = 'superseded'
                          WHERE session = ? AND revision = ?""", (session, previous['revision']))
        db.execute("""INSERT INTO voice_proposals (session, revision, document, documents, state)
                      VALUES (?, ?, ?, ?, 'pending')""",
                   (session, revision, document, json.dumps(documents)))
        self.library.event(db, f'Drive approval revision {revision}: scan {document} awaiting approval')
        return self._view(self._latest(db, session))

    def propose(self, session, document=None):
        self._validate_session(session)
        if document is not None and (type(document) is not int or not 1 <= document < 2**63):
            raise ValueError('Choose a saved scan.')
        with self.library.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = self._latest(db, session)
            documents = [row['id'] for row in db.execute('SELECT id FROM documents ORDER BY id DESC LIMIT 100')]
            if not documents:
                raise ValueError('Save a scan first.')
            if document is None:
                document = documents[0]
            if document not in documents:
                if not db.execute('SELECT 1 FROM documents WHERE id = ?', (document,)).fetchone():
                    raise ValueError('That scan is unavailable.')
            if previous is not None and previous['document'] == document and (
                    previous['state'] == 'pending' or previous['delivery_state'] in ('queued', 'sending', 'delivered', 'unknown')):
                return self._view(previous)
            return self._insert(db, session, previous, document, documents)

    def revise(self, session, ordinal, revision=None):
        """Resolve a spoken position against the list shown with this approval."""
        self._validate_session(session)
        if type(ordinal) is not int or not 1 <= ordinal <= 100:
            raise ValueError('Choose a position from the scan list.')
        if revision is not None and (type(revision) is not int or revision < 1):
            raise ValueError('Choose the latest approval.')
        with self.library.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = self._latest(db, session)
            if previous is None or previous['state'] != 'pending' or (
                    revision is not None and revision != previous['revision']):
                raise ValueError('This approval is no longer current.')
            documents = json.loads(previous['documents'])
            if ordinal > len(documents):
                raise ValueError('There is no scan at that position.')
            document = documents[ordinal - 1]
            if document == previous['document']:
                return self._view(previous)
            return self._insert(db, session, previous, document, documents)

    def decide(self, session, revision, document, decision):
        """Atomically bind the user's decision to the exact scan and revision."""
        self._validate_session(session)
        if (type(revision) is not int or not 1 <= revision < 2**63
                or type(document) is not int or not 1 <= document < 2**63
                or decision not in ('approve', 'deny')):
            raise ValueError('Choose an approval and a decision.')
        with self.library.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = self._latest(db, session)
            if (previous is None or previous['revision'] != revision
                    or previous['document'] != document or previous['state'] != 'pending'):
                raise ValueError('This approval is no longer current.')
            delivery = None
            if decision == 'approve':
                delivery = self.deliveries.draft({'channel': 'drive', 'document': document}, transaction=db)
                self.deliveries.decide({'id': delivery, 'decision': 'approve'}, transaction=db)
            db.execute("""UPDATE voice_proposals SET state = ?, delivery = ?
                          WHERE session = ? AND revision = ?""",
                       ('approved' if decision == 'approve' else 'denied', delivery, session, revision))
            self.library.event(db, f'Drive approval revision {revision}: scan {document} {decision} decision recorded')
            return self._view(self._latest(db, session))

    def events(self, after=0, limit=30):
        return self.library.events(after, limit)

    def event_cursor(self):
        return self.library.event_cursor()
