"""Bounded, user-editable preferences with an optional local Letta mirror."""
import http.client
import json
import os
import re
from threading import Lock
from urllib.parse import urlsplit

_KEY = re.compile(r'[a-z][a-z0-9_]{0,31}')
_BLOCK = re.compile(r'block-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')
_LOOPBACK = {'127.0.0.1', '::1', 'localhost'}
_MAX_PREFERENCES = 12
_MAX_MEMORY_CHARS = 1800


def _serialize(preferences):
    return json.dumps(preferences, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


class PersonalMemory:
    """SQLite is authoritative. Only explicit user edits update preferences."""

    def __init__(self, library):
        self.library = library
        self._sync_lock = Lock()
        self._last_sync = None
        with library.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS personal_preferences
                (key TEXT PRIMARY KEY, value TEXT NOT NULL)""")

    @staticmethod
    def _key(key):
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            raise ValueError('Use a preference key such as spoken_language or reply_style.')
        return key

    @staticmethod
    def _snapshot(db):
        return {row['key']: row['value'] for row in db.execute(
            'SELECT key, value FROM personal_preferences ORDER BY key')}

    def snapshot(self):
        with self.library.connect() as db:
            return self._snapshot(db)

    def get(self, key):
        with self.library.connect() as db:
            row = db.execute('SELECT value FROM personal_preferences WHERE key=?',
                             (self._key(key),)).fetchone()
        return row['value'] if row else None

    def set(self, key, value):
        key = self._key(key)
        if not isinstance(value, str):
            raise ValueError('Enter a preference as text.')
        value = value.strip()
        if not 1 <= len(value) <= 240 or not value.isprintable():
            raise ValueError('Use one line of preference text, up to 240 characters.')
        with self.library.connect() as db:
            db.execute("""INSERT INTO personal_preferences (key, value) VALUES (?, ?)
                          ON CONFLICT (key) DO UPDATE SET value=excluded.value""", (key, value))
            preferences = self._snapshot(db)
            if len(preferences) > _MAX_PREFERENCES or len(_serialize(preferences)) > _MAX_MEMORY_CHARS:
                raise ValueError('Preference memory is full. Shorten or delete an existing preference.')
            return preferences

    def delete(self, key):
        with self.library.connect() as db:
            db.execute('DELETE FROM personal_preferences WHERE key=?', (self._key(key),))
            return self._snapshot(db)

    def sync_letta(self):
        """Publish only the explicit preference block to a configured local Letta service."""
        endpoint = os.environ.get('GIG_LETTA_URL', '').strip()
        block = os.environ.get('GIG_LETTA_BLOCK_ID', '').strip()
        try:
            origin = urlsplit(endpoint)
            port = origin.port
        except ValueError:
            return False
        if (origin.hostname not in _LOOPBACK or origin.scheme not in {'http', 'https'}
                or origin.username is not None or origin.path not in {'', '/'}
                or origin.query or origin.fragment or not _BLOCK.fullmatch(block)):
            return False

        with self._sync_lock:
            value = _serialize(self.snapshot())
            fingerprint = (endpoint, block, value)
            if self._last_sync == fingerprint:
                return True
            headers = {'Content-Type': 'application/json'}
            key = os.environ.get('GIG_LETTA_API_KEY', '').strip()
            if key:
                headers['Authorization'] = 'Bearer ' + key
            protocol = http.client.HTTPSConnection if origin.scheme == 'https' else http.client.HTTPConnection
            connection = protocol(origin.hostname, port, timeout=3)
            try:
                # A redirect is treated as failure so no data or token follows it.
                connection.request('PATCH', '/v1/blocks/' + block,
                                   json.dumps({'value': value, 'read_only': True}).encode(), headers)
                if not 200 <= connection.getresponse().status < 300:
                    return False
            except (OSError, ValueError, http.client.HTTPException):
                return False
            finally:
                connection.close()
            self._last_sync = fingerprint
            return True
