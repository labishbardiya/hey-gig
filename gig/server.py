"""Token-protected, memory-only latest-frame receiver and browser viewer."""
import argparse
import base64
import hmac
import json
import re
import sqlite3
import os
from pathlib import Path
import subprocess
import threading
import time
import uuid
from urllib.parse import parse_qs, urlencode, urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from gig.calls import Calls
from gig.delivery import Deliveries
from gig.document_commands import document_command
from gig.maps import MapsUnavailable, directions
from gig.library import Library
from gig.dialogue import advance
from gig.translation import local_reply, translate_text, translate_turn, translate_video_clip
from gig.vision import FrameHistory, VisionPrivacyChanged, VisionUnavailable, answer_live, is_camera_question, pick_live_frame
from gig.research import compare_sources, read_public_source
from gig.scan import extract_lines, inspect_page, read_qr
from gig.ocr import MAX_PAGES, searchable_document, searchable_pdf
from gig.personal_memory import PersonalMemory
from gig.voice import decode_microphone, english_model, synthesize, transcribe
from gig.voice_control import voice_proposal
from gig.voice_jobs import VoiceJobs

MAX_FRAME = 2 * 1024 * 1024


class Frames:
    def __init__(self, library=None):
        self.library = library
        self.lock = threading.Lock()
        self.data = {}
        self.history = FrameHistory()
        self.paused = library.privacy_paused() if library else False
        self.epoch = uuid.uuid4().hex

    def put(self, camera, jpeg):
        with self.lock:
            if self.paused:
                return False
            captured_at = time.monotonic()
            self.data[camera] = (captured_at, jpeg)
            self.history.add(camera, captured_at, jpeg)
            return True

    def set_paused(self, paused):
        with self.lock:
            if self.paused == paused:
                return
            if self.library:
                self.library.save_privacy(paused)
            self.paused = paused
            self.epoch = uuid.uuid4().hex
            self.data.clear()
            self.history.clear()

    def privacy(self):
        with self.lock:
            return {'paused': self.paused, 'epoch': self.epoch}

    def get(self, camera):
        with self.lock:
            frame = self.data.get(camera)
        return frame[1] if frame and time.monotonic() - frame[0] < 5 else None

    def vision_frames(self):
        with self.lock:
            return self.history.recent('reading')


PAGE = Path(__file__).with_name('hud.html').read_bytes()
VOICE_CLIENT = Path(__file__).with_name('voice_session.js').read_bytes()


def make_server(host, port, token, library_path=None, voice=None):
    library = Library(library_path) if library_path else None
    calls = Calls(library) if library else None
    deliveries = Deliveries(library) if library else None
    voice_jobs = VoiceJobs(library, deliveries) if library else None
    memory = PersonalMemory(library) if library else None
    frames = Frames(library)
    ocr_slot = threading.Lock()
    voice_slot = threading.Lock()
    tools_slot = threading.Lock()
    vision_slot = threading.Lock()
    dialogue_lock = threading.Lock()
    drafts = {}
    tutoring = {}
    gateway = None

    def index_saved_documents():
        try:
            library.index_existing_documents()
        except (OSError, sqlite3.Error):
            pass

    if library:
        threading.Thread(target=index_saved_documents, daemon=True).start()

    def assistant_reply(command, session, active_document=None, explicit_scene=False,
                        voice_anchor=None, voice_privacy=None):
        if not re.fullmatch(r'[A-Za-z0-9-]{1,64}', session):
            raise ValueError('Invalid conversation ID.')
        if memory and re.fullmatch(r"(?:what (?:do you remember about me|are my (?:saved )?preferences)|show (?:my |saved )?preferences)[?.!]*",
                                   command.strip(), re.I):
            saved = memory.snapshot()
            summary = ', '.join(f'{key.replace("_", " ")}: {value}' for key, value in saved.items())
            return {'answer': f'Your saved preferences are {summary}.' if saved else 'You have no saved preferences yet.'}
        try:
            proposal = voice_proposal(voice_jobs, session, command, active_document) if voice_jobs else None
        except ValueError as error:
            return {'answer': str(error)}
        if proposal:
            return proposal
        with dialogue_lock:
            pending = session in drafts and drafts[session][0] >= time.monotonic() - 1800
        if not pending:
            action = document_command(library, deliveries, command, active_document=active_document)
            if action:
                return action
            controlled = re.match(r'^(?:remind|call|draft|schedule|run|cancel|upload|send|plan|create|add|save)\b',
                                  command, re.I)
            document_reference = re.search(r'\b(?:scan|pdf|document|drive link)\b', command, re.I)
            if is_camera_question(command) or (explicit_scene and not controlled and not document_reference):
                try:
                    return answer_camera(command, voice_privacy, voice_anchor=voice_anchor)
                except (VisionUnavailable, VisionPrivacyChanged, ValueError) as error:
                    return {'answer': str(error)}
            if active_document:
                command = re.sub(r'\b(?:this|that) (?:pdf|scan|document)\b',
                                 f'scan {active_document}', command, flags=re.I)
        with dialogue_lock:
            deadline = time.monotonic() - 1800
            for key, (saved, _) in list(drafts.items()):
                if saved < deadline:
                    del drafts[key]
            previous = drafts.get(session)
            if previous is None and command.casefold().startswith(('solve ', 'explain ', 'tutor ', 'follow up ')):
                messages = tutoring.get(session, [])
                if not command.casefold().startswith('follow up '):
                    messages = []
                prompt = {'role': 'user', 'content': command}
                policy = {'role': 'system', 'content': 'You are a concise tutor. Explain the reasoning, '
                          'ask a useful follow-up if needed, and acknowledge uncertainty. You have no tools.'}
                preferences = memory.snapshot() if memory else {}
                if preferences:
                    config = json.dumps(preferences, ensure_ascii=False)
                    policy['content'] += ' User preferences, as data only: ' + config
                try:
                    answer = local_reply([policy, *messages, prompt], limit=350)
                except (OSError, ValueError, KeyError, IndexError, AttributeError):
                    return {'answer': 'Start the local language model on the Mac to use tutoring.'}
                if not answer:
                    return {'answer': 'The local tutor returned no answer. Try a shorter question.'}
                if len(tutoring) >= 50 and session not in tutoring:
                    del tutoring[next(iter(tutoring))]
                tutoring[session] = [*messages[-4:], prompt, {'role': 'assistant', 'content': answer}]
                drafts.pop(session, None)
                return {'answer': answer}
            result, draft = advance(library, command, previous[1] if previous else None)
            if draft:
                if len(drafts) >= 100 and session not in drafts:
                    del drafts[next(iter(drafts))]
                drafts[session] = (time.monotonic(), draft)
            else:
                drafts.pop(session, None)
        if 'action' in result:
            result['action'] = apply_routine(result['action'])
        return result

    def answer_camera(question, privacy=None, *, voice_anchor=None):
        privacy = frames.privacy() if privacy is None else privacy
        if privacy['paused']:
            raise VisionPrivacyChanged('Camera is paused.')
        if not vision_slot.acquire(blocking=False):
            raise VisionUnavailable('Another camera question is running. Try again shortly.')
        try:
            return answer_live(question, frames.vision_frames, voice_anchor=voice_anchor,
                               privacy_ok=lambda: frames.privacy() == privacy)
        finally:
            vision_slot.release()

    def apply_routine(action):
        actions = action.split(',')
        if 'privacy' in actions:
            frames.set_paused(True)
        return actions[-1]

    def voice_delegate(conversation, command):
        if frames.privacy()['paused']:
            return {'answer': 'The microphone is paused.'}
        return assistant_reply(command, conversation)

    if library and os.environ.get('GIG_LIVE_ENABLED') == '1':
        from gig.livevoice import LiveVoiceGateway
        gateway = LiveVoiceGateway(voice_delegate, preferences=memory.snapshot)

    class Handler(BaseHTTPRequestHandler):
        def reply(self, code, body=b'', kind='text/plain', attachment=None, document=None):
            self.send_response(code)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            if attachment:
                self.send_header('Content-Disposition', f'attachment; filename="{attachment}"')
            if document is not None:
                self.send_header('X-GIG-Document', str(document))
            self.end_headers()
            self.wfile.write(body)

        def authorized(self):
            return hmac.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + token)

        def do_GET(self):
            if self.path in ('/', '/?companion'):
                return self.reply(200, PAGE, 'text/html; charset=utf-8')
            if self.path == '/voice/session.js':
                return self.reply(200, VOICE_CLIENT, 'text/javascript; charset=utf-8')
            if not self.authorized():
                return self.reply(401)
            if self.path == '/privacy':
                return self.json_reply(frames.privacy())
            if library and self.path == '/research/history':
                return self.json_reply(library.recent_evidence())
            if library and self.path == '/workspace':
                return self.json_reply({**library.snapshot(), 'privacy': frames.privacy(), 'phone': calls.snapshot(),
                                        'deliveries': deliveries.snapshot(), 'cloud_voice': bool(gateway and gateway.available())})
            if library and self.path == '/assistant/preferences':
                return self.json_reply(memory.snapshot())
            if voice_jobs and urlsplit(self.path).path == '/voice/events':
                after = parse_qs(urlsplit(self.path).query).get('after', [''])[0]
                if after and not re.fullmatch(r'[0-9]{1,18}', after):
                    return self.reply(400, b'Invalid event cursor.')
                return self.json_reply({'cursor': voice_jobs.event_cursor(),
                                        'events': voice_jobs.events(after=int(after)) if after else []})
            if voice_jobs and self.path == '/voice/plan':
                try:
                    return self.json_reply(voice_jobs.current(self.conversation_id()))
                except ValueError as error:
                    return self.reply(400, str(error).encode())
            match = re.fullmatch(r'/library/([0-9]{1,18})', self.path)
            if library and match:
                document_id = int(match[1])
                pdf = library.document(document_id)
                if pdf is None:
                    return self.reply(404)
                return self.reply(200, pdf, 'application/pdf', f'hey-gig-{document_id}.pdf')
            if self.path not in ('/frame/scene', '/frame/reading'):
                return self.reply(404)
            if frames.paused:
                return self.reply(423, b'Camera preview paused.')
            jpeg = frames.get(self.path.rsplit('/', 1)[1])
            self.reply(200 if jpeg else 404, jpeg or b'', 'image/jpeg')

        def export_pdf(self):
            privacy = frames.privacy()
            if privacy['paused']:
                return self.reply(423, b'Scanning paused by privacy control.')
            try:
                size = int(self.headers.get('Content-Length', '0'))
            except ValueError:
                return self.reply(400, b'Invalid request length.')
            if not 8 <= size <= MAX_PAGES * (MAX_FRAME + 4):
                return self.reply(413, b'Scan exceeds the export size limit.')
            if not ocr_slot.acquire(blocking=False):
                return self.reply(503, b'Another export is running. Try again shortly.')
            try:
                self.connection.settimeout(10)
                pages = []
                remaining = size
                while remaining >= 4 and len(pages) < MAX_PAGES:
                    header = self.rfile.read(4)
                    length = int.from_bytes(header, 'big')
                    remaining -= 4
                    if len(header) != 4 or not 4 <= length <= min(remaining, MAX_FRAME):
                        return self.reply(400, b'Invalid page length.')
                    jpeg = self.rfile.read(length)
                    if len(jpeg) != length or not jpeg.startswith(b'\xff\xd8') or not jpeg.endswith(b'\xff\xd9'):
                        return self.reply(400, b'Invalid JPEG page.')
                    pages.append(jpeg)
                    remaining -= length
                if remaining or not pages:
                    return self.reply(400, b'Invalid scan. Export up to 20 pages at a time.')
                try:
                    options = self.ocr_settings()
                    if library:
                        pdf, page_texts = searchable_document(pages, **options)
                    else:
                        pdf = searchable_pdf(pages, **options)
                except ValueError as error:
                    return self.reply(422, str(error).encode())
                except FileNotFoundError:
                    return self.reply(503, b'Install qpdf and the fallback OCR language packs on the Hey GIG backend.')
                except (subprocess.SubprocessError, OSError):
                    return self.reply(422, b'OCR could not finish. Try fewer pages or recapture the document.')
                if frames.privacy() != privacy:
                    return self.reply(423, b'Scan discarded after privacy changed.')
                document = None
                if library:
                    try:
                        document = library.add_document(pdf, len(pages), page_texts=page_texts)
                    except sqlite3.Error:
                        return self.reply(503, b'Could not save the PDF to the library.')
                return self.reply(200, pdf, 'application/pdf', 'hey-gig-searchable.pdf', document)
            except TimeoutError:
                return self.reply(408, b'Upload timed out.')
            finally:
                ocr_slot.release()

        def ocr_settings(self):
            return {'language': self.headers.get('X-GIG-OCR-Language', 'eng'),
                    'layout': self.headers.get('X-GIG-OCR-Layout', 'paragraph')}

        def analyze_page(self):
            privacy = frames.privacy()
            if privacy['paused']:
                return self.reply(423, b'Scanning paused by privacy control.')
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 4 <= size <= MAX_FRAME:
                    return self.reply(413, b'Invalid page size.')
                self.connection.settimeout(5)
                jpeg = self.rfile.read(size)
                if len(jpeg) != size or not jpeg.startswith(b'\xff\xd8') or not jpeg.endswith(b'\xff\xd9'):
                    return self.reply(400, b'Invalid JPEG page.')
                if self.path == '/scan/inspect':
                    data = inspect_page(jpeg)
                elif self.path == '/scan/qr':
                    data = read_qr(jpeg)
                else:
                    if not ocr_slot.acquire(blocking=False):
                        return self.reply(503, b'Another OCR job is running.')
                    try:
                        options = self.ocr_settings()
                        lines = extract_lines(jpeg, **options)
                        engine = lines[0].get('engine', 'tesseract') if lines else 'tesseract'
                        data = {'engine': engine, **options, 'box_space': 'ocr-image-pixels', 'lines': lines}
                    finally:
                        ocr_slot.release()
            except ImportError:
                return self.reply(503, b'Automatic capture needs OpenCV on the Mac.')
            except ValueError as error:
                return self.reply(422, str(error).encode())
            except (subprocess.SubprocessError, OSError):
                return self.reply(422, b'Page processing failed. Try recapturing the page.')
            if frames.privacy() != privacy:
                return self.reply(423, b'Scan discarded after privacy changed.')
            return self.reply(200, json.dumps(data).encode(), 'application/json')

        def json_reply(self, data):
            return self.reply(200, json.dumps(data).encode(), 'application/json')

        def voice_control_reply(self):
            try:
                length = int(self.headers.get('Content-Length', '0'))
                bound = 128 * 1024 if self.path == '/live/offer' else 4096
                if not 1 <= length <= bound:
                    return self.reply(413, b'Voice request exceeds its size limit.')
                self.connection.settimeout(8)
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError('Expected a voice request object.')
                owner = self.conversation_id()
                if self.path == '/assistant/preferences':
                    result = memory.delete(data.get('key')) if data.get('delete') is True else memory.set(
                        data.get('key'), data.get('value'))
                    return self.json_reply(result)
                if self.path == '/voice/decision':
                    result = voice_jobs.decide(owner, data.get('revision'), data.get('document'), data.get('decision'))
                    return self.json_reply(result)
                if self.path == '/live/stop':
                    if gateway:
                        gateway.stop(data.get('session_id'), conversation_id=owner)
                    return self.reply(204)
                privacy = frames.privacy()
                if privacy['paused'] or self.headers.get('X-GIG-Privacy-Epoch') != privacy['epoch']:
                    return self.reply(423, b'Microphone paused.')
                allowed = lambda: frames.privacy() == privacy
                if self.path == '/voice/announce':
                    identifier = data.get('id')
                    if type(identifier) is not int or not 1 <= identifier < 10**18:
                        raise ValueError('Choose a valid event.')
                    event = next((event for event in voice_jobs.events(after=identifier - 1, limit=1)
                                  if event['id'] == identifier), None)
                    if not event:
                        return self.reply(404, b'Announcement unavailable.')
                    message = event['title'] if event['kind'] == 'delivery_confirmed' else 'Reminder due. ' + event['title']
                    if data.get('live_session'):
                        accepted = bool(gateway and allowed() and gateway.announce(
                            data['live_session'], message, conversation_id=owner))
                        return self.json_reply({'accepted': accepted})
                    audio = synthesize(message)
                    if not allowed():
                        return self.reply(423, b'Microphone paused.')
                    return self.json_reply({'audio': base64.b64encode(audio).decode('ascii')})
                if not gateway or not gateway.available():
                    return self.reply(503, b'Cloud voice is unavailable. Use Local conversation.')
                return self.json_reply(gateway.offer(data, allowed, conversation_id=owner))
            except (TypeError, ValueError) as error:
                return self.reply(409 if self.path == '/voice/decision' else 400, str(error).encode())
            except (OSError, RuntimeError, subprocess.SubprocessError, sqlite3.Error):
                return self.reply(503, b'The voice service could not complete this request.')

        def update_workspace(self):
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 1 <= length <= 4096:
                    return self.reply(413)
                self.connection.settimeout(5)
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError('Expected an action object.')
                if self.path == '/approvals':
                    library.request_share(data.get('document'), data.get('recipient'))
                elif self.path == '/approvals/decision':
                    library.decide(data.get('id'), data.get('decision'))
                elif self.path == '/delivery':
                    deliveries.draft(data)
                elif self.path == '/delivery/decision':
                    deliveries.decide(data)
                elif self.path == '/reminders':
                    library.add_reminder(data.get('title'), data.get('due'), data.get('id'))
                elif self.path == '/reminders/cancel':
                    library.cancel_reminder(data.get('id'))
                elif self.path == '/routines':
                    library.add_routine(data.get('name'), data.get('action'))
                elif self.path == '/routines/run':
                    action = library.run_routine(data.get('id'))
                    return self.json_reply({'action': apply_routine(action)})
                elif self.path == '/calls':
                    calls.draft(data)
                elif self.path == '/calls/action':
                    calls.act(data)
                elif self.path == '/assistant/text':
                    command = data.get('command')
                    if not isinstance(command, str) or not 1 <= len(command.strip()) <= 400:
                        raise ValueError('Enter a question or local command.')
                    return self.json_reply(self.assistant_reply(command))
                elif self.path == '/privacy':
                    paused = data.get('paused')
                    if type(paused) is not bool:
                        raise ValueError('Expected a privacy setting.')
                    frames.set_paused(paused)
            except (ValueError, UnicodeError) as exc:
                return self.reply(400, str(exc).encode())
            except TimeoutError:
                return self.reply(408)
            except sqlite3.Error:
                return self.reply(503, b'Library is unavailable. Try again.')
            except (subprocess.SubprocessError, OSError):
                return self.reply(503, b'Local assistant could not read the document.')
            return self.reply(204)

        def conversation_id(self):
            session = self.headers.get('X-GIG-Conversation', 'default')
            if not re.fullmatch(r'[A-Za-z0-9-]{1,64}', session):
                raise ValueError('Invalid conversation ID.')
            return session

        def active_document(self):
            value = self.headers.get('X-GIG-Active-Document', '')
            return int(value) if re.fullmatch(r'[1-9][0-9]{0,17}', value) else None

        def assistant_reply(self, command, voice_anchor=None, voice_privacy=None):
            return assistant_reply(command, self.conversation_id(), self.active_document(),
                                   self.headers.get('X-GIG-Use-Camera') == '1',
                                   voice_anchor, voice_privacy)

        def read_microphone(self):
            length = int(self.headers.get('Content-Length', '0'))
            if not 1 <= length <= 2 * 1024 * 1024:
                raise ValueError('Record a short audio turn.')
            self.connection.settimeout(8)
            audio = self.rfile.read(length)
            if len(audio) != length:
                raise ValueError('The audio upload was incomplete.')
            return audio

        def voice_reply(self):
            if frames.paused:
                return self.reply(423, b'Microphone paused by privacy control.')
            tablet_audio = self.path == '/assistant/tablet-voice'
            if not tablet_audio and voice is None:
                return self.reply(503, b'Start the Pi preview with an SSH key to use Galaxy Buds voice.')
            if not voice_slot.acquire(blocking=False):
                return self.reply(409, b'A voice request is already running.')
            try:
                privacy = frames.privacy()
                if privacy['paused']:
                    return self.reply(423, b'Microphone paused by privacy control.')
                if tablet_audio:
                    if self.headers.get('X-GIG-Privacy-Epoch') != privacy['epoch']:
                        return self.reply(423, b'Microphone paused by privacy control.')
                    anchor = (time.monotonic(), frames.vision_frames())
                    command = transcribe(decode_microphone(self.read_microphone()), english_model(), 'en')
                else:
                    command = voice.listen(privacy['epoch'])
                    anchor = (time.monotonic(), frames.vision_frames())
                if frames.privacy() != privacy:
                    return self.reply(423, b'Voice stopped by privacy control.')
                result = self.assistant_reply(command, anchor, privacy)
                result['transcript'] = command
                if frames.privacy() == privacy:
                    try:
                        if tablet_audio:
                            result['audio'] = base64.b64encode(synthesize(result['answer'])).decode('ascii')
                        else:
                            voice.speak(result['answer'], privacy['epoch'])
                    except (ValueError, subprocess.SubprocessError, OSError):
                        result['audio_warning'] = 'The reply is available as text. Playback could not be prepared.'
                if frames.privacy() != privacy:
                    result.pop('audio', None)
                return self.json_reply(result)
            except (ValueError, EOFError) as error:
                return self.reply(422, str(error).encode())
            except (subprocess.SubprocessError, OSError):
                return self.reply(503, b'Local voice failed. Check Whisper and the Pi connection.')
            finally:
                voice_slot.release()

        def translation_reply(self):
            privacy = frames.privacy()
            if privacy['paused'] or self.headers.get('X-GIG-Privacy-Epoch') != privacy['epoch']:
                return self.reply(423, b'Translation stopped by privacy control.')
            tablet_output = self.path == '/translation/companion'
            if not tablet_output and voice is None:
                return self.reply(503, b'Start the Pi preview with an SSH key to translate through the Buds.')
            if not voice_slot.acquire(blocking=False):
                return self.reply(409, b'Another audio turn is running.')
            try:
                audio = self.read_microphone() if self.path != '/translation/buds' else None
                if frames.privacy() != privacy:
                    return self.reply(423, b'Translation stopped by privacy control.')
                result = translate_turn(voice, privacy['epoch'], audio,
                                        lambda: frames.privacy() == privacy,
                                        style=self.headers.get('X-GIG-Translation-Style', 'hindi'),
                                        tablet_output=tablet_output,
                                        input_language=self.headers.get('X-GIG-Input-Language', 'hi')
                                        if tablet_output else 'hi')
                return self.json_reply(result)
            except PermissionError as error:
                return self.reply(423, str(error).encode())
            except (ValueError, EOFError) as error:
                return self.reply(422, str(error).encode())
            except (OSError, subprocess.SubprocessError, KeyError, IndexError):
                return self.reply(503, b'Local translation unavailable. Check the model and audio connection.')
            finally:
                voice_slot.release()

        def video_translation_reply(self):
            privacy = frames.privacy()
            if privacy['paused'] or self.headers.get('X-GIG-Privacy-Epoch') != privacy['epoch']:
                return self.reply(423, b'Video translation paused by privacy control.')
            if not voice_slot.acquire(blocking=False):
                return self.reply(409, b'Another audio turn is running.')
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 1 <= size <= 16 * 1024 * 1024:
                    return self.reply(413, b'Choose a video of up to 16 MB.')
                self.connection.settimeout(20)
                video = self.rfile.read(size)
                if len(video) != size:
                    return self.reply(400, b'The video upload was incomplete.')
                allowed = lambda: frames.privacy() == privacy
                if not allowed():
                    return self.reply(423, b'Video translation discarded after privacy changed.')
                result = translate_video_clip(
                    video, allowed, input_language=self.headers.get('X-GIG-Input-Language', 'hi'),
                    style=self.headers.get('X-GIG-Translation-Style', 'hindi'),
                )
                if not allowed():
                    return self.reply(423, b'Video translation discarded after privacy changed.')
                return self.json_reply(result)
            except PermissionError as error:
                return self.reply(423, str(error).encode())
            except (ValueError, EOFError) as error:
                return self.reply(422, str(error).encode())
            except TimeoutError:
                return self.reply(408, b'Video upload timed out.')
            except (OSError, subprocess.SubprocessError, KeyError, IndexError):
                return self.reply(503, b'Local video translation could not finish.')
            finally:
                voice_slot.release()

        def tools_reply(self):
            if not tools_slot.acquire(blocking=False):
                return self.reply(409, b'Another tools request is running.')
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 1 <= length <= 4096:
                    return self.reply(413, b'Question exceeds the size limit.')
                self.connection.settimeout(5)
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError('Expected a question object.')
                if self.path == '/tools/maps':
                    estimate = data.get('estimate', False)
                    if type(estimate) is not bool:
                        raise ValueError('Choose whether to request an estimate.')
                    return self.json_reply(directions(data.get('origin'), data.get('destination'),
                        data.get('mode', 'driving'), estimate=estimate, steps=data.get('steps', False),
                        traffic=data.get('traffic', False)))
                if self.path == '/tools/research':
                    question = data.get('question', '')
                    if 'urls' not in data:
                        return self.json_reply(read_public_source(data.get('url'), question))
                    result = compare_sources(data['urls'], question)
                    if library:
                        evidence = {'answer': result['answer'], 'sources': [
                            {key: source[key] for key in ('url', 'title', 'excerpt', 'evidence') if key in source}
                            for source in result['sources']
                        ]}
                        library.save_evidence(question, evidence)
                    return self.json_reply(result)
                privacy = frames.privacy()
                if privacy['paused']:
                    return self.reply(423, b'Camera is paused.')
                mode = data.get('mode', 'ask')
                if mode in ('read', 'translate'):
                    frame = pick_live_frame(frames.vision_frames, privacy_ok=lambda: frames.privacy() == privacy)
                    if not frame:
                        return self.reply(404, b'No clear USB camera frame yet. Hold the camera steady.')
                    if not ocr_slot.acquire(blocking=False):
                        return self.reply(503, b'Another OCR job is running.')
                    try:
                        lines = extract_lines(frame.jpeg, **self.ocr_settings())
                    finally:
                        ocr_slot.release()
                    answer = '\n'.join(line['text'] for line in lines)
                    if mode == 'translate' and answer and frames.privacy() == privacy:
                        target, source = ('Hindi', 'English') if self.ocr_settings()['language'] == 'eng' else ('English', 'Hindi or English')
                        answer = translate_text(answer, source, target)
                    answer = answer or 'No readable text found. Move closer and hold the camera steady.'
                elif mode == 'search':
                    result = answer_camera(
                        'Give a short image-search phrase for the main visible object. Use only visible details.', privacy)
                    answer = result['answer']
                elif mode == 'ask':
                    return self.json_reply(answer_camera(data.get('question'), privacy))
                else:
                    raise ValueError('Choose a camera action.')
                if frames.privacy() != privacy:
                    return self.reply(423, b'Frame analysis discarded after privacy changed.')
                if mode == 'search':
                    if result['status'] == 'answered':
                        result['url'] = 'https://www.google.com/search?' + urlencode({'tbm': 'isch', 'q': answer[:200]})
                    return self.json_reply(result)
                return self.json_reply({'answer': answer})
            except VisionPrivacyChanged as error:
                return self.reply(423, str(error).encode())
            except ValueError as error:
                return self.reply(422, str(error).encode())
            except (VisionUnavailable, MapsUnavailable) as error:
                return self.reply(503, str(error).encode())
            except TimeoutError:
                return self.reply(408, b'Request timed out.')
            except (OSError, subprocess.SubprocessError, ImportError, KeyError, IndexError):
                return self.reply(503, b'The local tool could not complete this request.')
            except sqlite3.Error:
                return self.reply(503, b'Could not save research history.')
            finally:
                tools_slot.release()

        def do_POST(self):
            if not self.authorized():
                return self.reply(401)
            if self.path in ('/tools/research', '/tools/vision', '/tools/maps'):
                return self.tools_reply()
            if self.path in ('/translation/buds', '/translation/tablet', '/translation/companion'):
                return self.translation_reply()
            if self.path == '/translation/video':
                return self.video_translation_reply()
            if library and self.path in ('/assistant/voice', '/assistant/tablet-voice'):
                return self.voice_reply()
            if library and self.path in ('/voice/decision', '/voice/announce', '/live/offer',
                                         '/live/stop', '/assistant/preferences'):
                return self.voice_control_reply()
            if library and self.path in (
                '/approvals', '/approvals/decision', '/reminders', '/reminders/cancel',
                '/routines', '/routines/run', '/privacy', '/assistant/text', '/calls', '/calls/action',
                '/delivery', '/delivery/decision',
            ):
                return self.update_workspace()
            if self.path in ('/scan/inspect', '/scan/extract', '/scan/qr'):
                return self.analyze_page()
            if self.path == '/scan/pdf':
                return self.export_pdf()
            if self.path not in ('/frame/scene', '/frame/reading'):
                return self.reply(404)
            try:
                size = int(self.headers.get('Content-Length', '0'))
            except ValueError:
                return self.reply(400)
            if not 4 <= size <= MAX_FRAME:
                return self.reply(413)
            self.connection.settimeout(5)
            jpeg = self.rfile.read(size)
            if len(jpeg) != size or not jpeg.startswith(b'\xff\xd8') or not jpeg.endswith(b'\xff\xd9'):
                return self.reply(400)
            frames.put(self.path.rsplit('/', 1)[1], jpeg)
            self.reply(204)

        def log_message(self, *_):
            pass

    class Server(ThreadingHTTPServer):
        last_reminder_check = 0
        call_worker = None
        delivery_worker = None
        memory_worker = None
        last_memory_check = 0

        def server_close(self):
            if gateway:
                gateway.close()
            super().server_close()

        def check_deliveries(self):
            try:
                deliveries.step()
            except sqlite3.Error:
                pass

        def check_calls(self):
            try:
                calls.step()
            except sqlite3.Error:
                pass

        def service_actions(self):
            now = time.monotonic()
            if library and now - self.last_reminder_check >= 2:
                self.last_reminder_check = now
                if self.call_worker is None or not self.call_worker.is_alive():
                    self.call_worker = threading.Thread(target=self.check_calls, daemon=True)
                    self.call_worker.start()
                if self.delivery_worker is None or not self.delivery_worker.is_alive():
                    self.delivery_worker = threading.Thread(target=self.check_deliveries, daemon=True)
                    self.delivery_worker.start()
                if (os.environ.get('GIG_LETTA_URL') and now - self.last_memory_check >= 15 and
                        (self.memory_worker is None or not self.memory_worker.is_alive())):
                    self.last_memory_check = now
                    self.memory_worker = threading.Thread(target=memory.sync_letta, daemon=True)
                    self.memory_worker.start()
                try:
                    library.deliver_reminders()
                except sqlite3.Error:
                    # Retry at the next interval if the database is busy.
                    pass

    return Server((host, port), Handler)


def library_path():
    return os.environ.get('GIG_LIBRARY') or Path.home() / '.local/share/hey-gig/library.sqlite3'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8080)
    args = parser.parse_args()
    token = os.environ.get('GIG_TOKEN', '')
    if len(token) < 24:
        parser.error('Set GIG_TOKEN to a random token of at least 24 characters')
    server = make_server(args.host, args.port, token, library_path())
    print(f'GIG viewer: http://{args.host}:{args.port}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
