"""Checkpointed, connector-aware routines for the shared assistant."""
from contextlib import closing
import http.client
import json
import os
import re
import sqlite3
import threading
from typing import TypedDict
from urllib.parse import urlsplit
from uuid import uuid4

MUSIC_SETUP = 'https://www.home-assistant.io/integrations/music_assistant/'
SCREENS = {'library', 'reminders', 'maps', 'scanner', 'translation', 'activity'}
SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_routines (
    id TEXT PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE, steps TEXT NOT NULL,
    state TEXT NOT NULL
);
"""


class RoutineState(TypedDict):
    waiting: bool


def music_config():
    try:
        target = urlsplit(os.environ.get('GIG_MUSIC_URL', ''))
        port = target.port
    except ValueError:
        return None
    token = os.environ.get('GIG_MUSIC_TOKEN')
    player = os.environ.get('GIG_MUSIC_PLAYER')
    if (target.scheme in ('http', 'https') and target.hostname and not target.username
            and not target.password and not target.path.strip('/') and not target.query and not target.fragment
            and (port is None or port > 0) and token and player and re.fullmatch(r'media_player\.[a-z0-9_]+', player)):
        return target, token, player
    return None


def music_connector_status():
    config = music_config()
    if not config:
        return 'needs_setup', 'Set a Home Assistant address, token, and player on the backend.'
    target, token, player = config
    client_type = http.client.HTTPSConnection if target.scheme == 'https' else http.client.HTTPConnection
    connection = client_type(target.hostname, target.port, timeout=3)
    try:
        connection.request('GET', '/api/states/' + player, headers={'Authorization': 'Bearer ' + token})
        with connection.getresponse() as response:
            if response.status == 200:
                detail = json.loads(response.read(64_000))
                if isinstance(detail, dict) and detail.get('state') not in {'unknown', 'unavailable', None}:
                    return 'ready', ''
    except (OSError, ValueError, http.client.HTTPException):
        pass
    finally:
        connection.close()
    return 'unavailable', 'Home Assistant did not confirm access to the configured player.'


def play_music(media):
    config = music_config()
    if not config:
        raise ValueError('Connect Music Assistant before running this routine.')
    target, token, player = config
    client_type = http.client.HTTPSConnection if target.scheme == 'https' else http.client.HTTPConnection
    connection = client_type(target.hostname, target.port, timeout=8)
    try:
        connection.request('POST', '/api/services/music_assistant/play_media',
                           json.dumps({'entity_id': player, 'media_id': media, 'media_type': 'playlist'}),
                           {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
        with connection.getresponse() as response:
            if not 200 <= response.status < 300:
                raise ValueError(f'Music Assistant rejected the playback request (HTTP {response.status}).')
    finally:
        connection.close()


class RoutineFlows:
    def __init__(self, library, pause, connector_gateway=None):
        self.library = library
        self.pause = pause
        self.connector_gateway = connector_gateway
        self.lock = threading.Lock()
        with library.connect() as db:
            db.executescript(SCHEMA)

    @staticmethod
    def validate(steps):
        if not isinstance(steps, list) or not 1 <= len(steps) <= 6:
            raise ValueError('Choose one to six routine steps.')
        for step in steps:
            if not isinstance(step, dict):
                raise ValueError('Each routine action must be described separately.')
            kind = step.get('kind')
            if kind == 'privacy' and set(step) == {'kind'}:
                continue
            if kind == 'open' and step.get('screen') in SCREENS and set(step) == {'kind', 'screen'}:
                continue
            media = step.get('media', '')
            if kind == 'music' and isinstance(media, str) and 0 < len(media.strip()) <= 200 and set(step) == {'kind', 'media'}:
                continue
            if (kind == 'anythingmcp' and set(step) == {'kind', 'tool', 'arguments'}
                    and isinstance(step['tool'], str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,120}', step['tool'])
                    and isinstance(step['arguments'], dict)
                    and len(json.dumps(step['arguments'], ensure_ascii=False)) <= 3500):
                continue
            raise ValueError('Use pause privacy, open a screen, play a playlist, or read from an approved connector.')
        if sum(step['kind'] == 'open' for step in steps) > 1:
            raise ValueError('Choose one tablet screen per routine.')

    def missing(self, steps, *, refresh=False):
        if any(step['kind'] == 'music' for step in steps) and not music_config():
            return True
        if any(step['kind'] == 'anythingmcp' for step in steps):
            if not self.connector_gateway or not self.connector_gateway.status(refresh=refresh)['ready']:
                return True
            return any(not self.connector_gateway.accepts(step['tool'], step['arguments'])
                       for step in steps if step['kind'] == 'anythingmcp')
        return False

    def checkpoint(self, identifier, waiting, *, resume=False):
        from langgraph.checkpoint.sqlite import SqliteSaver
        from langgraph.graph import END, START, StateGraph
        from langgraph.types import Command, interrupt

        def connector_gate(state):
            if state['waiting']:
                interrupt({'connector': 'music_assistant', 'setup_url': MUSIC_SETUP})
            return {'waiting': False}

        with closing(sqlite3.connect(self.library.path, check_same_thread=False)) as conn:
            graph = StateGraph(RoutineState)
            graph.add_node('connector_gate', connector_gate)
            graph.add_edge(START, 'connector_gate')
            graph.add_edge('connector_gate', END)
            compiled = graph.compile(checkpointer=SqliteSaver(conn))
            config = {'configurable': {'thread_id': f'gig-routine:{identifier}'}}
            if resume and not compiled.get_state(config).interrupts:
                return False
            result = compiled.invoke(Command(resume=True) if resume else {'waiting': waiting}, config)
            return bool(result.get('__interrupt__'))

    def command(self, operation, name, steps, *, tablet=True, require_ready=False):
        with self.lock:
            return self._command(operation, name, steps, tablet, require_ready)

    def _command(self, operation, name, steps, tablet, require_ready):
        if operation == 'prepare':
            name = self.library.label(name)
            self.validate(steps)
            identifier = uuid4().hex
            waiting = self.missing(steps)
            if waiting and require_ready:
                raise ValueError('Set up the required connectors before saving this routine.')
            with self.library.connect() as db:
                if db.execute('SELECT 1 FROM agent_routines WHERE name=?', (name,)).fetchone():
                    raise ValueError('A routine already uses that name. Choose another name or resume the existing draft.')
                self.checkpoint(identifier, waiting)
                db.execute('INSERT INTO agent_routines VALUES (?, ?, ?, ?)',
                           (identifier, name, json.dumps(steps), 'waiting' if waiting else 'ready'))
                self.library.event(db, f'Routine {"waiting for Music Assistant" if waiting else "saved"}: {name}')
            return self.describe(name, waiting)

        with self.library.connect() as db:
            if name:
                row = db.execute('SELECT * FROM agent_routines WHERE name=?', (name.strip(),)).fetchone()
            else:
                matches = db.execute("SELECT * FROM agent_routines WHERE state='waiting' LIMIT 2").fetchall()
                row = matches[0] if len(matches) == 1 else None
            if row is None:
                raise ValueError('Which routine? Give its exact name.')
            name = row['name']
            steps = json.loads(row['steps'])
        if operation == 'cancel':
            if row['state'] != 'waiting':
                raise ValueError('Only a setup draft can be cancelled here.')
            with self.library.connect() as db:
                db.execute('DELETE FROM agent_routines WHERE id=?', (row['id'],))
            return {'answer': f'Cancelled setup for {name}.'}
        if operation == 'resume':
            if self.missing(steps):
                return self.describe(name, True)
            if row['state'] == 'waiting':
                self.checkpoint(row['id'], False, resume=True)
                with self.library.connect() as db:
                    db.execute("UPDATE agent_routines SET state='ready' WHERE id=?", (row['id'],))
                    self.library.event(db, f'Routine saved: {name}')
            return self.describe(name, False)
        if operation != 'run':
            raise ValueError('Choose prepare, resume, run, or cancel.')
        missing = self.missing(steps)
        if missing and any(step['kind'] == 'anythingmcp' for step in steps):
            return {'answer': 'A required connector is unavailable. Check AnythingMCP in Connectors.'}
        if row['state'] != 'ready' or missing:
            return self.describe(name, True)
        if not tablet and any(step['kind'] == 'open' for step in steps):
            return {'answer': 'Run that routine from the tablet because it opens a screen.'}
        result = {}
        done = []
        for step in steps:
            try:
                if step['kind'] == 'music':
                    play_music(step['media'])
                    done.append('sent playback request to Music Assistant')
                elif step['kind'] == 'anythingmcp':
                    data = self.connector_gateway.run(step['tool'], step['arguments'])
                    rendered = json.dumps(data, ensure_ascii=False)
                    done.append(f'Read with {step["tool"]}: {rendered[:400]}{"…" if len(rendered) > 400 else ""}')
                elif step['kind'] == 'privacy':
                    self.pause()
                    done.append('paused camera and microphone')
                else:
                    result['action'] = step['screen']
                    done.append(f'open {step["screen"]} on the tablet')
            except (OSError, ValueError, http.client.HTTPException) as error:
                prior = ('Completed steps: ' + ', '.join(done) + '. ') if done else ''
                return {**result, 'answer': prior + (str(error) if isinstance(error, ValueError)
                        else 'Music Assistant did not confirm the request. Check the player before retrying.')}
        with self.library.connect() as db:
            self.library.event(db, f'Ran routine: {name}')
        return {**result, 'answer': f'{name}: ' + ', '.join(done) + '.'}

    @staticmethod
    def describe(name, waiting):
        if waiting:
            return {'answer': f'I saved {name} as a draft. Connect Music Assistant, then say “Resume the {name} routine.”',
                    'routine_draft': {'name': name, 'state': 'waiting', 'setup_url': MUSIC_SETUP}}
        return {'answer': f'{name} is ready. Ask me to run it by name.',
                'routine_draft': {'name': name, 'state': 'ready'}}

    def snapshot(self):
        with self.library.connect() as db:
            return [dict(row) for row in db.execute(
                'SELECT id, name, state FROM agent_routines ORDER BY name LIMIT 100')]
