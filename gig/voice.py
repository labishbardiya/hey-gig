"""Local voice capture on the Pi and transcription and synthesis on the Mac."""
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import textwrap
import time
import wave
from datetime import datetime, timedelta
from pathlib import Path

REMOTE_AUDIO = """
import json, os, subprocess, sys, tempfile, time, urllib.request
mode, endpoint, epoch = sys.argv[1:]
token = sys.stdin.buffer.readline().decode().strip()
request = urllib.request.Request(endpoint, headers={'Authorization': 'Bearer ' + token})
def allowed():
    with urllib.request.urlopen(request, timeout=1) as response:
        state = json.load(response)
        return not state.get('microphone_paused', state['paused']) and state.get('microphone_epoch', state['epoch']) == epoch
def find_buds():
    wanted = 'Audio/Source' if mode == 'record' else 'Audio/Sink'
    nodes = json.loads(subprocess.check_output(['pw-dump'], timeout=4))
    for node in nodes:
        props = node.get('info', {}).get('props', {})
        name = props.get('node.name', '')
        if props.get('media.class') == wanted and name.startswith(('bluez_input.', 'bluez_output.')):
            if 'A8:BA:69:F4:68:21' in name or 'A8_BA_69_F4_68_21' in name:
                return str(node['id'])
    return None

target = None
for attempt in range(8):
    if not allowed():
        sys.exit('Voice is paused by privacy control.')
    target = find_buds()
    if target:
        break
    time.sleep(.25)
if target is None:
    sys.exit('Galaxy Buds audio node unavailable. Connect the Buds and enable the headset profile.')
with tempfile.TemporaryDirectory() as directory:
    path = os.path.join(directory, 'clip.wav')
    if mode == 'play':
        with open(path, 'wb') as file:
            file.write(sys.stdin.buffer.read(8_000_001))
    if not allowed():
        sys.exit('Voice is paused by privacy control.')
    command = ['pw-record', '--target', target, '--rate', '16000', '--format', 's16', '--channels', '1', path] if mode == 'record' else ['pw-play', '--target', target, path]
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL)
    deadline = time.monotonic() + (5 if mode == 'record' else 25)
    try:
        while process.poll() is None and time.monotonic() < deadline:
            if not allowed():
                sys.exit('Voice stopped by privacy control.')
            time.sleep(.15)
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    if mode == 'record':
        if not allowed() or os.stat(path).st_size < 3200:
            sys.exit('Recording did not complete.')
        with open(path, 'rb') as file:
            sys.stdout.buffer.write(file.read())
    elif process.returncode:
        sys.exit('Galaxy Buds playback did not complete.')
"""


class PiVoice:
    def __init__(self, destination, identity, port, token):
        self.command = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=4',
                        '-o', 'StrictHostKeyChecking=yes']
        if identity:
            self.command += ['-i', identity, '-o', 'IdentitiesOnly=yes']
        self.command.append(destination)
        self.endpoint = f'http://127.0.0.1:{port}/privacy'
        self.token = token
        self.model = english_model()

    def remote(self, mode, epoch, audio=b''):
        result = subprocess.run(
            self.command + [shlex.join(['/usr/bin/python3', '-c', REMOTE_AUDIO, mode, self.endpoint, epoch])],
            input=self.token.encode() + b'\n' + audio, capture_output=True, timeout=38,
        )
        if result.returncode:
            reason = result.stderr.decode(errors='replace').strip().splitlines()
            raise ValueError(reason[-1] if reason else 'Pi audio session failed.')
        return result.stdout

    def listen(self, epoch):
        if not self.model.is_file():
            raise ValueError('The local Whisper model is missing on the Mac.')
        return transcribe(self.remote('record', epoch), self.model, 'en')

    def speak(self, text, epoch):
        self.remote('play', epoch, synthesize_assistant(text))


def decode_microphone(audio):
    return subprocess.run(
        ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-i', 'pipe:0',
         '-t', '8', '-ar', '16000', '-ac', '1', '-c:a', 'pcm_s16le', '-f', 'wav', 'pipe:1'],
        input=audio, capture_output=True, check=True, timeout=12,
    ).stdout


def english_model():
    return Path(os.environ.get('GIG_WHISPER_MODEL') or
                Path.home() / '.local/share/hey-gig/models/ggml-base.en.bin').expanduser()


def transcribe_conversation(audio):
    default_model = Path.home() / '.local/share/hey-gig/models/ggml-small-q5_1.bin'
    model = Path(os.environ.get('GIG_WHISPER_CONVERSATION_MODEL') or default_model).expanduser()
    if model.is_file():
        return transcribe(audio, model, 'auto')
    return transcribe(audio, english_model(), 'en')


def transcribe(audio, model, language, *, translate=False):
    if not model.is_file():
        raise ValueError('The local Whisper model is missing on the Mac.')
    with tempfile.TemporaryDirectory() as directory:
        wav = Path(directory) / 'voice.wav'
        wav.write_bytes(audio)
        with wave.open(io.BytesIO(audio)) as clip:
            if clip.getnframes() < 1000:
                raise ValueError('The microphone returned too little audio.')
        output = wav.with_suffix('.txt')
        translation = ['--translate'] if translate else []
        subprocess.run(['whisper-cli', '-m', str(model), '-f', str(wav),
                        '-l', language, *translation, '-otxt', '-of', str(output.with_suffix(''))],
                       check=True, capture_output=True, timeout=45)
        transcript = output.read_text().strip()
        spoken = re.sub(r'\[[^\]]*\]|\([^)]*\)', '', transcript).strip()
        if not spoken:
            raise ValueError('No speech detected. Try again.')
        if re.search(r'(.{2,16})\1{5,}', spoken):
            raise ValueError('Speech was unclear. Move closer to the microphone and try again.')
        return transcript


def synthesize(text, voice=None, *, rate=None):
    with tempfile.TemporaryDirectory() as directory:
        wav = Path(directory) / 'reply.wav'
        if sys.platform != 'darwin':
            language = 'hi' if voice == 'Lekha' or re.search(r'[\u0900-\u097f]', text) else 'en'
            subprocess.run(['espeak-ng', '-v', language, '-w', str(wav), '--stdin'],
                           input=text[:450].encode('utf-8'), check=True, capture_output=True, timeout=15)
            return wav.read_bytes()
        command = ['say', '-o', str(wav), '--file-format=WAVE', '--data-format=LEI16@16000']
        if voice:
            command += ['-v', voice]
        if rate is not None:
            command += ['-r', str(rate)]
        subprocess.run([*command, '--', text[:450]], check=True, capture_output=True, timeout=15)
        return wav.read_bytes()


def synthesize_assistant(text):
    from gig.markdown_output import spoken_markdown

    return _synthesize_assistant_text(spoken_markdown(text))


def _synthesize_assistant_text(text):
    language = 'HI' if re.search(r'[\u0900-\u097f]', text) else 'EN'
    override = os.environ.get(f'GIG_ASSISTANT_VOICE_{language}')
    voice = override or ('Lekha' if language == 'HI' else 'Tara')
    if sys.platform != 'darwin':
        return synthesize(text, voice)
    try:
        return synthesize(text, voice, rate=165)
    except subprocess.CalledProcessError:
        if override or language == 'HI':
            raise
        return synthesize(text, 'Samantha', rate=165)


def synthesize_readout(text):
    """Synthesize bounded, sentence-friendly pieces without the short turn truncation."""
    from gig.markdown_output import spoken_markdown

    cleaned = spoken_markdown(text)
    cleaned = re.sub(r'https?://[^\s)]+', '', cleaned)
    cleaned = re.sub(r'(?m)^\s*\|?[ :|\-]+\|\s*$', '', cleaned)
    cleaned = re.sub(r'\s*\|\s*', '. ', cleaned)
    chunks = textwrap.wrap(cleaned, 450, break_on_hyphens=False)
    if not chunks:
        raise ValueError('No spoken text was available.')
    output = io.BytesIO()
    with wave.open(output, 'wb') as joined:
        for chunk in chunks:
            with wave.open(io.BytesIO(_synthesize_assistant_text(chunk)), 'rb') as part:
                if joined.tell() == 0:
                    joined.setnchannels(part.getnchannels())
                    joined.setsampwidth(part.getsampwidth())
                    joined.setframerate(part.getframerate())
                elif (joined.getnchannels(), joined.getsampwidth(), joined.getframerate()) != (
                        part.getnchannels(), part.getsampwidth(), part.getframerate()):
                    raise ValueError('The voice engine produced inconsistent audio.')
                joined.writeframesraw(part.readframes(part.getnframes()))
    return output.getvalue()


def answer_document(pdf, question):
    result = subprocess.run(['pdftotext', '-', '-'], input=pdf, capture_output=True, check=True, timeout=15)
    pages = result.stdout.decode(errors='replace').split('\f')
    terms = set(re.findall(r'[a-z0-9]+', question.casefold())) - {
        'what', 'does', 'the', 'say', 'about', 'is', 'in', 'my', 'scan', 'latest', 'document', 'tell', 'me',
        'did', 'i', 'just', 'a', 'of', 'on', 'it', 'how', 'do', 'you',
    }
    best = None
    for page, content in enumerate(pages, 1):
        for line in content.splitlines():
            score = len(terms.intersection(re.findall(r'[a-z0-9]+', line.casefold())))
            if line.strip() and (best is None or score > best[0]):
                best = (score, page, line.strip())
    if not best or (terms and best[0] == 0):
        return {'answer': 'I found no matching text in this scan.'}
    return {'answer': f'Page {best[1]}: {best[2]}', 'page': best[1]}


def reminder_request(command, now):
    match = re.fullmatch(r'remind me to (.+?) in (\d+) (minute|hour|day)s?', command, re.I)
    if match:
        amount = int(match[2])
        if not 1 <= amount <= 1000:
            raise ValueError('Choose a reminder interval between 1 and 1000.')
        unit = {'minute': 'minutes', 'hour': 'hours', 'day': 'days'}[match[3].lower()]
        return match[1], now + timedelta(**{unit: amount})
    return command[len('remind me to '):].strip(), None


def dispatch(library, command, *, now=None):
    command = command.strip().rstrip('.?!').strip()
    if not command:
        raise ValueError('No speech detected. Try again.')
    lower = command.casefold()
    call = re.fullmatch(r'(?:draft a call to|call) (.+?) (?:to|and) (.+)', command, re.I)
    if call:
        return {'answer': 'Review the recipient and instructions in Calls, then save the draft.',
                'call_draft': {'recipient': call[1][:200], 'task': call[2][:1500]}}
    if lower.startswith('remind me to '):
        title, due = reminder_request(command, now or datetime.now().astimezone())
        if due is None:
            return {'answer': 'When should I remind you?', 'view': 'reminders', 'reminder': title}
        library.add_reminder(title, due.isoformat())
        return {'answer': f'Reminder set for {title}.', 'view': 'reminders'}
    if lower.startswith('run '):
        name = command[4:].strip().casefold()
        matches = [row for row in library.snapshot()['routines'] if row['name'].casefold() == name]
        if len(matches) != 1:
            return {'answer': 'Say run followed by one unique saved routine name.', 'view': 'routines'}
        action = library.run_routine(matches[0]['id'])
        return {'answer': f'Ran {matches[0]["name"]}.',
                'view': 'scanner' if action == 'scan' else 'routines', 'action': action}
    document_match = re.search(r'\b(?:scan|document|pdf)\s+(\d{1,18})\b', command, re.I)
    document_id = int(document_match[1]) if document_match else None
    query = re.sub(r'\b(?:scan|document|pdf)\s+\d{1,18}\b', ' ', command, flags=re.I)
    documents = library.snapshot()['documents']
    if not documents:
        return {'answer': 'Save a searchable scan first, or say remind me to, followed by a task and time.'}
    if document_id is None and re.search(r'\b(?:latest|last|this) (?:scan|document|pdf)\b', command, re.I):
        document_id = documents[0]['id']
    hits = library.search_document_memory(query, document_id=document_id, limit=3)
    if not hits and re.fullmatch(
            r"(?:what(?: is|'s) in|summarize|read|show)(?:\s+(?:my|the))?"
            r"(?:\s+(?:(?:latest|last|this) )?(?:scan|document|pdf))?\s*", query, re.I):
        hits = library.document_preview(document_id or documents[0]['id'], limit=2)
    if not hits:
        return {'answer': 'I found no matching passage in the saved scans. Try a distinctive word or name.'}
    match = hits[0]
    text = ' '.join(match['text'].split())
    return {'answer': f'Scan {match["document"]}, page {match["page"]}: {text}',
            'document': match['document'], 'page': match['page'], 'document_sources': hits}
