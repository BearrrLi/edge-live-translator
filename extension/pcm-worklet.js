class PcmTapProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const opts = (options && options.processorOptions) || {};
    this.frameSize = Math.max(256, opts.chunkFrames | 0 || 4096);
    this.buffer = new Int16Array(this.frameSize);
    this.filled = 0;
  }

  process(inputs) {
    const input = inputs[0];
    const channel = input && input[0];
    if (channel && channel.length) {
      for (let i = 0; i < channel.length; i += 1) {
        let sample = channel[i];
        if (sample > 1) sample = 1;
        else if (sample < -1) sample = -1;
        this.buffer[this.filled++] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
        if (this.filled >= this.frameSize) {
          const out = this.buffer;
          this.port.postMessage(out, [out.buffer]);
          this.buffer = new Int16Array(this.frameSize);
          this.filled = 0;
        }
      }
    }
    // No output is written: the node only taps audio; its output is silent.
    return true;
  }
}

registerProcessor("pcm-tap", PcmTapProcessor);
