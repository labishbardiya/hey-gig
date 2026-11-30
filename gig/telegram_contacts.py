"""Private Telegram contacts and approval-gated outgoing text."""
import http.client
import re

from gig.messaging import paired_telegram_chat, telegram_configured

SCHEMA = """
CREATE TABLE IF NOT EXISTS telegram_contacts (
    chat_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    username TEXT NOT NULL,
    active INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS telegram_messages (
    id INTEGER PRIMARY KEY,
    chat_id TEXT NOT NULL,
    name TEXT NOT NULL,
    body TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    result TEXT
);
"""


class ContactOutbox:
    def __init__(self, library):
        self.library = library
        with library.connect() as db:
            db.executescript(SCHEMA)
            db.execute("""UPDATE telegram_messages SET state='unknown',
                    result='The send was interrupted. Check Telegram before drafting again.'
                    WHERE state='sending'""")

    def opt(self, chat, active):
        identifier = str(chat.get('id', ''))
        if chat.get('type') != 'private' or not re.fullmatch(r'[1-9][0-9]{0,18}', identifier):
            return
        name = ' '.join(str(chat.get(part, '')) for part in ('first_name', 'last_name'))
        name = ' '.join(name.split())[:160] or 'Telegram contact'
        username = str(chat.get('username') or '')[:32]
        if not re.fullmatch(r'[A-Za-z0-9_]{1,32}', username):
            username = ''
        with self.library.connect() as db:
            db.execute("""INSERT INTO telegram_contacts VALUES (?,?,?,?)
                       ON CONFLICT(chat_id) DO UPDATE SET name=excluded.name,
                       username=excluded.username, active=excluded.active""", (identifier, name, username, int(active)))

    def resolve(self, recipient):
        if not isinstance(recipient, str) or not 1 <= len(recipient.strip()) <= 200:
            raise ValueError('Choose a Telegram contact.')
        recipient = recipient.strip().casefold()
        owner = paired_telegram_chat()
        if owner and recipient in {'me', 'myself', 'paired', owner}:
            return owner, 'My paired Telegram chat'
        with self.library.connect() as db:
            contacts = db.execute(
                'SELECT chat_id,name,username FROM telegram_contacts WHERE active=1 LIMIT 2000'
            ).fetchall()
        if recipient.startswith('@'):
            matches = [row for row in contacts if recipient[1:] == row['username'].casefold()]
        elif recipient.isascii() and recipient.isdecimal():
            matches = [row for row in contacts if recipient == row['chat_id']]
        else:
            matches = [row for row in contacts if recipient in (row['name'].casefold(), row['username'].casefold())]
        if len(matches) != 1:
            if matches:
                raise ValueError('More than one Telegram contact matches. Choose their exact @handle.')
            raise ValueError('This contact is not paired. Ask them to open the same Hey GIG bot and tap Start.')
        match = matches[0]
        username = f" (@{match['username']})" if match['username'] else ''
        return match['chat_id'], match['name'] + username

    def draft(self, recipient, body):
        if not telegram_configured():
            raise ValueError('Configure Telegram on the backend first.')
        if not isinstance(body, str) or not 1 <= len(body.strip()) <= 4000:
            raise ValueError('Enter a message up to 4,000 characters.')
        chat_id, name = self.resolve(recipient)
        with self.library.connect() as db:
            identifier = db.execute('INSERT INTO telegram_messages (chat_id,name,body) VALUES (?,?,?)',
                                    (chat_id, name, body.strip())).lastrowid
            self.library.event(db, f'Telegram message {identifier}: awaiting approval')
        return {'telegram_message': identifier, 'view': 'approvals',
                'answer': f'I drafted a Telegram message for {name}. Review and approve it in Hey GIG.'}

    def snapshot(self):
        with self.library.connect() as db:
            contacts = [dict(row) for row in db.execute("""SELECT chat_id,name,username FROM telegram_contacts
                                                WHERE active=1 ORDER BY name LIMIT 100""")]
            messages = [dict(row) for row in db.execute("""SELECT id,name,body,state,result FROM telegram_messages
                                                 ORDER BY (state='pending') DESC,id DESC LIMIT 100""")]
        return contacts, messages

    def decide(self, data):
        identifier, decision = data.get('id'), data.get('decision')
        if type(identifier) is not int or not 1 <= identifier < 2**63 or decision not in ('approve', 'deny'):
            raise ValueError('Choose a message and a decision.')
        state = 'queued' if decision == 'approve' else 'denied'
        with self.library.connect() as db:
            if not db.execute("UPDATE telegram_messages SET state=? WHERE id=? AND state='pending'",
                              (state, identifier)).rowcount:
                raise ValueError('This message is no longer awaiting approval.')
            self.library.event(db, f'Telegram message {identifier}: {state}')

    def step(self, send):
        with self.library.connect() as db:
            message = db.execute("""UPDATE telegram_messages SET state='sending'
                                WHERE id=(SELECT id FROM telegram_messages WHERE state='queued' ORDER BY id LIMIT 1)
                                RETURNING *""").fetchone()
        if not message:
            return
        try:
            self.resolve(message['chat_id'])
            sent = send(message['chat_id'], message['body'])
            if not isinstance(sent, dict) or type(sent.get('message_id')) is not int:
                raise OSError('No Telegram receipt.')
            state, result = 'sent', str(sent['message_id'])
        except ValueError as error:
            state, result = 'failed', str(error)
        except (OSError, http.client.HTTPException) as error:
            status = getattr(error, 'status', 0)
            if 400 <= status < 500:
                state, result = 'failed', f'Telegram rejected the message (HTTP {status}). Check the contact and bot access.'
            else:
                state, result = 'unknown', 'Telegram did not confirm delivery. Check the chat before sending again.'
        with self.library.connect() as db:
            db.execute('UPDATE telegram_messages SET state=?,result=? WHERE id=?',
                       (state, result, message['id']))
            self.library.event(db, f"Telegram message {message['id']}: {state}")
