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
_SAVE = re.compile(r'(?:please )?remember(?: that)? (.+)', re.IGNORECASE)
_FORGET = re.compile(r'(?:please )?forget(?: (?:that|my))? (.+)', re.IGNORECASE)
_ASSIGNMENT = re.compile(r'(?:my )?([a-z][a-z_ ]{0,31}?)(?:\s*[:=]\s*| is )(.+)', re.IGNORECASE)
_PREFERENCE = re.compile(r'(?:i )?prefer (.+)', re.IGNORECASE)
_SHOW_ALL = re.compile(r'what (?:do you remember about me|are my (?:saved )?preferences)|show (?:my |saved )?preferences', re.IGNORECASE)
_SHOW_ONE = re.compile(r'(?:what is|what s) my (.+)', re.IGNORECASE)
_SENSITIVE = re.compile(r'\b(?:password|passphrase|secret|api[_ ]?key|access[_ ]?token|private[_ ]?key)\b', re.IGNORECASE)


def _serialize(preferences):
    return json.dumps(preferences, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _spoken_key(label):
    key = '_'.join(label.casefold().strip(' .?!').split())
    return key.removeprefix('my_')


def memory_command(memory, command):
    """Handle explicit memory edits before any model or delegated tool runs."""
    text = command.strip()
    save = _SAVE.fullmatch(text)
    forget = _FORGET.fullmatch(text)
    if not (save or forget):
        question = text.rstrip('?.!').replace('’', ' ').replace("'", ' ')
        if _SHOW_ALL.fullmatch(question):
            summary = ', '.join(f'{key.replace("_", " ")}: {value}' for key, value in memory.snapshot().items())
            return {'answer': f'Your saved preferences are {summary}.' if summary else
                    'You have no saved preferences yet.',
                    'history_answer': 'I read your saved preferences.'}
        match = _SHOW_ONE.fullmatch(question)
        if match and _KEY.fullmatch(key := _spoken_key(match[1])) and (value := memory.get(key)) is not None:
            return {'answer': f'I have {value} saved as your {key.replace("_", " ")}.',
                    'history_answer': f'I read your saved {key.replace("_", " ")}.'}
        return None
    if forget:
        key = _spoken_key(forget[1])
        try:
            if key == 'preferences' or memory.get(key) is None:
                return {'answer': 'I could not find that saved preference. Ask what preferences I have saved.'}
            memory.delete(key)
        except ValueError as error:
            return {'answer': str(error)}
        return {'answer': f'I removed the saved {key.replace("_", " ")} preference.'}

    value = save[1].strip().rstrip('.')
    assignment = _ASSIGNMENT.fullmatch(value)
    preference = _PREFERENCE.fullmatch(value)
    if assignment:
        key, value = _spoken_key(assignment[1]), assignment[2]
    elif preference:
        key, value = 'reply_style', preference[1]
    else:
        return {'answer': 'Tell me what label to remember. For example, “Remember that my project is Terra.”'}
    if _SENSITIVE.search(f'{key} {value}') or re.search(r'(?:\bnvapi-|\bsk-[a-z0-9])', value, re.I):
        return {'answer': 'Keep credentials in connector settings. I did not add them to memory.',
                'history_prompt': 'Attempted to save a sensitive preference.'}
    try:
        memory.set(key, value)
    except ValueError as error:
        return {'answer': str(error)}
    return {'answer': f'I saved your {key.replace("_", " ")} for future chats.',
            'history_prompt': f'Remember my {key.replace("_", " ")}.'}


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
