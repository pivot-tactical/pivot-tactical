/// <reference types="vite/client" />
import { beforeEach, describe, expect, it } from "vitest";
// The worklet is a plain script loaded by URL, so run its source directly.
import source from "../public/pivot-player-worklet.js?raw";

const FRAME = 320; // 20 ms at 16 kHz

interface Player {
  port: { onmessage: (e: { data: { radioId: string; frame: Float32Array } }) => void };
  process(inputs: unknown[], outputs: Float32Array[][]): boolean;
}

let player: Player;

beforeEach(() => {
  let Processor!: new () => Player;
  class Base { port = {}; }
  new Function("AudioWorkletProcessor", "registerProcessor", source)(
    Base, (_name: string, cls: new () => Player) => { Processor = cls; });
  player = new Processor();
});

const send = (radioId: string, value: number, length = FRAME) =>
  player.port.onmessage({ data: { radioId, frame: new Float32Array(length).fill(value) } });

function play(samples = FRAME): Float32Array {
  const out = new Float32Array(samples);
  player.process([], [[out]]);
  return out;
}

describe("pivot-player worklet", () => {
  it("mixes radios instead of playing them one after another", () => {
    for (let t = 0; t < 100; t++) {
      send("a", 0.25);
      send("b", 0.5);
      expect(play().every((s) => s === 0.75)).toBe(true);
    }
    expect(play().every((s) => s === 0)).toBe(true); // nothing left behind
  });

  it("limits the mix to full scale", () => {
    send("a", 0.9);
    send("b", 0.9);
    expect(play().every((s) => s === 1)).toBe(true);
  });

  it("plays a frame across render quanta, and silence when it runs out", () => {
    send("a", 0.5);
    expect(play(200).every((s) => s === 0.5)).toBe(true);
    const rest = play(200);
    expect(rest.subarray(0, 120).every((s) => s === 0.5)).toBe(true);
    expect(rest.subarray(120).every((s) => s === 0)).toBe(true);
  });

  it("keeps ordinary jitter but catches up after a long stall", () => {
    const samplesLeft = () => {
      let n = 0;
      while (play(FRAME)[0] !== 0) n += FRAME;
      return n;
    };
    for (let i = 0; i < 10; i++) send("a", 0.5); // 200 ms late
    expect(samplesLeft()).toBe(3200);

    for (let i = 0; i < 20; i++) send("a", 0.5); // 400 ms late
    expect(samplesLeft()).toBeLessThanOrEqual(3200);
  });

  it("plays the newest audio after catching up, without touching other radios", () => {
    send("b", 0.125);
    for (let i = 1; i <= 11; i++) send("a", i / 32);
    // Radio a drops back to its last 80 ms (frames 8-11); b is unaffected.
    expect(play()[0]).toBe(8 / 32 + 0.125);
    expect(play()[0]).toBe(9 / 32);
  });
});
