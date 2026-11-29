// Browser transport for opt-in conversation. Local audio is sent only after a detected utterance.
const PROCESSOR = `
class GIGAudio extends AudioWorkletProcessor {
  constructor() {
    super();
    this.block = new Float32Array(Math.round(sampleRate / 50));
    this.offset = 0;
  }
  process(inputs) {
    const input = inputs[0][0];
    if (!input) return true;
    for (const value of input) {
      this.block[this.offset++] = value;
      if (this.offset === this.block.length) {
        const block = this.block;
        this.block = new Float32Array(block.length);
        this.offset = 0;
        this.port.postMessage(block, [block.buffer]);
      }
    }
    return true;
  }
}
registerProcessor('hey-gig-audio', GIGAudio);
`;

function wave(blocks, rate) {
  const size = blocks.reduce((count, block) => count + block.length, 0) * 2;
  const buffer = new ArrayBuffer(44 + size);
  const view = new DataView(buffer);
  const stamp = (offset, text) => {
    for (const character of text) view.setUint8(offset++, character.charCodeAt(0));
  };
  stamp(0, 'RIFF');
  view.setUint32(4, 36 + size, true);
  stamp(8, 'WAVEfmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  stamp(36, 'data');
  view.setUint32(40, size, true);
  let offset = 44;
  for (const block of blocks) {
    for (const value of block) {
      view.setInt16(offset, Math.round(Math.max(-1, Math.min(1, value)) * 32767), true);
      offset += 2;
    }
  }
  return new Blob([buffer], { type: 'audio/wav' });
}

export class VoiceSession {
  constructor(options) {
    this.options = options;
    this.life = new AbortController();
    this.turn = 0;
    this.preroll = [];
    this.loud = 0;
    this.quiet = 0;
    this.capturing = null;
  }

  async start(mode) {
    this.mode = mode;
    this.stream = await navigator.mediaDevices.getUserMedia({
      video: false, audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    if (this.life.signal.aborted) {
      this.stream.getTracks().forEach(track => track.stop());
      return;
    }
    if (mode === 'cloud') await this.cloud();
    else await this.local();
  }

  async cloud() {
    const peer = new RTCPeerConnection();
    this.peer = peer;
    peer.addTrack(this.stream.getAudioTracks()[0], this.stream);
    const signals = peer.createDataChannel('rtvi-ai');
    signals.onopen = () => signals.send(JSON.stringify({
      id: crypto.randomUUID(), label: 'rtvi-ai', type: 'client-ready',
      data: { version: '1.0.0' },
    }));
    signals.onmessage = event => {
      try { this.options.signal(JSON.parse(event.data)); } catch (_) { /* Ignore malformed media metadata. */ }
    };
    peer.ontrack = event => this.options.remote(event.streams[0] || new MediaStream([event.track]));
    peer.onconnectionstatechange = () => {
      if (peer.connectionState === 'connected') this.options.status('Connecting to cloud voice…');
      if (peer.connectionState === 'failed') this.options.fail(new Error('The voice media connection failed.'));
    };
    await peer.setLocalDescription(await peer.createOffer());
    for (let attempt = 0; peer.iceGatheringState !== 'complete' && attempt < 40; attempt++) {
      if (this.life.signal.aborted) return;
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    const answer = await this.options.request('/live/offer', {
      type: 'offer', sdp: peer.localDescription.sdp,
    });
    this.id = answer.session_id;
    if (this.life.signal.aborted) {
      this.options.request('/live/stop', { session_id: this.id }).catch(() => {});
      return;
    }
    await peer.setRemoteDescription({ type: answer.type, sdp: answer.sdp });
  }

  async local() {
    const context = new AudioContext();
    this.context = context;
    const url = URL.createObjectURL(new Blob([PROCESSOR], { type: 'text/javascript' }));
    try {
      await context.audioWorklet.addModule(url);
    } finally {
      URL.revokeObjectURL(url);
    }
    if (this.life.signal.aborted) return;
    const source = context.createMediaStreamSource(this.stream);
    const processor = new AudioWorkletNode(context, 'hey-gig-audio');
    source.connect(processor);
    processor.connect(context.destination);
    processor.port.onmessage = event => this.sample(event.data);
    this.processor = processor;
    await context.resume();
    this.options.status('Listening locally');
  }

  sample(block) {
    if (this.life.signal.aborted) return;
    const level = Math.sqrt(block.reduce((sum, value) => sum + value * value, 0) / block.length);
    const speaking = level >= .014;
    this.loud = speaking ? this.loud + 1 : 0;
    if (!this.capturing) {
      this.preroll.push(block);
      if (this.preroll.length > 12) this.preroll.shift();
      if (this.loud < 4) return;
      this.capturing = this.preroll.splice(0);
      this.quiet = 0;
      this.turn++;
      this.options.interrupt();
      this.options.status('Listening…');
      return;
    }
    this.capturing.push(block);
    this.quiet = speaking ? 0 : this.quiet + 1;
    if (this.quiet < 28 && this.capturing.length < 350) return;
    const blocks = this.capturing;
    this.capturing = null;
    this.loud = 0;
    if (blocks.length - this.quiet >= 10) {
      this.pending = { blocks, turn: this.turn, ended: performance.now() };
      this.drain();
    } else if (!this.busy) this.options.status('Listening locally');
  }

  async drain() {
    if (this.busy || this.life.signal.aborted) return;
    this.busy = true;
    try {
      while (this.pending && !this.life.signal.aborted) {
        const item = this.pending;
        this.pending = null;
        this.options.status('Working…');
        const result = await this.options.upload(wave(item.blocks, this.context.sampleRate), this.life.signal);
        if (!this.life.signal.aborted && this.turn === item.turn) {
          this.options.reply(result, item.ended);
          this.options.status('Listening locally');
        }
      }
    } catch (error) {
      if (!this.life.signal.aborted && !this.capturing) this.options.status(error.message);
    } finally {
      this.busy = false;
      if (this.pending) this.drain();
    }
  }

  stop() {
    this.life.abort();
    this.pending = null;
    this.capturing = null;
    if (this.processor) this.processor.port.onmessage = null;
    this.stream?.getTracks().forEach(track => track.stop());
    if (this.context && this.context.state !== 'closed') this.context.close().catch(() => {});
    this.peer?.close();
    if (this.id) this.options.request('/live/stop', { session_id: this.id }).catch(() => {});
  }
}
