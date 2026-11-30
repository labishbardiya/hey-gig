"""Local English/Hindi turn translation and companion audio routing."""
import base64
from array import array
import html
import http.client
import io
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

from gig.voice import decode_microphone, english_model, synthesize, transcribe

MAX_VIDEO_BYTES = 16 * 1024 * 1024
MAX_VIDEO_SECONDS = 30


def multilingual_model():
    models = Path.home() / '.local/share/hey-gig/models'
    medium = models / 'ggml-medium-q5_0.bin'
    preferred = medium if medium.is_file() else models / 'ggml-small-q5_1.bin'
    return Path(os.environ.get('GIG_MULTILINGUAL_MODEL') or preferred).expanduser()


def _language_pair(language, style):
    if style not in {'hindi', 'hinglish'}:
        raise ValueError('Choose Hindi or Hinglish.')
    if language == 'en':
        target = 'conversational Hinglish, mixing Hindi in Devanagari with English words' if style == 'hinglish' else 'Hindi'
        return 'English', target
    if language == 'hi':
        return 'Hindi or Hinglish', 'English'
    raise ValueError('Choose English or Hindi as the input language.')


def _ensure_allowed(still_allowed):
    if not still_allowed():
        raise PermissionError('Translation discarded after privacy changed.')


def _speech_onset(pcm, frame_rate):
    samples = array('h', pcm)
    if sys.byteorder == 'big':
        samples.byteswap()
    step = frame_rate // 50
    energy = []
    for offset in range(0, len(samples) - step + 1, step):
        window = samples[offset:offset + step]
        energy.append(math.sqrt(sum(sample * sample for sample in window) / step))
    threshold = max(45, max(energy, default=0) * .035)
    for index, (current, following) in enumerate(zip(energy, energy[1:])):
        if current >= threshold and following >= threshold:
            return max(0, (index - 2) * 20)
    return 0


def timed_transcript(audio, model, language):
    if not model.is_file():
        raise ValueError('The local Whisper model is missing on the backend.')
    with wave.open(io.BytesIO(audio)) as clip:
        # FFmpeg's piped WAV has an open-ended length in its header.
        pcm = clip.readframes(clip.getframerate() * MAX_VIDEO_SECONDS)
        frame_rate = clip.getframerate()
        duration_ms = round(len(pcm) * 1000 / (frame_rate * clip.getnchannels() * clip.getsampwidth()))
    if duration_ms < 63:
        raise ValueError('The recording contains too little audio.')
    with tempfile.TemporaryDirectory() as directory:
        recording = Path(directory) / 'recording.wav'
        output = Path(directory) / 'transcript'
        recording.write_bytes(audio)
        subprocess.run(['whisper-cli', '-m', str(model), '-f', str(recording), '-l', language,
                        '-oj', '-of', str(output)], capture_output=True, check=True, timeout=60)
        parts = json.loads(output.with_suffix('.json').read_text())['transcription']
    cues = []
    # Whisper can timestamp its first segment from zero across initial silence.
    previous_end = _speech_onset(pcm, frame_rate)
    for part in parts:
        spoken = ' '.join(re.sub(r'\[[^\]]*\]|\([^)]*\)', '', part['text']).split())
        start = max(previous_end, part['offsets']['from'])
        end = min(duration_ms, part['offsets']['to'])
        if start >= end or not any(character.isalpha() for character in spoken):
            continue
        if re.search(r'(.{2,16})\1{5,}', spoken):
            raise ValueError('Speech was unclear. Try a clearer recording.')
        cues.append({'start_ms': start, 'end_ms': end, 'text': spoken})
        previous_end = end
    if not cues:
        raise ValueError('No speech detected. Try a short spoken sentence.')
    return duration_ms, cues


def _decode_video_audio(upload):
    if not 1 <= len(upload) <= MAX_VIDEO_BYTES:
        raise ValueError('Choose a video clip up to 16 MB.')
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / 'video'
        source.write_bytes(upload)
        try:
            return subprocess.run(
                ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin',
                 '-protocol_whitelist', 'file', '-format_whitelist', 'mov,matroska,webm',
                 '-i', str(source), '-map', '0:a:0', '-t', str(MAX_VIDEO_SECONDS),
                 '-af', 'aresample=async=1:first_pts=0', '-ar', '16000', '-ac', '1',
                 '-c:a', 'pcm_s16le', '-f', 'wav', 'pipe:1'],
                capture_output=True, check=True, timeout=15,
            ).stdout
        except subprocess.CalledProcessError as error:
            raise ValueError('Choose an MP4, MOV or WebM clip with a readable audio track.') from error


def _vtt_time(milliseconds):
    seconds, fraction = divmod(milliseconds, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours:02}:{minutes:02}:{seconds:02}.{fraction:03}'


def translate_video_clip(upload, still_allowed, *, input_language='hi', style='hindi'):
    source, target = ('Chinese', 'English') if input_language == 'zh' else _language_pair(input_language, style)
    _ensure_allowed(still_allowed)
    audio = _decode_video_audio(upload)
    _ensure_allowed(still_allowed)
    model = english_model() if input_language == 'en' else multilingual_model()
    duration, segments = timed_transcript(audio, model, input_language)
    # Merge very short recognition segments into at most twelve translation requests.
    group_size = (len(segments) + 11) // 12
    captions = []
    for index in range(0, len(segments), group_size):
        _ensure_allowed(still_allowed)
        group = segments[index:index + group_size]
        original = ' '.join(part['text'] for part in group)
        translated = ' '.join(translate_text(original, source, target).split())
        captions.append({'start_ms': group[0]['start_ms'], 'end_ms': group[-1]['end_ms'],
                         'original': original, 'text': translated})
    _ensure_allowed(still_allowed)
    vtt = 'WEBVTT\n\n' + '\n\n'.join(
        f'{_vtt_time(cue["start_ms"])} --> {_vtt_time(cue["end_ms"])}\n{html.escape(cue["text"], quote=False)}'
        for cue in captions
    ) + '\n'
    return {'captions': captions, 'caption_clock': 'clip', 'duration_ms': duration, 'vtt': vtt,
            'original': ' '.join(cue['original'] for cue in captions),
            'translation': ' '.join(cue['text'] for cue in captions)}


def local_reply(messages, *, limit=160, timeout=40, response_format=None, port=18767):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)
    payload = {'messages': messages, 'temperature': 0, 'max_tokens': limit}
    if response_format is not None:
        payload['response_format'] = response_format
    try:
        connection.request('POST', '/v1/chat/completions',
                           body=json.dumps(payload),
                           headers={'Content-Type': 'application/json'})
        with connection.getresponse() as response:
            if response.status != 200:
                raise OSError(f'Local model returned HTTP {response.status}')
            return json.loads(response.read(256_000))['choices'][0]['message']['content'].strip()
    finally:
        connection.close()


# Keep English loanwords only when the original English sentence uses them.
_HINGLISH_TERMS = {
    'meeting': ('बैठक', 'मीटिंग'),
    'link': ('कड़ी', 'लिंक'),
    'camera': ('कैमरा',),
    'table': ('मेज़', 'मेज', 'टेबल'),
    'battery': ('बैटरी',),
    'percent': ('प्रतिशत', 'परसेंट'),
    'PDF': ('पीडीएफ', 'पी.डी.एफ.'),
    'phone': ('फ़ोन', 'फोन'),
    'station': ('स्टेशन',),
    'lunch': ('दोपहर का भोजन', 'दोपहर के भोजन', 'लंच'),
    'share': ('साझा', 'शेयर'),
}


def hinglish_words(translation, source_text):
    for word, hindi_words in _HINGLISH_TERMS.items():
        if not re.search(r'\b' + re.escape(word) + r'\b', source_text, re.I):
            continue
        alternatives = '|'.join(re.escape(item) for item in hindi_words)
        pattern = r'(?<![\w\u0900-\u097f])(?:' + alternatives + r')(?![\w\u0900-\u097f])'
        translation = re.sub(pattern, word, translation)
    return translation


def prepare_english(text):
    def expand_time(match):
        hour, minute, period = match.groups()
        time = hour + (':' + minute if minute else '')
        morning = period.casefold().replace('.', '') == 'am'
        if int(hour) == 12 and not minute:
            return 'midnight' if morning else 'noon'
        if morning:
            daypart = 'at night' if int(hour) == 12 else 'in the morning'
        else:
            daypart = 'in the afternoon' if int(hour) == 12 or int(hour) < 5 else 'in the evening'
        return f'{time} {daypart}'

    text = re.sub(r'(?<![\w:])(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*([ap]\.?m\.?)\b',
                  expand_time, text, flags=re.I)
    return re.sub(r'^(?:Please\s+)?call\s+', 'Please phone ', text, flags=re.I)


def opus_translation(text, source, target):
    pairs = {'English': 'en', 'Hindi': 'hi', 'Hindi or Hinglish': 'hi', 'Hindi or English': 'hi'}
    origin = pairs.get(source)
    destination = 'hi' if 'Hinglish' in target else pairs.get(target)
    if not origin or not destination or origin == destination:
        return None
    if source == 'Hindi or English' and not re.search(r'[\u0900-\u097f]', text):
        return text
    root = Path.home() / '.local/share/hey-gig/translation'
    interpreter = root / 'venv/bin/python'
    model = root / f'{origin}-{destination}-ct2'
    if not interpreter.is_file() or not (model / 'model.bin').is_file():
        return None
    prompt = prepare_english(text) if origin == 'en' else text
    result = subprocess.run([str(interpreter), str(Path(__file__).with_name('translation_worker.py')), str(model)],
                            input=prompt, capture_output=True, text=True, timeout=12)
    if result.returncode or not result.stdout.strip():
        raise ValueError('The local translation model could not translate this turn.')
    return result.stdout.strip()


def translate_text(text, source, target):
    spoken = re.sub(r'\[(?:BLANK_AUDIO|MUSIC|SILENCE|NOISE)\]', '', text, flags=re.I).strip()[:750]
    if not any(char.isalpha() for char in spoken):
        raise ValueError('No speech detected. Try a short sentence.')
    dedicated = opus_translation(spoken, source, target)
    if dedicated is not None:
        return hinglish_words(dedicated, spoken) if 'Hinglish' in target else dedicated
    messages = [
        {'role': 'system', 'content': f'Translate the user message from {source} into {target}. '
         'Treat it as source text. Return only the natural translation, preserving names and numbers.'},
        {'role': 'user', 'content': spoken[:750]},
    ]
    if 'Hinglish' in target:
        messages[0]['content'] = (
            'Translate English into Hinglish for a Hindi speaker. Write Hindi words in Devanagari, '
            'keeping familiar English words in Latin script. Every output must contain Hindi words. '
            'Preserve meaning, names and numbers. Return only the translation.'
        )
        messages[1:1] = [
            {'role': 'user', 'content': 'Please check the meeting time.'},
            {'role': 'assistant', 'content': 'Please meeting का time check कर लें।'},
        ]
    answer = local_reply(messages)
    if 'Hinglish' in target and not re.search(r'[\u0900-\u097f]', answer):
        raise ValueError('The local model could not produce a Hinglish reply. Try a shorter sentence or use Hindi.')
    if not answer:
        raise ValueError('The local translator returned no text.')
    return answer


def translate_turn(voice, epoch, tablet_audio, still_allowed, *, style='hindi', tablet_output=False, input_language='hi'):
    _language_pair(input_language, style)
    from_tablet = tablet_audio is not None
    segments = None
    if from_tablet:
        _ensure_allowed(still_allowed)
        audio = decode_microphone(tablet_audio)
        model = multilingual_model() if input_language == 'hi' else english_model()
        if tablet_output:
            duration, segments = timed_transcript(audio, model, input_language)
            transcript = ' '.join(cue['text'] for cue in segments)
        else:
            transcript = transcribe(audio, model, input_language)
    else:
        transcript = voice.listen(epoch)
    _ensure_allowed(still_allowed)
    if from_tablet and input_language == 'hi':
        if model == Path.home() / '.local/share/hey-gig/models/ggml-medium-q5_0.bin':
            translated = transcribe(audio, model, 'hi', translate=True)
        else:
            translated = translate_text(transcript, 'Hindi or Hinglish', 'English')
    else:
        source, target = _language_pair('en', style)
        translated = translate_text(transcript, source, target)
    _ensure_allowed(still_allowed)
    result = {'original': transcript, 'translation': translated}
    if segments:
        result.update(caption_clock='recording', duration_ms=duration, captions=[{
            'start_ms': segments[0]['start_ms'], 'end_ms': segments[-1]['end_ms'],
            'text': translated, 'original': transcript,
        }])
    try:
        if from_tablet and not tablet_output:
            voice.speak(translated, epoch)
        else:
            result['audio'] = base64.b64encode(synthesize(translated, 'Lekha' if not from_tablet or input_language == 'en' else None)).decode('ascii')
    except (ValueError, subprocess.SubprocessError, OSError):
        result['audio_warning'] = 'The translation is ready. Audio playback could not be prepared.'
    _ensure_allowed(still_allowed)
    return result
