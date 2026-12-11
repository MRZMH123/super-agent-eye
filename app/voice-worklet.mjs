// The graph resamples the microphone to 16 kHz and mixes it to one input channel.
// This processor leaves its output silent. Keeping the PCM here also preserves
// audio if the page is busy handling an image or rendering recognition results.
class VoiceRecorder extends AudioWorkletProcessor {
  constructor() {
    super();
    this.pcm = new Int16Array(sampleRate * 60);
    this.count = 0;
    this.peak = 0;
    this.nextReport = 0;
    this.port.onmessage = event => { if (event.data === "finish") this.finish(); };
  }

  finish() {
    if (!this.pcm) return;
    const samples = this.pcm.slice(0, this.count);
    this.pcm = null;
    this.port.postMessage({ type: "complete", samples, peak: this.peak }, [samples.buffer]);
  }

  process(inputs) {
    if (!this.pcm) return false;
    const input = inputs[0]?.[0];
    if (!input?.length) return true;
    const length = Math.min(input.length, this.pcm.length - this.count);
    let sumSquares = 0;
    for (let i = 0; i < length; i++) {
      const value = Math.max(-1, Math.min(1, input[i]));
      this.pcm[this.count++] = Math.round(value * (value < 0 ? 32768 : 32767));
      this.peak = Math.max(this.peak, Math.abs(value));
      sumSquares += value * value;
    }
    if (this.count >= this.nextReport) {
      this.port.postMessage({ type: "level", seconds: this.count / sampleRate,
        level: Math.sqrt(sumSquares / length), peak: this.peak });
      this.nextReport = this.count + sampleRate / 10;
    }
    if (this.count === this.pcm.length) { this.finish(); return false; }
    return true;
  }
}
registerProcessor("sae-voice-recorder", VoiceRecorder);
