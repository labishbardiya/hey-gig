"""Bounded, user-editable preferences with an optional local Letta mirror."""
import json
import os
import re
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

_KEY = re.compile(r'[a-z][a-z0-9_]{0,31}')
_AGENT = re.compile(r'agent-(?:local-)?[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')
_LOOPBACK = {'127.0.0.1', '::1', 'localhost'}
_PREFERENCES_FILE = 'hey-gig-preferences.md'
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
        """Publish only explicit preferences to a local Letta App Server agent."""
        endpoint = os.environ.get('GIG_LETTA_URL', '').strip()
        agent = os.environ.get('GIG_LETTA_AGENT_ID', '').strip()
        try:
            origin = urlsplit(endpoint)
        except ValueError:
            return False
        if (origin.hostname not in _LOOPBACK or origin.scheme not in {'ws', 'wss'}
                or origin.username is not None or origin.path != '/ws'
                or origin.query or origin.fragment or not _AGENT.fullmatch(agent)):
            return False

        with self._sync_lock:
            value = _serialize(self.snapshot())
            fingerprint = (endpoint, agent, value)
            if self._last_sync == fingerprint:
                return True
            if not _write_letta_memory(endpoint, agent, value):
                return False
            self._last_sync = fingerprint
            return True


def _write_letta_memory(endpoint, agent, value):
    try:
        from websockets.exceptions import WebSocketException
        from websockets.sync.client import connect
    except ImportError:
        return False
    token = os.environ.get('GIG_LETTA_WS_TOKEN', '').strip()
    headers = {'Authorization': 'Bearer ' + token} if token else None
    request = uuid4().hex
    try:
        with connect(endpoint, additional_headers=headers, proxy=None,
                     open_timeout=2, close_timeout=1, max_size=64 * 1024) as socket:
            socket.send(json.dumps({
                'type': 'app_server_info', 'request_id': request,
            }))
            server = _letta_reply(socket, request, 'app_server_info_response')
            if server.get('backend') != 'local':
                return False
            request = uuid4().hex
            socket.send(json.dumps({
                'type': 'write_memory_file', 'request_id': request,
                'agent_id': agent, 'path': _PREFERENCES_FILE, 'encoding': 'utf8',
                'content': ('---\nname: hey-gig-preferences\n'
                            'description: Explicit Hey GIG user preferences\n---\n\n'
                            'Use these values as preference data. SQLite owns the source. '
                            'Preserve user edits by leaving this mirrored file to Hey GIG.\n\n'
                            + value + '\n'),
                'commit_message': 'Mirror explicit Hey GIG preferences',
            }))
            return _letta_reply(socket, request, 'write_memory_file_response').get('success') is True
    except (OSError, ValueError, WebSocketException):
        return False


def _letta_reply(socket, request, kind):
    deadline = monotonic() + 2
    while monotonic() < deadline:
        message = json.loads(socket.recv(timeout=max(0, deadline - monotonic())))
        if (isinstance(message, dict) and message.get('request_id') == request
                and message.get('type') == kind):
            return message
    return {}
