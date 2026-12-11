import { test } from "node:test";
import assert from "node:assert/strict";
import { wavBody } from "../app/voice.mjs";

test("WAV uses standard 16 kHz, mono, signed little-endian PCM", () => {
  const file = Buffer.from(wavBody(Int16Array.from([-32768, -1, 0, 32767])));
  assert.equal(file.toString("ascii", 0, 4), "RIFF");
  assert.equal(file.readUInt32LE(4), file.length - 8);
  assert.equal(file.toString("ascii", 8, 16), "WAVEfmt ");
  assert.deepEqual([file.readUInt16LE(20), file.readUInt16LE(22), file.readUInt32LE(24),
    file.readUInt32LE(28), file.readUInt16LE(32), file.readUInt16LE(34)], [1, 1, 16000, 32000, 2, 16]);
  assert.equal(file.readUInt32LE(40), 8);
  assert.deepEqual(Array.from({ length: 4 }, (_, i) => file.readInt16LE(44 + 2 * i)), [-32768, -1, 0, 32767]);
});

test("worklet flushes a manual stop and caps continuous capture at exactly 60 seconds", async () => {
  let Processor;
  const messages = [];
  globalThis.sampleRate = 16000;
  globalThis.AudioWorkletProcessor = class {
    constructor() { this.port = { postMessage: data => messages.push(data) }; }
  };
  globalThis.registerProcessor = (_, proc) => { Processor = proc; };
  try {
    await import("../app/voice-worklet.mjs");
    const manual = new Processor();
    manual.process([[Float32Array.from([-2, 0.5, 2])]]);
    manual.port.onmessage({ data: "finish" });
    assert.deepEqual([...messages.at(-1).samples], [-32768, 16384, 32767]);
    assert.equal(manual.process([]), false);
    const full = new Processor(), block = new Float32Array(256).fill(0.125);
    for (let i = 0; i < 3750; i++) full.process([[block]]);
    assert.equal(messages.at(-1).type, "complete");
    assert.equal(messages.at(-1).samples.length, 960000);
    assert.equal(full.process([[block]]), false);
  } finally {
    delete globalThis.registerProcessor;
    delete globalThis.AudioWorkletProcessor;
    delete globalThis.sampleRate;
  }
});
