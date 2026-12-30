// Playback worklet: a small jitter buffer per radio, mixed into one output.
// The main thread posts { radioId, frame } with Float32 samples decoded from
// the server's 16 kHz PCM (spec §6.3).
//
// Every radio's stream runs at real time, so each needs its own queue and they
// must be summed. Played one after another from a single queue, two radios
// would take two seconds to play each second of audio.
const MAX_QUEUED = 3200; // 200 ms at 16 kHz: more than this is lag, not jitter
const KEEP_QUEUED = 1280; // 80 ms: what to keep when catching up

class PivotPlayerProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.radios = new Map(); // radioId -> { frames, pos, queued }
    this.port.onmessage = (e) => {
      const { radioId, frame } = e.data;
      let r = this.radios.get(radioId);
      if (!r) this.radios.set(radioId, (r = { frames: [], pos: 0, queued: 0 }));
      r.frames.push(frame);
      r.queued += frame.length;
      // After a stall the backlog arrives at once. Drop the oldest audio, or
      // this radio would stay late for as long as its stream keeps running.
      if (r.queued > MAX_QUEUED) {
        while (r.frames.length > 1 && r.queued > KEEP_QUEUED) {
          r.queued -= r.frames.shift().length - r.pos;
          r.pos = 0;
        }
      }
    };
  }
  process(_inputs, outputs) {
    const out = outputs[0][0];
    if (!out) return true;
    out.fill(0);
    for (const [radioId, r] of this.radios) {
      let i = 0;
      while (i < out.length && r.frames.length) {
        const frame = r.frames[0];
        const n = Math.min(out.length - i, frame.length - r.pos);
        for (let k = 0; k < n; k++) out[i + k] += frame[r.pos + k];
        i += n;
        r.pos += n;
        r.queued -= n;
        if (r.pos >= frame.length) {
          r.frames.shift();
          r.pos = 0;
        }
      }
      if (!r.frames.length) this.radios.delete(radioId);
    }
    for (let i = 0; i < out.length; i++) out[i] = Math.max(-1, Math.min(1, out[i]));
    return true;
  }
}
registerProcessor("pivot-player", PivotPlayerProcessor);
