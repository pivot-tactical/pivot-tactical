// Mic capture worklet: buffers 16 kHz mono float samples and posts ~40 ms
// frames to the main thread, which converts them to PCM and streams to the
// server over the WebSocket (spec §6.3). The AudioContext is created at 16 kHz,
// so no resampling is needed here.
//
// process() runs on the realtime audio thread every render quantum (~125/s) for
// as long as the mic is warm, so it copies each quantum straight into one
// preallocated frame buffer instead of allocating a copy per quantum and a
// fresh array of chunks per frame. Only the posted frame itself is allocated
// (its buffer is transferred to the main thread).
class PivotMicProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.target = 640; // ~40 ms at 16 kHz
    this.buf = new Float32Array(this.target);
    this.count = 0;
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (ch && ch.length) {
      const need = this.count + ch.length;
      if (need > this.buf.length) {
        // A quantum size that does not divide the target: grow to fit, so the
        // frame still carries every buffered sample, as before.
        const grown = new Float32Array(need);
        grown.set(this.buf.subarray(0, this.count));
        this.buf = grown;
      }
      this.buf.set(ch, this.count);
      this.count = need;
      if (this.count >= this.target) {
        const full = this.count === this.buf.length;
        const out = full ? this.buf : this.buf.slice(0, this.count);
        this.port.postMessage(out, [out.buffer]);
        // Transferring detaches the posted buffer; replace it only then.
        if (full) this.buf = new Float32Array(this.target);
        this.count = 0;
      }
    }
    return true;
  }
}
registerProcessor("pivot-mic", PivotMicProcessor);
