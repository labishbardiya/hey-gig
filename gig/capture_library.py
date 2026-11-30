"""Manually saved camera photos, local analysis, and ordered document exports."""
import base64
from functools import lru_cache
import os
import re
import subprocess
import unicodedata

from gig.library import document_terms
from gig.ocr import MAX_PAGES, searchable_document
from gig.scan import extract_lines, inspect_page, read_qr
from gig.vision import VisionUnavailable, answer_frame

SCHEMA = """
CREATE TABLE IF NOT EXISTS captures (
    id INTEGER PRIMARY KEY, jpeg BLOB NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    status TEXT NOT NULL DEFAULT 'pending',
    text TEXT NOT NULL DEFAULT '', language TEXT NOT NULL DEFAULT '',
    quality TEXT NOT NULL DEFAULT 'unknown', qr TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    description_status TEXT NOT NULL DEFAULT 'pending',
    document_candidate INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS captures_status ON captures(status, id);
CREATE INDEX IF NOT EXISTS captures_description_status ON captures(description_status, id);
CREATE TABLE IF NOT EXISTS document_captures (
    document_id INTEGER NOT NULL REFERENCES documents(id),
    page INTEGER NOT NULL, capture_id INTEGER NOT NULL REFERENCES captures(id),
    PRIMARY KEY (document_id, page)
);
"""
INDEX = """
CREATE VIRTUAL TABLE IF NOT EXISTS capture_index USING fts5(
    text, description, content='captures', content_rowid='id',
    tokenize="unicode61 categories 'L* N* Co M*'"
);
CREATE TRIGGER IF NOT EXISTS index_capture_update AFTER UPDATE OF text, description ON captures BEGIN
    INSERT INTO capture_index (capture_index, rowid, text, description)
    VALUES ('delete', old.id, old.text, old.description);
    INSERT INTO capture_index (rowid, text, description) VALUES (new.id, new.text, new.description);
END;
CREATE TRIGGER IF NOT EXISTS index_capture_insert AFTER INSERT ON captures BEGIN
    INSERT INTO capture_index (rowid, text, description) VALUES (new.id, new.text, new.description);
END;
"""
_FIELDS = ('id, created, status, text, language, quality, qr, description, '
           'description_status, document_candidate')
_DEVANAGARI = re.compile(r'[\u0900-\u097f]')
_OCR_ERRORS = (ValueError, ImportError, OSError, subprocess.SubprocessError)


@lru_cache(maxsize=1)
def hindi_installed():
    try:
        output = subprocess.run(['tesseract', '--list-langs'], check=True, capture_output=True,
                                text=True, timeout=5)
        return 'hin' in output.stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return False


def recognize(jpeg, layout):
    """Pick English or English/Hindi from detected script and recognized glyphs."""
    bilingual = hindi_installed()
    if bilingual:
        try:
            result = subprocess.run(['tesseract', 'stdin', 'stdout', '--psm', '0'],
                                    input=jpeg, capture_output=True, timeout=7)
            if result.returncode == 0 and b'Script: Devanagari' in result.stdout:
                return 'eng+hin', extract_lines(jpeg, language='eng+hin', layout=layout)
        except _OCR_ERRORS:
            pass

    lines = extract_lines(jpeg, language='eng', layout=layout)
    if bilingual and any(_DEVANAGARI.search(line['text']) for line in lines):
        return 'eng+hin', lines
    words = [word for line in lines for word in line['words']]
    confidence = sum(word['confidence'] for word in words) / max(1, len(words))
    # OSD needs many letters. On signs or poor English recognition, try mixed
    # OCR and select it only when it found actual Devanagari with usable confidence.
    if bilingual and confidence < .72:
        try:
            mixed = extract_lines(jpeg, language='eng+hin', layout=layout)
        except _OCR_ERRORS:
            return 'eng', lines
        if any(_DEVANAGARI.search(word['text']) and word['confidence'] >= .45
               for line in mixed for word in line['words']):
            return 'eng+hin', mixed
    return 'eng', lines


def image_quality(jpeg):
    import cv2
    import numpy as np

    try:
        gray = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    except cv2.error as error:
        raise ValueError('The camera image is not readable.') from error
    if gray is None or min(gray.shape) < 32:
        raise ValueError('The camera image is not readable.')
    height, width = gray.shape
    if width > 320:
        gray = cv2.resize(gray, (320, max(1, round(height * 320 / width))), interpolation=cv2.INTER_AREA)
    if gray.std() < 8 or cv2.Laplacian(gray, cv2.CV_32F).var() < 24:
        return 'low_detail'
    return 'clear'


def _metadata(row):
    capture = dict(row)
    capture['document_candidate'] = bool(capture['document_candidate'])
    return capture


class Captures:
    def __init__(self, library):
        self.library = library
        with library.connect() as db:
            db.executescript(SCHEMA)
            if library.document_fts:
                exists = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='capture_index'").fetchone()
                db.executescript(INDEX)
                if not exists:
                    db.execute("INSERT INTO capture_index (capture_index) VALUES ('rebuild')")

    def add(self, jpeg):
        with self.library.connect() as db:
            identifier = db.execute('INSERT INTO captures (jpeg) VALUES (?)', (jpeg,)).lastrowid
            self.library.event(db, f'Saved photo {identifier}')
            return _metadata(db.execute(f'SELECT {_FIELDS} FROM captures WHERE id=?', (identifier,)).fetchone())

    def snapshot(self):
        with self.library.connect() as db:
            return [_metadata(row) for row in db.execute(
                f'SELECT {_FIELDS} FROM captures ORDER BY id DESC LIMIT 100')]

    def image(self, identifier):
        with self.library.connect() as db:
            row = db.execute('SELECT jpeg FROM captures WHERE id=?', (identifier,)).fetchone()
            return row['jpeg'] if row else None

    def _next(self, field):
        predicate = ("description_status='pending' AND status<>'pending'" if field == 'description_status'
                     else "status='pending'")
        with self.library.connect() as db:
            return db.execute(
                f"SELECT id,jpeg,quality FROM captures WHERE {predicate} ORDER BY id LIMIT 1").fetchone()

    def inspect_next(self, allowed):
        row = self._next('status')
        if row is None or not allowed():
            return
        jpeg = row['jpeg']
        quality, qr, document = 'unknown', '', False
        try:
            import cv2

            quality = image_quality(jpeg)
            try:
                qr = read_qr(jpeg)['text']
                document = bool(inspect_page(jpeg).get('jpeg'))
            except cv2.error:
                pass
        except (ImportError, ValueError):
            pass
        if not allowed():
            return
        try:
            language, lines = recognize(jpeg, 'document' if document else 'sparse')
            text = unicodedata.normalize('NFKC', '\n'.join(line['text'] for line in lines))[:16000]
            status = 'ready'
        except _OCR_ERRORS:
            status, text, language = 'unavailable', '', ''
        if allowed():
            with self.library.connect() as db:
                db.execute("""UPDATE captures SET status=?, text=?, language=?, quality=?, qr=?, document_candidate=?
                              WHERE id=?""", (status, text, language, quality, qr, int(document), row['id']))

    def describe_next(self, allowed):
        row = self._next('description_status')
        if row is None or not allowed():
            return
        question = ('Describe the visible scene for later lookup. Name visible objects and locations only '
                    'when supported by the image. Mark ambiguous objects or text as unclear.')
        if row['quality'] == 'low_detail':
            question += ' This image has low detail. State what is discernible and what cannot be read reliably.'
        try:
            provider = os.environ.get('GIG_CAPTURE_VISION_PROVIDER', 'local')
            description = answer_frame(
                row['jpeg'], question, provider=provider,
                cloud_model=os.environ.get('GIG_NVIDIA_CAPTURE_MODEL'),
            ).strip()[:1000]
            status = 'ready' if description else 'unavailable'
        except (VisionUnavailable, ValueError, OSError):
            description, status = '', 'unavailable'
        if allowed():
            with self.library.connect() as db:
                db.execute('UPDATE captures SET description=?, description_status=? WHERE id=?',
                           (description, status, row['id']))

    def create_pdf(self, identifiers, mode):
        if mode not in ('photo', 'document'):
            raise ValueError('Choose photo or document mode.')
        if (not isinstance(identifiers, list) or not 1 <= len(identifiers) <= MAX_PAGES
                or any(type(value) is not int or not 1 <= value < 10**18 for value in identifiers)
                or len(set(identifiers)) != len(identifiers)):
            raise ValueError('Select between one and twenty different saved photos.')
        with self.library.connect() as db:
            rows = {row['id']: row for row in db.execute(
                'SELECT id, jpeg, language FROM captures WHERE id IN (' +
                ','.join('?' for _ in identifiers) + ')', identifiers)}
        pages, languages = [], []
        for identifier in identifiers:
            row = rows.get(identifier)
            if row is None:
                raise ValueError(f'Photo {identifier} is unavailable.')
            jpeg = row['jpeg']
            if mode == 'document':
                page = inspect_page(jpeg)
                if not page.get('jpeg'):
                    raise ValueError(f"Photo {identifier}: {page['status']} Choose full photos to keep the original image.")
                jpeg = base64.b64decode(page['jpeg'])
            language = row['language']
            if not language:
                language, _ = recognize(jpeg, 'document' if mode == 'document' else 'sparse')
            pages.append(jpeg)
            languages.append(language)
        pdf, text = searchable_document(
            pages, layout='document' if mode == 'document' else 'sparse', page_languages=languages)
        with self.library.connect() as db:
            document = self.library.add_document(pdf, len(pages), page_texts=text, transaction=db)
            db.executemany('INSERT INTO document_captures VALUES (?,?,?)',
                           ((document, page, identifier) for page, identifier in enumerate(identifiers, 1)))
        return {'document': document, 'pages': len(pages)}


def search_capture_memory(library, question, limit=3):
    """Retrieve only saved photo evidence and identify any derived PDF pages."""
    terms = document_terms(question)
    if not terms:
        return []
    with library.connect() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='captures'").fetchone():
            return []
        if library.document_fts and db.execute("SELECT 1 FROM sqlite_master WHERE name='capture_index'").fetchone():
            rows = db.execute("""
                SELECT c.id AS capture,
                       snippet(capture_index, 0, '', '', ' … ', 24) AS text,
                       snippet(capture_index, 1, '', '', ' … ', 24) AS description, c.quality
                FROM capture_index JOIN captures c ON c.id=capture_index.rowid
                WHERE capture_index MATCH ? ORDER BY rank, c.id DESC LIMIT ?
            """, (' OR '.join(f'"{term}"' for term in terms), limit)).fetchall()
        else:
            conditions = ' OR '.join(
                'instr(lower(text), ?) > 0 OR instr(lower(description), ?) > 0' for _ in terms)
            rows = db.execute(
                f'SELECT id AS capture, substr(text,1,450) AS text, substr(description,1,450) AS description, '
                f'quality FROM captures WHERE {conditions} ORDER BY id DESC LIMIT ?',
                [value for term in terms for value in (term, term)] + [limit]).fetchall()
        return [{**dict(row), 'pdf_pages': [dict(item) for item in db.execute(
            'SELECT document_id AS document, page FROM document_captures WHERE capture_id=? '
            'ORDER BY document_id DESC LIMIT 3', (row['capture'],))]} for row in rows]
