import assert from "node:assert/strict";
import test from "node:test";
import { createSoundEngine, type SoundChoice } from "../apps/web/src/lib/sounds";
import { STORAGE_KEYS } from "../apps/web/src/lib/storage";

interface FakeSource {
  buffer: AudioBuffer | null;
  onended: (() => void) | null;
  started: boolean;
  stopped: boolean;
  disconnected: boolean;
  connect: () => void;
  disconnect: () => void;
  start: () => void;
  stop: () => void;
  finish: () => void;
}

class FakeAudioContext {
  state: AudioContextState = "suspended";
  destination = {} as AudioDestinationNode;
  resumeCalls = 0;
  suspendCalls = 0;
  closeCalls = 0;
  sources: FakeSource[] = [];
  nextResume: (() => Promise<void>) | null = null;
  nextSuspend: (() => Promise<void>) | null = null;

  createGain(): GainNode {
    return {
      gain: { value: 1 },
      connect() {},
    } as unknown as GainNode;
  }

  createBuffer(channels: number, length: number, sampleRate: number): AudioBuffer {
    const data = new Float32Array(length);
    return {
      numberOfChannels: channels,
      length,
      sampleRate,
      duration: length / sampleRate,
      getChannelData: () => data,
    } as unknown as AudioBuffer;
  }

  createBufferSource(): AudioBufferSourceNode {
    const source: FakeSource = {
      buffer: null,
      onended: null,
      started: false,
      stopped: false,
      disconnected: false,
      connect() {},
      disconnect() {
        source.disconnected = true;
      },
      start() {
        source.started = true;
      },
      stop() {
        source.stopped = true;
      },
      finish() {
        source.onended?.();
      },
    };
    this.sources.push(source);
    return source as unknown as AudioBufferSourceNode;
  }

  resume(): Promise<void> {
    this.resumeCalls++;
    if (this.nextResume) {
      const fn = this.nextResume;
      this.nextResume = null;
      return fn();
    }
    this.state = "running";
    return Promise.resolve();
  }

  suspend(): Promise<void> {
    this.suspendCalls++;
    if (this.nextSuspend) {
      const fn = this.nextSuspend;
      this.nextSuspend = null;
      return fn();
    }
    this.state = "suspended";
    return Promise.resolve();
  }

  close(): Promise<void> {
    this.closeCalls++;
    this.state = "closed";
    return Promise.resolve();
  }
}

function makeHarness(initialChoice: SoundChoice, overrides: { idleSuspendMs?: number; resumeTimeoutMs?: number; sourceEndGraceMs?: number } = {}) {
  const win = new EventTarget();
  const docTarget = new EventTarget();
  let visibilityState: DocumentVisibilityState = "visible";
  let focused = true;
  const doc = Object.assign(docTarget, {
    hasFocus: () => focused,
  }) as EventTarget & { visibilityState: DocumentVisibilityState; hasFocus: () => boolean };
  Object.defineProperty(doc, "visibilityState", {
    configurable: true,
    get: () => visibilityState,
  });

  let stored: SoundChoice = initialChoice;
  const contexts: FakeAudioContext[] = [];
  let clock = 1000;
  let registeredPlayer: ((name: "send" | "reply" | "done" | "attention" | "approved" | "error" | "stop" | "mention") => void) | null =
    null;

  const engine = createSoundEngine({
    idleSuspendMs: overrides.idleSuspendMs ?? 40,
    resumeTimeoutMs: overrides.resumeTimeoutMs ?? 60,
    sourceEndGraceMs: overrides.sourceEndGraceMs ?? 30,
    repeatMs: 50,
    now: () => clock,
    createAudioContext: () => {
      const ctx = new FakeAudioContext();
      contexts.push(ctx);
      return ctx as unknown as AudioContext;
    },
    getWindow: () => win as unknown as Window,
    getDocument: () => doc as unknown as Document,
    readChoice: () => stored,
    writeChoice: (next) => {
      stored = next;
    },
    setPlayer: (next) => {
      registeredPlayer = next;
    },
  });

  return {
    win,
    doc,
    contexts,
    engine,
    get player() {
      return registeredPlayer;
    },
    get stored() {
      return stored;
    },
    set stored(next: SoundChoice) {
      stored = next;
    },
    setVisibility(next: DocumentVisibilityState) {
      visibilityState = next;
      doc.dispatchEvent(new Event("visibilitychange"));
    },
    setFocused(next: boolean) {
      focused = next;
    },
    advanceClock(ms: number) {
      clock += ms;
    },
  };
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

test("when sounds are off, first click and keydown never create an AudioContext", async (t) => {
  const h = makeHarness("off");
  h.engine.install();
  t.after(() => h.engine.dispose());

  h.win.dispatchEvent(new Event("pointerdown"));
  h.win.dispatchEvent(new Event("keydown"));
  h.player?.("mention");
  await sleep(20);

  assert.equal(h.contexts.length, 0);
});

test("first gesture with sounds on unlocks and suspends once idle, or right away on blur/hide", async (t) => {
  const h = makeHarness("tactile", { idleSuspendMs: 40 });
  h.engine.install();
  t.after(() => h.engine.dispose());

  // Gesture with no sound played: unlocks then suspends after idle window.
  h.win.dispatchEvent(new Event("pointerdown"));
  await sleep(5);
  assert.equal(h.contexts.length, 1);
  const ctx = h.contexts[0]!;
  assert.equal(ctx.state, "running");

  await sleep(60);
  assert.equal(ctx.state, "suspended");
  assert.equal(ctx.suspendCalls, 1);

  // Next cue wakes audio, and blurring after it finishes suspends immediately without waiting the full idle window.
  h.advanceClock(200);
  h.player?.("send");
  await sleep(10);
  assert.equal(ctx.state, "running");
  assert.equal(ctx.sources.length, 1);
  ctx.sources[0]!.finish();
  assert.equal(ctx.state, "running");

  h.win.dispatchEvent(new Event("blur"));
  await sleep(5);
  assert.equal(ctx.state, "suspended");
  assert.equal(ctx.suspendCalls, 2);
});

test("consecutive cues play completely before suspending, then resume cleanly on the next cue", async (t) => {
  const h = makeHarness("tactile", { idleSuspendMs: 50 });
  h.engine.install();
  t.after(() => h.engine.dispose());

  h.win.dispatchEvent(new Event("pointerdown"));
  await sleep(5);
  const ctx = h.contexts[0]!;

  h.player?.("send");
  h.advanceClock(10);
  h.player?.("reply");
  assert.equal(ctx.sources.length, 2);
  assert.equal(ctx.sources[0]!.started, true);
  assert.equal(ctx.sources[1]!.started, true);

  // First cue ends while second is still playing: must stay running.
  ctx.sources[0]!.finish();
  await sleep(70);
  assert.equal(ctx.state, "running");
  assert.equal(ctx.suspendCalls, 0);

  // Second cue ends: stays running briefly for bursts, then suspends after idle window.
  ctx.sources[1]!.finish();
  await sleep(15);
  assert.equal(ctx.state, "running");

  await sleep(60);
  assert.equal(ctx.state, "suspended");
  assert.equal(ctx.suspendCalls, 1);

  // Later cue (e.g. in background) resumes without a new user gesture, plays, and suspends again.
  h.advanceClock(200);
  h.player?.("attention");
  await sleep(15);
  assert.equal(ctx.state, "running");
  assert.equal(ctx.sources.length, 3);
  assert.equal(ctx.sources[2]!.started, true);

  ctx.sources[2]!.finish();
  await sleep(70);
  assert.equal(ctx.state, "suspended");
  assert.equal(ctx.suspendCalls, 2);
});

test("a cue arriving while suspend() is in flight waits for suspend to finish and then resumes", async (t) => {
  const h = makeHarness("sky", { idleSuspendMs: 25 });
  h.engine.install();
  t.after(() => h.engine.dispose());

  h.win.dispatchEvent(new Event("pointerdown"));
  await sleep(5);
  const ctx = h.contexts[0]!;

  let releaseSuspend!: () => void;
  ctx.nextSuspend = () =>
    new Promise<void>((resolve) => {
      releaseSuspend = () => {
        ctx.state = "suspended";
        resolve();
      };
    });

  // Trigger suspend via visibility hidden.
  h.setVisibility("hidden");
  assert.equal(ctx.suspendCalls, 1);

  // While suspend() is still pending, a background notification arrives.
  h.advanceClock(200);
  h.player?.("done");
  await sleep(5);
  assert.equal(ctx.sources.length, 0, "must not start source before in-flight suspend settles");

  // Once suspend completes, play resumes and starts the cue.
  releaseSuspend();
  await sleep(15);
  assert.equal(ctx.state, "running");
  assert.equal(ctx.sources.length, 1);
  assert.equal(ctx.sources[0]!.started, true);

  ctx.sources[0]!.finish();
  await sleep(45);
  assert.equal(ctx.state, "suspended");
});

test("switching to off closes the AudioContext immediately and prevents future gesture unlock until re-enabled", async (t) => {
  const h = makeHarness("tactile", { idleSuspendMs: 50 });
  h.engine.install();
  t.after(() => h.engine.dispose());

  h.win.dispatchEvent(new Event("pointerdown"));
  await sleep(5);
  const first = h.contexts[0]!;
  h.player?.("mention");
  assert.equal(first.sources.length, 1);

  // Switch to off mid-cue: stops active source and closes context immediately.
  h.engine.setSoundChoice("off");
  assert.equal(first.sources[0]!.stopped, true);
  assert.equal(first.closeCalls, 1);
  assert.equal(first.state, "closed");

  // Subsequent gestures while off must not create a new AudioContext.
  h.win.dispatchEvent(new Event("pointerdown"));
  h.win.dispatchEvent(new Event("keydown"));
  await sleep(15);
  assert.equal(h.contexts.length, 1);

  // Switching back to an active style creates a fresh context, previews mention, and suspends after idle.
  h.advanceClock(200);
  h.engine.setSoundChoice("pixel");
  await sleep(15);
  assert.equal(h.contexts.length, 2);
  const second = h.contexts[1]!;
  assert.equal(second.state, "running");
  assert.equal(second.sources.length, 1);
  assert.equal(second.sources[0]!.started, true);

  second.sources[0]!.finish();
  await sleep(70);
  assert.equal(second.state, "suspended");
});

test("cross-tab storage event switching sounds to off closes the AudioContext", async (t) => {
  const h = makeHarness("tactile", { idleSuspendMs: 200 });
  h.engine.install();
  t.after(() => h.engine.dispose());

  h.win.dispatchEvent(new Event("pointerdown"));
  await sleep(5);
  const ctx = h.contexts[0]!;
  assert.equal(ctx.state, "running");

  h.stored = "off";
  const ev = new Event("storage");
  Object.defineProperty(ev, "key", { value: STORAGE_KEYS.sounds });
  h.win.dispatchEvent(ev);

  assert.equal(h.engine.soundChoice(), "off");
  assert.equal(ctx.closeCalls, 1);
  assert.equal(ctx.state, "closed");
});

test("missed onended still releases the AudioContext via fallback duration timer", async (t) => {
  const h = makeHarness("tactile", { idleSuspendMs: 30, sourceEndGraceMs: 20 });
  h.engine.install();
  t.after(() => h.engine.dispose());

  h.win.dispatchEvent(new Event("pointerdown"));
  await sleep(5);
  const ctx = h.contexts[0]!;
  // Make the synthesized buffer report a tiny duration so the fallback test stays fast.
  const origCreateBuffer = ctx.createBuffer.bind(ctx);
  ctx.createBuffer = (channels, length, sampleRate) => {
    const buf = origCreateBuffer(channels, length, sampleRate);
    return { ...buf, duration: 0.02 } as AudioBuffer;
  };

  h.player?.("send");
  assert.equal(ctx.sources.length, 1);
  // Deliberately never fire source.finish() (simulating dropped onended across sleep / output change).
  await sleep(100);
  assert.equal(ctx.state, "suspended");
  assert.equal(ctx.suspendCalls, 1);
});

test("a hung resume drops stale cues after timeout and a later real gesture still unlocks cleanly", async (t) => {
  const win = new EventTarget();
  const doc = Object.assign(new EventTarget(), {
    visibilityState: "visible" as DocumentVisibilityState,
    hasFocus: () => true,
  });
  const contexts: FakeAudioContext[] = [];
  let releaseHung!: () => void;
  let clock = 1000;
  const engine = createSoundEngine({
    idleSuspendMs: 30,
    resumeTimeoutMs: 40,
    repeatMs: 50,
    now: () => clock,
    createAudioContext: () => {
      const c = new FakeAudioContext();
      c.nextResume = () =>
        new Promise<void>((resolve) => {
          releaseHung = () => {
            c.state = "running";
            resolve();
          };
        });
      contexts.push(c);
      return c as unknown as AudioContext;
    },
    getWindow: () => win as unknown as Window,
    getDocument: () => doc as unknown as Document,
    readChoice: () => "tactile",
    writeChoice: () => {},
    setPlayer: () => {},
  });
  engine.install();
  t.after(() => engine.dispose());

  // Non-activating key starts a hung resume; cue requested during it times out without playing late.
  win.dispatchEvent(new Event("keydown"));
  engine.play("attention");
  await sleep(60);
  clock += 60;
  assert.equal(contexts.length, 1);
  assert.equal(contexts[0]!.sources.length, 0);

  // Even when the hung resume eventually resolves late, the stale cue is NOT played and idle suspend still runs.
  releaseHung();
  await sleep(50);
  assert.equal(contexts[0]!.sources.length, 0);
  assert.equal(contexts[0]!.state, "suspended");

  // Also verify a subsequent real click unlocks even while a prior non-activating resume is still pending.
  const win2 = new EventTarget();
  const contexts2: FakeAudioContext[] = [];
  const engine2 = createSoundEngine({
    idleSuspendMs: 30,
    resumeTimeoutMs: 40,
    repeatMs: 50,
    now: () => clock,
    createAudioContext: () => {
      const c = new FakeAudioContext();
      // First resume hangs forever; second resume (on real click) succeeds immediately.
      c.nextResume = () => new Promise<void>(() => {});
      contexts2.push(c);
      return c as unknown as AudioContext;
    },
    getWindow: () => win2 as unknown as Window,
    getDocument: () => doc as unknown as Document,
    readChoice: () => "tactile",
    writeChoice: () => {},
    setPlayer: () => {},
  });
  engine2.install();
  t.after(() => engine2.dispose());

  win2.dispatchEvent(new Event("keydown"));
  assert.equal(contexts2[0]!.resumeCalls, 1);
  assert.equal(contexts2[0]!.state, "suspended");

  win2.dispatchEvent(new Event("pointerdown"));
  await sleep(10);
  assert.equal(contexts2[0]!.resumeCalls, 2);
  assert.equal(contexts2[0]!.state, "running");

  await sleep(50);
  assert.equal(contexts2[0]!.state, "suspended");
});

test("recovers cleanly if the AudioContext was unexpectedly closed by the system", async (t) => {
  const h = makeHarness("tactile", { idleSuspendMs: 40 });
  h.engine.install();
  t.after(() => h.engine.dispose());

  h.win.dispatchEvent(new Event("pointerdown"));
  await sleep(5);
  const first = h.contexts[0]!;
  assert.equal(first.state, "running");

  // Simulate WebKit GPU process restart closing the AudioContext underneath us.
  first.state = "closed";

  h.advanceClock(200);
  h.player?.("done");
  await sleep(15);
  assert.equal(h.contexts.length, 2);
  const second = h.contexts[1]!;
  assert.equal(second.state, "running");
  assert.equal(second.sources.length, 1);
  assert.equal(second.sources[0]!.started, true);

  second.sources[0]!.finish();
  await sleep(60);
  assert.equal(second.state, "suspended");
});
