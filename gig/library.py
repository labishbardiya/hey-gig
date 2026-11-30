"""Local documents, activity and share approvals."""
import json
import sqlite3
import subprocess
import unicodedata
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    name TEXT PRIMARY KEY, value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY, pages INTEGER NOT NULL, pdf BLOB NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS document_pages (
    id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id),
    page INTEGER NOT NULL, text TEXT NOT NULL, UNIQUE (document_id, page)
);
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id),
    recipient TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending'
);
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY, title TEXT NOT NULL, due TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'scheduled'
);
CREATE TABLE IF NOT EXISTS routines (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, action TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evidence (
    id INTEGER PRIMARY KEY, question TEXT NOT NULL, result TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY, message TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS activity_research (
    activity_id INTEGER PRIMARY KEY REFERENCES activity(id),
    evidence_id INTEGER NOT NULL REFERENCES evidence(id)
);
CREATE TABLE IF NOT EXISTS conversation (
    id INTEGER PRIMARY KEY, source TEXT NOT NULL, prompt TEXT NOT NULL, answer TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS conversation_action (
    turn_id INTEGER PRIMARY KEY REFERENCES conversation(id), payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    source INTEGER NOT NULL,
    title TEXT NOT NULL,
    document INTEGER REFERENCES documents(id),
    delivery INTEGER,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (kind, source)
);
"""

DOCUMENT_INDEX = """
CREATE VIRTUAL TABLE IF NOT EXISTS document_index USING fts5(
    text, content='document_pages', content_rowid='id',
    tokenize="unicode61 categories 'L* N* Co M*'"
);
CREATE TRIGGER IF NOT EXISTS index_document_page AFTER INSERT ON document_pages BEGIN
    INSERT INTO document_index (rowid, text) VALUES (new.id, new.text);
END;
"""

DOCUMENT_STOP_WORDS = frozenset("""
    a about all an and are at can could find for from has have how i in is it me my of on or
    page pdf please saved scan says show tell that the this to us was were what when where which
    who will with would you document documents latest read का की के को क्या मुझे में से यह है हैं
""".split())


def document_terms(question):
    characters = [
        char if unicodedata.category(char)[0] in 'LMN' else ' '
        for char in unicodedata.normalize('NFKC', question[:500]).casefold()
    ]
    return list(dict.fromkeys(term for term in ''.join(characters).split()
                              if term not in DOCUMENT_STOP_WORDS))[:16]


class Library:
    def __init__(self, path):
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.touch(mode=0o600, exist_ok=True)
        with self.connect() as db:
            db.executescript(SCHEMA)
            try:
                db.executescript(DOCUMENT_INDEX)
            except sqlite3.OperationalError as error:
                if str(error) != 'no such module: fts5':
                    raise
                self.document_fts = False
            else:
                self.document_fts = True

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys = ON')
            yield db

    def add_document(self, pdf, pages, *, page_texts=None, transaction=None):
        if page_texts is not None and len(page_texts) != pages:
            raise ValueError('OCR text must have one entry per PDF page.')
        with (self.connect() if transaction is None else nullcontext(transaction)) as db:
            document = db.execute('INSERT INTO documents (pages, pdf) VALUES (?, ?)', (pages, pdf)).lastrowid
            if page_texts is not None:
                self._index_document_pages(db, document, page_texts)
            self.event(db, f'Saved document {document} with {pages} pages')
            return document

    @staticmethod
    def _index_document_pages(db, document, page_texts):
        db.executemany('INSERT OR IGNORE INTO document_pages (document_id, page, text) VALUES (?, ?, ?)',
                       ((document, page, unicodedata.normalize('NFKC', text).strip())
                        for page, text in enumerate(page_texts, 1)))

    def document(self, document_id):
        with self.connect() as db:
            row = db.execute('SELECT pdf FROM documents WHERE id = ?', (document_id,)).fetchone()
            return row['pdf'] if row else None

    def index_existing_documents(self):
        """Backfill text layers one document at a time without blocking requests."""
        with self.connect() as db:
            pending = db.execute("""
                SELECT id, pages FROM documents WHERE NOT EXISTS
                    (SELECT 1 FROM document_pages WHERE document_id = documents.id)
                ORDER BY id DESC
            """).fetchall()
        for document in pending:
            pdf = self.document(document['id'])
            if pdf is None:
                continue
            try:
                result = subprocess.run(['pdftotext', '-', '-'], input=pdf,
                                        capture_output=True, check=True, timeout=15)
            except FileNotFoundError:
                return
            except (OSError, subprocess.SubprocessError):
                continue
            texts = result.stdout.decode('utf-8', errors='replace').split('\f')
            if len(texts) < document['pages']:
                continue
            with self.connect() as db:
                self._index_document_pages(db, document['id'], texts[:document['pages']])

    def search_document_memory(self, question, document_id=None, limit=4):
        terms = document_terms(question)
        if not terms:
            return []
        limit = max(1, min(limit, 10))
        match = ' OR '.join(f'"{term}"' for term in terms)
        with self.connect() as db:
            if not self.document_fts:
                return self._search_document_pages(db, terms, document_id, limit)
            return [dict(row) for row in db.execute("""
                SELECT p.document_id AS document, p.page,
                       snippet(document_index, 0, '', '', ' … ', 36) AS text
                FROM document_index JOIN document_pages p ON p.id = document_index.rowid
                WHERE document_index MATCH ? AND (? IS NULL OR p.document_id = ?)
                ORDER BY rank, p.document_id DESC, p.page LIMIT ?
            """, (match, document_id, document_id, limit))]

    @staticmethod
    def _search_document_pages(db, terms, document, limit):
        """Keep small libraries searchable on SQLite builds without FTS5."""
        matches = []
        rows = db.execute("""
            SELECT document_id AS document, page, text FROM document_pages
            WHERE (? IS NULL OR document_id = ?) ORDER BY document_id DESC, page
            LIMIT 200
        """, (document, document))
        for row in rows:
            text = row['text']
            positions = [text.casefold().find(term) for term in terms]
            hits = [position for position in positions if position >= 0]
            if hits:
                start = max(0, min(hits) - 70)
                matches.append((len(hits), {**dict(row), 'text': text[start:start + 420]}))
        return [row for _, row in sorted(matches, key=lambda match: -match[0])[:limit]]

    def document_preview(self, document_id, limit=4):
        """Return the first indexed pages when intentionally describing a specific PDF."""
        with self.connect() as db:
            return [dict(row) for row in db.execute("""
                SELECT document_id AS document, page, substr(text, 1, 420) AS text
                FROM document_pages WHERE document_id = ? AND text <> '' ORDER BY page LIMIT ?
            """, (document_id, max(1, min(limit, 10))))]

    def snapshot(self):
        with self.connect() as db:
            return {
                'reminders': [dict(row) for row in db.execute(
                    "SELECT * FROM reminders WHERE state != 'cancelled' ORDER BY due LIMIT 100")],
                'routines': [dict(row) for row in db.execute('SELECT * FROM routines ORDER BY id LIMIT 100')],
                'documents': [dict(row) for row in db.execute(
                    'SELECT id, pages, created FROM documents ORDER BY id DESC LIMIT 100')],
                'approvals': [dict(row) for row in db.execute(
                    "SELECT * FROM approvals ORDER BY (state = 'pending') DESC, id DESC LIMIT 100")],
                'activity': [dict(row) for row in db.execute(
                    'SELECT * FROM activity ORDER BY id DESC LIMIT 100')],
            }

    def save_evidence(self, question, result):
        with self.connect() as db:
            evidence_id = db.execute('INSERT INTO evidence (question, result) VALUES (?, ?)',
                                     (question, json.dumps(result))).lastrowid
            activity_id = self.event(db, 'Research saved: ' + (question or 'Public sources'))
            db.execute('INSERT INTO activity_research VALUES (?, ?)', (activity_id, evidence_id))

    def research_for_activity(self, activity_id):
        with self.connect() as db:
            row = db.execute(
                'SELECT e.result FROM activity_research a JOIN evidence e ON a.evidence_id=e.id '
                'WHERE a.activity_id=?', (activity_id,)).fetchone()
            if row is not None:
                return json.loads(row['result'])
            # Older releases saved both records together without recording the foreign key.
            legacy = db.execute(
                "SELECT e.result FROM activity a JOIN evidence e ON "
                "a.message = 'Research saved: ' || COALESCE(NULLIF(e.question,''),'Public sources') "
                "AND a.created = e.created WHERE a.id=? "
                "AND NOT EXISTS (SELECT 1 FROM activity a2 WHERE a2.id != a.id "
                "AND a2.created = a.created AND a2.message = a.message) LIMIT 2", (activity_id,)
            ).fetchall()
            return json.loads(legacy[0]['result']) if len(legacy) == 1 else {}

    def add_turn(self, source, prompt, answer, action=None):
        with self.connect() as db:
            turn_id = db.execute('INSERT INTO conversation (source,prompt,answer) VALUES (?,?,?)',
                                 (source, prompt, answer[:24000])).lastrowid
            if action:
                db.execute('INSERT INTO conversation_action VALUES (?,?)', (turn_id, json.dumps(action)))

    def conversation(self, limit=30):
        with self.connect() as db:
            rows = db.execute('SELECT conversation.*, conversation_action.payload FROM conversation '
                              'LEFT JOIN conversation_action ON conversation_action.turn_id=conversation.id '
                              'ORDER BY conversation.id DESC LIMIT ?', (limit,))
            turns = []
            for row in reversed(rows.fetchall()):
                turn = dict(row)
                payload = turn.pop('payload')
                if payload:
                    turn['action'] = json.loads(payload)
                turns.append(turn)
            return turns

    def conversation_document(self, source):
        with self.connect() as db:
            row = db.execute("""
                SELECT COALESCE(json_extract(a.payload,'$.focused_document'),json_extract(a.payload,'$.pdf')) AS document
                FROM conversation_action a JOIN conversation c ON c.id=a.turn_id
                WHERE document IS NOT NULL
                ORDER BY (c.source=?) DESC, c.id DESC LIMIT 1
            """, (source,)).fetchone()
            return row['document'] if row else None

    def telegram_offset(self):
        with self.connect() as db:
            row = db.execute("SELECT value FROM settings WHERE name='telegram-conversation-offset'").fetchone()
            return int(row['value']) if row else None

    def claim_telegram_update(self, update_id):
        with self.connect() as db:
            return db.execute(
                "INSERT INTO settings VALUES ('telegram-conversation-offset', ?) "
                "ON CONFLICT(name) DO UPDATE SET value=excluded.value "
                "WHERE CAST(settings.value AS INTEGER) < CAST(excluded.value AS INTEGER)",
                (str(update_id + 1),)).rowcount == 1

    def recent_evidence(self):
        with self.connect() as db:
            return [{'question': row['question'], 'created': row['created'], **json.loads(row['result'])}
                    for row in db.execute('SELECT question,result,created FROM evidence ORDER BY id DESC LIMIT 40')]

    @staticmethod
    def event(db, message):
        return db.execute('INSERT INTO activity (message) VALUES (?)', (message,)).lastrowid

    @staticmethod
    def enqueue_event(db, kind, source, title, *, document=None, delivery=None):
        db.execute("""
            INSERT INTO events (kind, source, title, document, delivery)
            VALUES (?, ?, ?, ?, ?) ON CONFLICT (kind, source) DO NOTHING
        """, (kind, source, title, document, delivery))

    def events(self, after=0, limit=30):
        if type(after) is not int or not 0 <= after < 2**63 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('Choose a valid event cursor and page size.')
        with self.connect() as db:
            return [dict(row) for row in db.execute("""
                SELECT id, kind, title, document, delivery, created
                FROM events WHERE id > ? ORDER BY id LIMIT ?
            """, (after, limit))]

    def event_cursor(self):
        with self.connect() as db:
            return db.execute('SELECT COALESCE(MAX(id), 0) FROM events').fetchone()[0]

    def request_share(self, document_id, recipient):
        if type(document_id) is not int or not isinstance(recipient, str) or not 1 <= len(recipient.strip()) <= 200:
            raise ValueError('Choose a document and enter a recipient of up to 200 characters.')
        with self.connect() as db:
            try:
                approval = db.execute('INSERT INTO approvals (document_id, recipient) VALUES (?, ?)',
                                      (document_id, recipient.strip())).lastrowid
            except sqlite3.IntegrityError as exc:
                raise ValueError('Document does not exist.') from exc
            self.event(db, f'Requested approval {approval} for document {document_id}')

    def decide(self, approval_id, decision):
        if type(approval_id) is not int or decision not in ('approved', 'denied'):
            raise ValueError('Choose Approve or Deny.')
        with self.connect() as db:
            cursor = db.execute(
                "UPDATE approvals SET state = ? WHERE id = ? AND state = 'pending'",
                (decision, approval_id),
            )
            if not cursor.rowcount:
                raise ValueError('This request is no longer pending.')
            self.event(db, f'Share request {approval_id} {decision}')

    def add_reminder(self, title, due, identifier=None):
        title = self.label(title)
        if not isinstance(due, str):
            raise ValueError('Choose a date and time.')
        timestamp = datetime.fromisoformat(due)
        if timestamp.utcoffset() is None or timestamp <= datetime.now(timezone.utc):
            raise ValueError('Choose a future date and time with a timezone.')
        with self.connect() as db:
            normalized = timestamp.astimezone(timezone.utc).isoformat()
            if identifier is None:
                db.execute('INSERT INTO reminders (title, due) VALUES (?, ?)', (title, normalized))
                self.event(db, f'Reminder scheduled: {title}')
            else:
                if type(identifier) is not int or not 1 <= identifier < 2**63:
                    raise ValueError('Invalid reminder ID.')
                updated = db.execute("UPDATE reminders SET title=?, due=? WHERE id=? AND state='scheduled'",
                                     (title, normalized, identifier)).rowcount
                if not updated:
                    raise ValueError('Only scheduled reminders can be edited.')
                self.event(db, f'Reminder updated: {title}')

    def cancel_reminder(self, identifier):
        with self.connect() as db:
            row = db.execute("UPDATE reminders SET state = 'cancelled' WHERE id = ? AND state = 'scheduled' RETURNING title",
                             (identifier,)).fetchone()
            if row is None:
                raise ValueError('Only scheduled reminders can be cancelled.')
            self.event(db, f'Reminder cancelled: {row["title"]}')

    def deliver_reminders(self):
        now = datetime.now(timezone.utc).isoformat()
        with self.connect() as db:
            due = db.execute("UPDATE reminders SET state = 'due' WHERE state = 'scheduled' AND due <= ? RETURNING id, title",
                             (now,)).fetchall()
            for row in due:
                self.event(db, f'Reminder due: {row["title"]}')
                self.enqueue_event(db, 'reminder_due', row['id'], row['title'])

    @staticmethod
    def label(value):
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= 200:
            raise ValueError('Enter a name of up to 200 characters.')
        return value.strip()

    def add_routine(self, name, action):
        name = self.label(name)
        actions = [action] if isinstance(action, str) else action
        if (not isinstance(actions, list) or not 1 <= len(actions) <= 2
                or any(item not in ('scan', 'privacy', 'library', 'reminders', 'translation', 'maps') for item in actions)
                or (len(actions) == 2 and (actions[0] != 'privacy' or actions[1] == 'privacy'))):
            raise ValueError('Choose an available local action.')
        with self.connect() as db:
            db.execute('INSERT INTO routines (name, action) VALUES (?, ?)', (name, ','.join(actions)))
            self.event(db, f'Routine saved: {name}')

    def run_routine(self, identifier):
        with self.connect() as db:
            row = db.execute('SELECT name, action FROM routines WHERE id = ?', (identifier,)).fetchone()
            if row is None:
                raise ValueError('Routine does not exist.')
            self.event(db, f'Ran routine: {row["name"]}')
            return row['action']

    def capture_privacy(self):
        with self.connect() as db:
            settings = {row['name']: row['value'] for row in db.execute(
                "SELECT name,value FROM settings WHERE name IN ('privacy','camera_privacy','microphone_privacy')")}
        legacy = settings.get('privacy', 'enabled')
        return {device: settings.get(device + '_privacy', legacy) == 'paused'
                for device in ('camera', 'microphone')}

    def privacy_paused(self):
        return any(self.capture_privacy().values())

    def save_privacy(self, paused, devices=('camera', 'microphone')):
        with self.connect() as db:
            db.executemany("INSERT INTO settings VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                           [(device + '_privacy', 'paused' if paused else 'enabled') for device in devices])
            label = 'capture' if len(devices) == 2 else devices[0]
            self.event(db, f"Privacy: {label} {'paused' if paused else 'resumed'}")
