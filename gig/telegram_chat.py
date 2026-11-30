"""An opt-in Telegram adapter for the single-user Hey GIG workspace."""
import http.client
import json
import logging
import os
import sqlite3

from gig.markdown_output import is_markdown, telegram_rich_html
from gig.messaging import MessagingError, _telegram_token, paired_telegram_chat, send_telegram
from gig.video_links import is_video_transcript


class TelegramRequestError(OSError):
    def __init__(self, method, status):
        super().__init__(f'Telegram {method} returned HTTP {status}')
        self.status = status


def telegram_request(token, method, payload):
    connection = http.client.HTTPSConnection('api.telegram.org', timeout=18)
    try:
        connection.request('POST', f'/bot{token}/{method}', json.dumps(payload),
                           {'Content-Type': 'application/json'})
        with connection.getresponse() as response:
            body = response.read(1_000_000)
            if response.status != 200:
                raise TelegramRequestError(method, response.status)
        result = json.loads(body)
        if not result.get('ok'):
            raise OSError(f'Telegram {method} failed')
        return result.get('result')
    finally:
        connection.close()


def _message_parts(text, limit):
    # Split before Telegram's limit and leave the paragraph/newline at the end
    # of the preceding segment. Count astral characters as two UTF-16 units.
    while text:
        size = 0
        for end, character in enumerate(text):
            size += 1 if ord(character) <= 0xffff else 2
            if size > limit:
                break
        else:
            yield text
            return
        for separator in ('\n\n', '\n', ' '):
            split = text.rfind(separator, end // 2, end)
            if split >= 0:
                end = split + len(separator)
                break
        yield text[:end]
        text = text[end:]


def send_assistant_reply(token, chat_id, text):
    result = None
    for section in _message_parts(text, 24000):
        if is_markdown(section):
            try:
                content = telegram_rich_html(section)
            except ImportError:
                content = ''
            if content:
                try:
                    result = telegram_request(token, 'sendRichMessage', {
                        'chat_id': chat_id, 'rich_message': {'html': content},
                    })
                    continue
                except TelegramRequestError as error:
                    if error.status not in (400, 404):
                        raise
        for part in _message_parts(section, 4000):
            if part.strip():
                result = telegram_request(token, 'sendMessage', {'chat_id': chat_id, 'text': part})
    return result


class TelegramChat:
    def __init__(self, library, reply):
        self.library = library
        self.reply = reply
        self.deliveries = None
        self.contacts = None
        self.owner = paired_telegram_chat()
        self.enabled = bool(self.owner)

    def mirror_tablet_turn(self, token):
        if os.environ.get('GIG_TELEGRAM_MIRROR_APP') == '0':
            return
        setting = 'telegram-tablet-cursor:' + self.owner
        with self.library.connect() as db:
            cursor = db.execute('SELECT value FROM settings WHERE name=?', (setting,)).fetchone()
            if cursor is None:
                latest = db.execute("SELECT COALESCE(MAX(id),0) FROM conversation WHERE source='app'").fetchone()[0]
                db.execute('INSERT INTO settings VALUES (?,?) ON CONFLICT(name) DO NOTHING', (setting, str(latest)))
                return
            turn = db.execute(
                "SELECT id,prompt,answer FROM conversation WHERE source='app' AND id>? ORDER BY id LIMIT 1",
                (int(cursor['value']),)).fetchone()
        if not turn:
            return
        if is_markdown(turn['answer']):
            from gig.research import markdown_literal
            message = f"**Hey GIG app**\n\nYou: {markdown_literal(turn['prompt'])}\n\n{turn['answer']}"
            send_assistant_reply(token, self.owner, message)
        else:
            message = f"Hey GIG app\nYou: {turn['prompt']}\nGIG: {turn['answer']}"
            for part in _message_parts(message, 4000):
                telegram_request(token, 'sendMessage', {'chat_id': self.owner, 'text': part})
        with self.library.connect() as db:
            db.execute('UPDATE settings SET value=? WHERE name=? AND CAST(value AS INTEGER) < ?',
                       (str(turn['id']), setting, turn['id']))

    def step(self):
        token = _telegram_token()
        if not (self.enabled and token):
            return
        try:
            if self.deliveries:
                self.deliveries.send_next_drive_notice(
                    self.owner, lambda text: telegram_request(token, 'sendMessage', {'chat_id': self.owner, 'text': text}))
            self.mirror_tablet_turn(token)
            offset = self.library.telegram_offset()
            updates = telegram_request(token, 'getUpdates', {
                'offset': offset if offset is not None else -1, 'timeout': 10 if offset is not None else 0,
                'allowed_updates': ['message'],
            })
            if offset is None:
                # Start fresh so enabling chat cannot execute messages sent before opt-in.
                latest = max((update['update_id'] for update in updates or ()), default=-1)
                self.library.claim_telegram_update(latest)
                return
            for update in updates or ():
                self.process(token, update)
        except (OSError, ValueError, sqlite3.Error, http.client.HTTPException):
            # Keep credentials and message content out of service logs.
            logging.getLogger(__name__).warning('Telegram conversation poll or reply failed.')

    def process(self, token, update):
        update_id = update.get('update_id')
        if type(update_id) is not int or update_id < 0 or not self.library.claim_telegram_update(update_id):
            return
        message = update.get('message') or {}
        chat = message.get('chat') or {}
        if chat.get('type') != 'private':
            return
        text = message.get('text')
        if not isinstance(text, str) or not text.strip():
            return
        text = text.strip()
        if str(chat.get('id')) != self.owner:
            command = text.split(maxsplit=1)[0]
            if self.contacts and command in ('/start', '/stop'):
                active = command == '/start'
                self.contacts.opt(chat, active)
                reply = ('You can now receive messages approved by the owner of this Hey GIG bot. '
                         'Send /stop to opt out.' if active else 'You opted out of Hey GIG messages.')
                telegram_request(token, 'sendMessage', {'chat_id': chat['id'], 'text': reply})
            return
        if text in ('/start', '/help'):
            answer = 'Send a question or command. This chat shares its conversation with Ask GIG.'
        elif len(text) > 4000 or (len(text) > 400 and not is_video_transcript(text)):
            answer = 'Use at most 400 characters, or include a YouTube link and Transcript: for longer caption text.'
        else:
            try:
                result = self.reply(text, 'telegram')
                answer = result['answer']
                if result.get('routine_draft', {}).get('setup_url'):
                    answer += '\n' + result['routine_draft']['setup_url']
                if result.get('route'):
                    answer += '\n' + result['route']['url']
                if result.get('drive_link'):
                    answer += '\n' + result['drive_link']
                if result.get('pdf'):
                    document = result['pdf']
                    pdf = self.library.document(document)
                    try:
                        send_telegram(pdf, f'hey-gig-{document}.pdf', self.owner)
                        return
                    except MessagingError as error:
                        answer = f'PDF {document} is saved in Library. {error}'
                if result.get('call_draft'):
                    draft = result['call_draft']
                    answer += f"\nRecipient: {draft['recipient']}\nInstructions: {draft['task']}"
            except ValueError as error:
                answer = str(error)
        send_assistant_reply(token, self.owner, answer)
