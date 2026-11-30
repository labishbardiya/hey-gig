"""Opt-in Pipecat peer audio and GPT-Live client delegation."""
import asyncio
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass, field
from importlib.util import find_spec
import json
import os
import re
import secrets
from threading import Event, Lock, Thread
import time

from gig.provider_setup import read_private_value


SESSION_SECONDS = 11 * 60
SIGNAL_SECONDS = 12
READY_SECONDS = 25
FRONTEND_PROMPT = """You are Hey GIG, an approachable voice assistant. Speak naturally in the user's
language, including Hindi and English. Keep acknowledgments brief and leave room to interrupt.
If you hear the user talking, listen and let them finish. Delegate all actions, corrections,
document questions, camera questions, photo capture, and requests for directions to the local backend. For a correction like 'use the
second scan', delegate it even while an earlier action is pending. Do not claim a draft was
sent, a call was placed, or an upload completed before backend confirmation. Explain what the
user should review on the tablet when approval is needed. A later correction takes precedence.
Acknowledge a wait only when useful. Use natural pacing and occasional conversational cues."""
CONVERSATION_ID = re.compile(r'[\w-]{1,80}', re.ASCII)
SESSION_ID = re.compile(r'[\w-]{16,80}', re.ASCII)
SPOKEN_LANGUAGES = {
    'en': 'English', 'english': 'English', 'hi': 'Hindi', 'hindi': 'Hindi', 'hinglish': 'Hinglish',
}
REPLY_STYLES = {
    'concise': 'Keep replies especially concise.',
    'detailed': 'Add detail when it helps answer the request.',
    'warm': 'Use a warm and conversational tone.',
}


class LiveVoiceUnavailable(RuntimeError):
    """The opt-in realtime voice provider or transport is unavailable."""


class LiveVoiceBusy(RuntimeError):
    """The local singleton voice slot already belongs to an active session."""


def _utterance(request):
    """Read the user-only lines from Pipecat's transcript envelope."""
    lines = request.splitlines()
    if not lines or lines[0] not in {
        'Voice conversation so far:', 'Voice conversation since the previous delegation:'
    }:
        return ''
    turns = [line[6:].strip() for line in lines[1:] if line.startswith('USER: ')]
    return '\n'.join(turns).strip()[:1200]


def _voice_prompt(preferences):
    """Apply only fixed prompts selected by the user's preference values."""
    if not isinstance(preferences, dict):
        return FRONTEND_PROMPT
    language = preferences.get('spoken_language')
    style = preferences.get('reply_style')
    instructions = []
    preferred_language = SPOKEN_LANGUAGES.get(language.strip().casefold()) if isinstance(language, str) else None
    preferred_style = REPLY_STYLES.get(style.strip().casefold()) if isinstance(style, str) else None
    if preferred_language:
        instructions.append(f'Prefer {preferred_language} unless the user asks for another language.')
    if preferred_style:
        instructions.append(preferred_style)
    return '\n'.join([FRONTEND_PROMPT, *instructions])


def _api_key():
    return os.getenv('OPENAI_API_KEY', '').strip() or read_private_value('openai-api-key')


@dataclass
class _Session:
    id: str
    owner: str
    allowed: object
    ended: asyncio.Event = field(default_factory=asyncio.Event)
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    peer: object = None
    provider: object = None
    user_speaking: bool = False
    assistant_speaking: bool = False
    phase_times: dict = field(default_factory=dict)
    delegating: bool = False
    end_reason: str = 'stopped'
    announcements: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=4))

    def publish(self, event, **values):
        if self.peer:
            self.peer.send_app_message({'type': 'hey-gig-live', 'event': event, **values})

    def end_audio(self, now):
        if self.assistant_speaking:
            self.assistant_speaking = False
            barge = self.phase_times.pop('barge', None)
            self.publish('audio_stopped', interruption_ms=round((now - barge) * 1000) if barge else None)


class LiveVoiceGateway:
    """One short-lived WebRTC session controlled by the authenticated app."""

    def __init__(self, delegate, *, preferences=None):
        self._delegate = delegate
        self._preferences = preferences
        self._lock = Lock()
        self._loop = None
        self._thread = None
        self._active = None
        self._closed = False

    def available(self):
        return (
            not self._closed and os.getenv('GIG_LIVE_ENABLED') == '1'
            and bool(_api_key()) and find_spec('pipecat') is not None
        )

    def _event_loop(self):
        with self._lock:
            if self._closed:
                raise LiveVoiceUnavailable('Live voice has shut down.')
            if self._loop is None:
                started = Event()

                def run():
                    loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(loop)
                    self._loop = loop
                    started.set()
                    try:
                        loop.run_forever()
                    finally:
                        loop.run_until_complete(loop.shutdown_asyncgens())
                        loop.close()

                self._thread = Thread(target=run, name='gig-livevoice', daemon=True)
                self._thread.start()
                if not started.wait(3):
                    raise LiveVoiceUnavailable('The voice runtime could not start.')
            return self._loop

    def _submit(self, coroutine, timeout=SIGNAL_SECONDS):
        try:
            future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        except RuntimeError as error:
            coroutine.close()
            raise LiveVoiceUnavailable('Live voice has shut down.') from error
        try:
            return future.result(timeout)
        except FutureTimeoutError as error:
            future.cancel()
            raise LiveVoiceUnavailable('The voice connection timed out.') from error

    def offer(self, payload, allowed, *, conversation_id):
        if not self.available():
            raise LiveVoiceUnavailable('Live voice is unavailable. Use local voice instead.')
        if not isinstance(conversation_id, str) or not CONVERSATION_ID.fullmatch(conversation_id):
            raise ValueError('A valid conversation is required.')
        if not isinstance(payload, dict) or payload.get('type') != 'offer':
            raise ValueError('A WebRTC offer is required.')
        sdp = payload.get('sdp')
        if not isinstance(sdp, str) or not 1 <= len(sdp) <= 64_000:
            raise ValueError('The WebRTC offer has an invalid size.')
        media = [line.split(' ', 1)[0] for line in sdp.splitlines() if line.startswith('m=')]
        if media != ['m=audio', 'm=application']:
            raise ValueError('Live voice requires one audio and one data channel.')
        self._event_loop()
        return self._submit(self._offer(sdp, allowed, conversation_id))

    async def _offer(self, sdp, allowed, owner):
        from loguru import logger

        # Pipecat debug logs can carry conversation text and model outputs.
        logger.disable('pipecat')
        from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection

        if self._active is not None:
            raise LiveVoiceBusy('A live voice session is already open.')
        if not allowed():
            raise PermissionError('Voice paused by privacy control.')
        session = _Session(secrets.token_urlsafe(24), owner, allowed)
        self._active = session
        try:
            # An empty ICE server list keeps signaling on the LAN.
            session.peer = SmallWebRTCConnection(ice_servers=[])
            await session.peer.initialize(sdp, 'offer')
            if not allowed():
                raise PermissionError('Voice paused by privacy control.')
            answer = session.peer.get_answer()
            if not answer:
                raise LiveVoiceUnavailable('The WebRTC offer could not be answered.')
            session.task = asyncio.create_task(self._run(session))
            return {**answer, 'session_id': session.id}
        except BaseException:
            try:
                if session.peer:
                    await session.peer.disconnect()
            finally:
                if self._active is session:
                    self._active = None
            raise

    @staticmethod
    async def _listen_for_end(session):
        start = time.monotonic()
        while not session.ended.is_set():
            now = time.monotonic()
            elapsed = now - start
            if not session.allowed():
                return 'privacy'
            if elapsed >= SESSION_SECONDS:
                return 'expired'
            if not session.ready.is_set() and elapsed >= READY_SECONDS:
                return 'provider_timeout'
            if session.assistant_speaking and now - session.phase_times.get('audio_last', now) > .8:
                session.end_audio(now)
            if (session.ready.is_set() and not session.user_speaking
                    and not session.assistant_speaking and not session.delegating
                    and not session.announcements.empty()):
                from pipecat.services.openai.live.events import SessionCommentaryAppendEvent

                text = session.announcements.get_nowait()
                await session.provider.send_client_event(SessionCommentaryAppendEvent(
                    delegation_id=None, content=text,
                ))
            try:
                await asyncio.wait_for(session.ended.wait(), .25)
            except asyncio.TimeoutError:
                pass
        return session.end_reason

    async def _run(self, session):
        pipeline = watcher = runner = None
        try:
            runner = await self._create_pipeline(session)
            pipeline = asyncio.create_task(runner.run())
            watcher = asyncio.create_task(self._listen_for_end(session))
            done, _ = await asyncio.wait((pipeline, watcher), return_when=asyncio.FIRST_COMPLETED)
            if watcher in done:
                reason = watcher.result()
            else:
                pipeline.result()
                reason = session.end_reason if session.ended.is_set() else 'closed'
            session.publish('ended', reason=reason)
        except Exception:
            session.publish('ended', reason='provider_error')
        finally:
            session.ended.set()
            if watcher is not None:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
            if pipeline is not None and not pipeline.done():
                try:
                    await asyncio.wait_for(runner.cancel(), 2)
                    await asyncio.wait_for(asyncio.shield(pipeline), 3)
                except Exception:
                    pipeline.cancel()
                    await asyncio.gather(pipeline, return_exceptions=True)
            try:
                await session.peer.disconnect()
            finally:
                if self._active is session:
                    self._active = None

    async def _create_pipeline(self, session):
        from pipecat.frames.frames import (
            InputAudioRawFrame, LLMContextFrame, LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMRunFrame,
            LLMTextFrame, OutputAudioRawFrame, ProposedUserStartedSpeakingFrame,
            ProposedUserStoppedSpeakingFrame, TTSStoppedFrame,
        )
        from pipecat.pipeline.pipeline import Pipeline
        from pipecat.pipeline.worker import PipelineWorker, ProcessorUnusablePolicy
        from pipecat.processors.aggregators.llm_context import LLMContext, standard_message_text
        from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
        from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
        from pipecat.services.llm_service import LLMService
        from pipecat.services.openai.live.llm import OpenAILiveLLMService
        from pipecat.transports.base_transport import TransportParams
        from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
        from pipecat.workers.llm import BackendLLMWorker
        from pipecat.workers.runner import WorkerRunner

        delegate = self._delegate

        class LocalBackend(LLMService):
            async def process_frame(self, frame, direction):
                await super().process_frame(frame, direction)
                if not isinstance(frame, LLMContextFrame):
                    await self.push_frame(frame, direction)
                    return
                messages = frame.context.get_messages()
                request = next((standard_message_text(item) for item in reversed(messages)
                                if isinstance(item, dict) and item.get('role') == 'user'), '')
                speech = _utterance(request)
                if speech and session.allowed() and not session.ended.is_set():
                    try:
                        session.delegating = True
                        session.publish('delegation_started')
                        result = await asyncio.to_thread(delegate, session.owner, speech)
                        answer = result.get('answer') if isinstance(result, dict) else result
                        answer = str(answer or 'The local task returned no answer.')[:1200]
                        if isinstance(result, dict) and session.allowed() and not session.ended.is_set():
                            navigation = {key: result[key] for key in ('route', 'route_request', 'route_replay') if key in result}
                            if navigation and len(json.dumps(navigation, ensure_ascii=False).encode()) <= 48 * 1024:
                                session.publish('navigation', **navigation)
                            if type(result.get('capture')) is int:
                                session.publish('capture_saved', capture=result['capture'])
                    except Exception:
                        answer = 'I could not complete the local request.'
                    finally:
                        session.delegating = False
                        if session.allowed() and not session.ended.is_set():
                            session.publish('delegation_finished')
                else:
                    answer = 'Please repeat what you want me to do.'
                if session.allowed() and not session.ended.is_set():
                    await self.push_frame(LLMFullResponseStartFrame())
                    await self.push_frame(LLMTextFrame('>> ' + answer))
                    await self.push_frame(LLMFullResponseEndFrame())

        class UserOnlyLiveService(OpenAILiveLLMService):
            def _take_transcript(self):
                return [item for item in super()._take_transcript() if item.get('role') == 'user']

        class InputPrivacy(FrameProcessor):
            async def process_frame(self, frame, direction):
                await super().process_frame(frame, direction)
                if not isinstance(frame, InputAudioRawFrame) or (session.allowed() and not session.ended.is_set()):
                    await self.push_frame(frame, direction)

        class AudioEvents(FrameProcessor):
            async def process_frame(self, frame, direction):
                await super().process_frame(frame, direction)
                now = time.monotonic()
                if isinstance(frame, ProposedUserStartedSpeakingFrame):
                    session.user_speaking = True
                    session.phase_times['user_start'] = now
                    if session.assistant_speaking:
                        session.phase_times['barge'] = now
                    session.publish('user_started', overlapping=session.assistant_speaking)
                elif isinstance(frame, ProposedUserStoppedSpeakingFrame):
                    session.user_speaking = False
                    session.phase_times['user_end'] = now
                    session.publish('user_stopped')
                elif isinstance(frame, OutputAudioRawFrame) and direction == FrameDirection.DOWNSTREAM:
                    session.phase_times['audio_last'] = now
                    if not session.assistant_speaking:
                        session.assistant_speaking = True
                        ended = session.phase_times.pop('user_end', None)
                        session.publish('audio_started', milliseconds=round((now - ended) * 1000) if ended else None)
                elif isinstance(frame, TTSStoppedFrame):
                    session.end_audio(now)
                if not isinstance(frame, OutputAudioRawFrame) or (session.allowed() and not session.ended.is_set()):
                    await self.push_frame(frame, direction)

        transport = SmallWebRTCTransport(
            webrtc_connection=session.peer,
            params=TransportParams(audio_in_enabled=True, audio_out_enabled=True),
        )
        preferences = await asyncio.to_thread(self._preferences) if self._preferences else None
        backend = BackendLLMWorker(llm=LocalBackend())
        provider = UserOnlyLiveService(
            api_key=_api_key(),
            settings=OpenAILiveLLMService.Settings(
                model=os.getenv('GIG_LIVE_MODEL', 'gpt-live-1.1'),
                system_instruction=_voice_prompt(preferences), store=False,
            ),
            delegation=OpenAILiveLLMService.ClientDelegation(backend=backend, timeout_secs=35),
        )
        session.provider = provider
        user, assistant = LLMContextAggregatorPair(LLMContext())
        worker = PipelineWorker(
            Pipeline([transport.input(), InputPrivacy(), user, provider, AudioEvents(), transport.output(), assistant]),
            processor_unusable_policy=ProcessorUnusablePolicy.END,
        )
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)

        @transport.event_handler('on_client_connected')
        async def connected(_transport, _client):
            await worker.queue_frames([LLMRunFrame()])

        @transport.event_handler('on_client_disconnected')
        async def disconnected(_transport, _client):
            session.ended.set()

        @provider.event_handler('on_session_started')
        async def provider_ready(_provider, _info):
            session.ready.set()
            session.publish('ready')

        @worker.event_handler('on_pipeline_error')
        async def pipeline_error(_worker, _frame):
            session.end_reason = 'provider_error'
            session.ended.set()

        return runner

    def stop(self, session_id, *, conversation_id):
        if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
            raise ValueError('A valid live voice session is required.')
        if self._loop is None or self._closed:
            return False
        return self._submit(self._stop(session_id, conversation_id))

    async def _stop(self, session_id, owner):
        session = self._active
        if session is None or session.id != session_id or session.owner != owner:
            return False
        session.ended.set()
        return True

    def announce(self, session_id, text, *, conversation_id):
        """Queue a short confirmed event for a pause in an active conversation."""
        if self._loop is None or self._closed or not isinstance(text, str) or not text.strip():
            return False
        return self._submit(self._announce(session_id, text.strip()[:500], conversation_id))

    async def _announce(self, session_id, text, owner):
        session = self._active
        if (session is None or session.id != session_id or session.owner != owner
                or not session.ready.is_set() or not session.allowed() or session.ended.is_set()):
            return False
        if session.announcements.full():
            return False
        session.announcements.put_nowait(text)
        return True

    def close(self):
        with self._lock:
            self._closed = True
            loop = self._loop
        if loop is None:
            return
        try:
            self._submit(self._shutdown(), timeout=8)
        finally:
            loop.call_soon_threadsafe(loop.stop)
            self._thread.join(timeout=2)

    async def _shutdown(self):
        if self._active:
            self._active.ended.set()
            if self._active.task:
                await self._active.task
