import { type SoundName, setSoundPlayer } from "@vortoone/client/lib/sounds";
import { DEFAULT_SOUND_STYLE, isSoundStyle, renderSound, SAMPLE_RATE, type SoundStyle } from "@vortoone/ui/sfx";
import { STORAGE_KEYS, sessionStore, storage } from "./storage";

/**
 * The app's sounds on the web and in the desktop app (ADR 0070): synthesized once per sound, played through
 * Web Audio, low. The choice (a style, or off) belongs to this device, like the theme.
 */
export type SoundChoice = SoundStyle | "off";

const CHANGE_EVENT = "vortoone:sounds";
/** A cue under the conversation, never over it. */
const VOLUME = 0.35;
/** The same sound twice this close is one (a burst of events). */
const REPEAT_MS = 150;
/** How long after the last cue finishes (or unlock with no cue) before suspending the audio device. */
export const IDLE_SUSPEND_MS = 1500;
/** If waking audio takes longer than this, drop the cue (late is worse than none). */
const RESUME_TIMEOUT_MS = 1000;
/** Safety fallback if a buffer source's `onended` is lost across sleep or output route switches. */
const SOURCE_END_GRACE_MS = 500;

interface ActiveSource {
  source: AudioBufferSourceNode;
  timer: ReturnType<typeof setTimeout> | null;
}

export interface SoundEngineOptions {
  idleSuspendMs?: number;
  resumeTimeoutMs?: number;
  sourceEndGraceMs?: number;
  repeatMs?: number;
  now?: () => number;
  createAudioContext?: () => AudioContext | null;
  getWindow?: () => Pick<Window, "addEventListener" | "removeEventListener" | "dispatchEvent"> | undefined;
  getDocument?: () =>
    | Pick<Document, "visibilityState" | "hasFocus" | "addEventListener" | "removeEventListener">
    | undefined;
  readChoice?: () => SoundChoice;
  writeChoice?: (next: SoundChoice) => void;
  setPlayer?: (player: ((name: SoundName) => void) | null) => void;
  markActive?: () => void;
}

const readStoredChoice = (): SoundChoice => {
  const saved = storage.get(STORAGE_KEYS.sounds);
  return saved === "off" || isSoundStyle(saved) ? saved : DEFAULT_SOUND_STYLE;
};

/**
 * Stateful Web Audio cue controller.
 *
 * Keeps Core Audio / OS audio output released whenever no cue is playing:
 * - Never opens an `AudioContext` while sounds are `"off"`.
 * - Closes and discards the `AudioContext` immediately when switched to `"off"`.
 * - Suspends the `AudioContext` once all active cues finish and an idle window elapses
 *   (or right away when the window hides/blurs while idle), then resumes seamlessly on the next cue.
 */
export function createSoundEngine(options: SoundEngineOptions = {}) {
  const idleSuspendMs = options.idleSuspendMs ?? IDLE_SUSPEND_MS;
  const resumeTimeoutMs = options.resumeTimeoutMs ?? RESUME_TIMEOUT_MS;
  const sourceEndGraceMs = options.sourceEndGraceMs ?? SOURCE_END_GRACE_MS;
  const repeatMs = options.repeatMs ?? REPEAT_MS;
  const now = options.now ?? (() => performance.now());
  const createAudioContext =
    options.createAudioContext ?? (() => (typeof AudioContext === "undefined" ? null : new AudioContext()));
  const getWindow = options.getWindow ?? (() => (typeof window === "undefined" ? undefined : window));
  const getDocument = options.getDocument ?? (() => (typeof document === "undefined" ? undefined : document));
  const readChoice = options.readChoice ?? readStoredChoice;
  const writeChoice = options.writeChoice ?? ((next: SoundChoice) => storage.set(STORAGE_KEYS.sounds, next));
  const setPlayer = options.setPlayer ?? setSoundPlayer;
  const markActive = options.markActive ?? (() => {});

  let choice: SoundChoice = readChoice();
  let ctx: AudioContext | null = null;
  let out: GainNode | null = null;
  const buffers = new Map<string, AudioBuffer>();
  const lastPlayed = new Map<SoundName, number>();
  const activeSources = new Set<ActiveSource>();
  const pendingResumeTimers = new Set<ReturnType<typeof setTimeout>>();
  let pendingPlays = 0;
  let unlocked = false;
  let unlockAttempt: Promise<boolean> | null = null;
  let unlockStartedAt = -Infinity;
  let resumePromise: Promise<boolean> | null = null;
  let suspendPromise: Promise<void> | null = null;
  let idleTimer: ReturnType<typeof setTimeout> | null = null;
  let gestureArmed = false;
  let installed = false;
  let generation = 0;

  function clearIdleTimer() {
    if (idleTimer !== null) {
      clearTimeout(idleTimer);
      idleTimer = null;
    }
  }

  function syncGestureListeners() {
    const win = getWindow();
    if (!win) return;
    const shouldArm = installed && choice !== "off" && !unlocked;
    if (shouldArm && !gestureArmed) {
      win.addEventListener("pointerdown", unlock, true);
      win.addEventListener("keydown", unlock, true);
      gestureArmed = true;
    } else if (!shouldArm && gestureArmed) {
      win.removeEventListener("pointerdown", unlock, true);
      win.removeEventListener("keydown", unlock, true);
      gestureArmed = false;
    }
  }

  function ensureContext(): AudioContext | null {
    if (ctx && ctx.state !== "closed") return ctx;
    if (ctx && ctx.state === "closed") {
      ctx = null;
      out = null;
      buffers.clear();
      resumePromise = null;
      suspendPromise = null;
    }
    const created = createAudioContext();
    if (!created) return null;
    ctx = created;
    out = created.createGain();
    out.gain.value = VOLUME;
    out.connect(created.destination);
    return created;
  }

  function buffer(c: AudioContext, style: SoundStyle, name: SoundName) {
    const key = `${style}/${name}`;
    let b = buffers.get(key);
    if (!b) {
      const samples = renderSound(style, name);
      b = c.createBuffer(1, samples.length, SAMPLE_RATE);
      b.getChannelData(0).set(samples);
      buffers.set(key, b);
    }
    return b;
  }

  function suspendIfIdle() {
    clearIdleTimer();
    const c = ctx;
    if (!c || c.state !== "running" || activeSources.size > 0 || pendingPlays > 0 || suspendPromise) return;
    let raw: Promise<void>;
    try {
      raw = Promise.resolve(c.suspend());
    } catch {
      return;
    }
    const p = raw
      .catch(() => {})
      .finally(() => {
        if (suspendPromise === p) suspendPromise = null;
      });
    suspendPromise = p;
  }

  function scheduleIdleSuspend(delayMs = idleSuspendMs) {
    clearIdleTimer();
    if (!ctx || ctx.state !== "running" || activeSources.size > 0 || pendingPlays > 0) return;
    if (delayMs <= 0) {
      suspendIfIdle();
      return;
    }
    idleTimer = setTimeout(() => {
      idleTimer = null;
      suspendIfIdle();
    }, delayMs);
  }

  function releaseContext() {
    generation++;
    clearIdleTimer();
    for (const timer of pendingResumeTimers) clearTimeout(timer);
    pendingResumeTimers.clear();
    pendingPlays = 0;
    unlocked = false;
    unlockAttempt = null;
    unlockStartedAt = -Infinity;
    resumePromise = null;
    suspendPromise = null;
    for (const entry of activeSources) {
      if (entry.timer !== null) clearTimeout(entry.timer);
      entry.source.onended = null;
      try {
        entry.source.stop();
      } catch {
        // Already stopped.
      }
      try {
        entry.source.disconnect();
      } catch {
        // Already disconnected.
      }
    }
    activeSources.clear();
    const prev = ctx;
    ctx = null;
    out = null;
    buffers.clear();
    if (prev && prev.state !== "closed") {
      try {
        void Promise.resolve(prev.close()).catch(() => {});
      } catch {
        // Ignore close errors.
      }
    }
    syncGestureListeners();
  }

  function unlock() {
    if (choice === "off" || unlocked) {
      syncGestureListeners();
      return;
    }
    const c = ensureContext();
    if (!c) return;
    const gen = generation;
    clearIdleTimer();
    unlockStartedAt = now();
    let raw: Promise<void>;
    try {
      raw = Promise.resolve(c.resume());
    } catch {
      return;
    }
    const attempt = raw
      .then(() => {
        if (gen !== generation || ctx !== c || choice === "off") return false;
        if (c.state !== "running") return false;
        unlocked = true;
        syncGestureListeners();
        if (activeSources.size === 0 && pendingPlays === 0) {
          scheduleIdleSuspend();
        }
        return true;
      })
      .catch(() => false);
    unlockAttempt = attempt;
    void attempt.finally(() => {
      if (unlockAttempt === attempt) unlockAttempt = null;
    });
  }

  function resumeContext(c: AudioContext, gen: number): Promise<boolean> {
    clearIdleTimer();
    if (c.state === "running" && !suspendPromise) return Promise.resolve(true);
    if (resumePromise) return resumePromise;
    const run = (async () => {
      if (suspendPromise) {
        await suspendPromise.catch(() => {});
      }
      if (gen !== generation || ctx !== c || soundChoice() === "off" || c.state === "closed") {
        return false;
      }
      if (c.state !== "running") {
        await c.resume();
      }
      if (gen !== generation || ctx !== c || soundChoice() === "off") {
        return false;
      }
      const running = c.state === "running";
      if (running) {
        unlocked = true;
        syncGestureListeners();
        if (activeSources.size === 0 && pendingPlays === 0) {
          scheduleIdleSuspend();
        }
      } else {
        unlocked = false;
        syncGestureListeners();
      }
      return running;
    })()
      .catch(() => {
        if (gen === generation && ctx === c && c.state !== "running") {
          unlocked = false;
          syncGestureListeners();
        }
        return false;
      })
      .finally(() => {
        if (resumePromise === run) resumePromise = null;
      });
    resumePromise = run;
    return run;
  }

  function startBuffer(c: AudioContext, outNode: GainNode, style: SoundStyle, name: SoundName) {
    const buf = buffer(c, style, name);
    const source = c.createBufferSource();
    source.buffer = buf;
    source.connect(outNode);
    const entry: ActiveSource = { source, timer: null };
    const finish = () => {
      if (!activeSources.delete(entry)) return;
      if (entry.timer !== null) {
        clearTimeout(entry.timer);
        entry.timer = null;
      }
      source.onended = null;
      try {
        source.disconnect();
      } catch {
        // Already disconnected.
      }
      if (activeSources.size === 0 && pendingPlays === 0 && ctx === c) {
        scheduleIdleSuspend();
      }
    };
    source.onended = finish;
    const durationMs = Number.isFinite(buf.duration) && buf.duration > 0 ? Math.ceil(buf.duration * 1000) : 2000;
    entry.timer = setTimeout(finish, durationMs + sourceEndGraceMs);
    activeSources.add(entry);
    clearIdleTimer();
    try {
      source.start();
    } catch {
      finish();
    }
  }

  function play(name: SoundName) {
    if (choice === "off") return;
    const ts = now();
    if (ts - (lastPlayed.get(name) ?? -Infinity) < repeatMs) return;

    const activeUnlock =
      unlockAttempt !== null && ts - unlockStartedAt < resumeTimeoutMs ? unlockAttempt : null;
    if (!unlocked && !activeUnlock) return;

    const c = ensureContext();
    const outNode = out;
    if (!c || !outNode) return;

    if (c.state === "running" && !suspendPromise) {
      lastPlayed.set(name, ts);
      clearIdleTimer();
      startBuffer(c, outNode, choice, name);
      return;
    }

    lastPlayed.set(name, ts);
    clearIdleTimer();
    const gen = generation;
    pendingPlays++;

    const waitForReady = activeUnlock ?? resumeContext(c, gen);
    let settled = false;
    let timeoutId: ReturnType<typeof setTimeout> | null = setTimeout(() => {
      if (timeoutId !== null) pendingResumeTimers.delete(timeoutId);
      if (settled) return;
      settled = true;
      timeoutId = null;
      if (gen !== generation) return;
      pendingPlays = Math.max(0, pendingPlays - 1);
      if (ctx === c && c.state === "running" && activeSources.size === 0 && pendingPlays === 0) {
        scheduleIdleSuspend();
      }
    }, resumeTimeoutMs);
    pendingResumeTimers.add(timeoutId);

    void waitForReady.then((ready) => {
      if (settled) return;
      settled = true;
      if (timeoutId !== null) {
        clearTimeout(timeoutId);
        pendingResumeTimers.delete(timeoutId);
        timeoutId = null;
      }
      try {
        const current = soundChoice();
        if (!ready || gen !== generation || ctx !== c || !out || current === "off" || c.state !== "running") {
          return;
        }
        if (now() - ts > resumeTimeoutMs) return;
        startBuffer(c, out, current, name);
      } finally {
        if (gen === generation) {
          pendingPlays = Math.max(0, pendingPlays - 1);
          if (ctx === c && c.state === "running" && activeSources.size === 0 && pendingPlays === 0) {
            scheduleIdleSuspend();
          }
        }
      }
    });
  }

  const onVisibilityChange = () => {
    markActive();
    if (getDocument()?.visibilityState === "hidden") suspendIfIdle();
  };
  const onFocus = () => {
    markActive();
  };
  const onBlur = () => {
    suspendIfIdle();
  };
  const onPageHide = () => {
    suspendIfIdle();
  };
  const onStorage = (event: Event) => {
    const storageEvent = event as StorageEvent;
    if (storageEvent.key !== null && storageEvent.key !== STORAGE_KEYS.sounds) return;
    const next = readChoice();
    if (next === choice) return;
    choice = next;
    if (choice === "off") releaseContext();
    else syncGestureListeners();
    getWindow()?.dispatchEvent(new Event(CHANGE_EVENT));
  };

  function install() {
    if (installed) return;
    installed = true;
    setPlayer(play);
    markActive();
    const doc = getDocument();
    const win = getWindow();
    doc?.addEventListener("visibilitychange", onVisibilityChange);
    win?.addEventListener("focus", onFocus);
    win?.addEventListener("blur", onBlur);
    win?.addEventListener("pagehide", onPageHide);
    win?.addEventListener("storage", onStorage);
    syncGestureListeners();
  }

  function dispose() {
    if (!installed) {
      releaseContext();
      return;
    }
    installed = false;
    const doc = getDocument();
    const win = getWindow();
    doc?.removeEventListener("visibilitychange", onVisibilityChange);
    win?.removeEventListener("focus", onFocus);
    win?.removeEventListener("blur", onBlur);
    win?.removeEventListener("pagehide", onPageHide);
    win?.removeEventListener("storage", onStorage);
    releaseContext();
    setPlayer(null);
  }

  function soundChoice(): SoundChoice {
    return choice;
  }

  function onSoundChoiceChange(cb: () => void) {
    const win = getWindow();
    win?.addEventListener(CHANGE_EVENT, cb);
    return () => win?.removeEventListener(CHANGE_EVENT, cb);
  }

  function setSoundChoice(next: SoundChoice) {
    choice = next;
    writeChoice(next);
    getWindow()?.dispatchEvent(new Event(CHANGE_EVENT));
    if (next === "off") {
      releaseContext();
      return;
    }
    syncGestureListeners();
    if (!unlocked) unlock();
    play("mention");
  }

  return {
    soundChoice,
    onSoundChoiceChange,
    setSoundChoice,
    install,
    dispose,
    play,
  };
}

/**
 * The tab that had the person last: with the app open in several tabs, only that one plays what arrives while
 * hidden (each tab gets the same events).
 */
const TAB_ID = sessionStore.get(STORAGE_KEYS.soundTab) ?? Math.random().toString(36).slice(2);
sessionStore.set(STORAGE_KEYS.soundTab, TAB_ID);
const markActive = () => {
  if (typeof document !== "undefined" && document.visibilityState === "visible") {
    storage.set(STORAGE_KEYS.soundTab, TAB_ID);
  }
};

const defaultEngine = createSoundEngine({ markActive });

export const soundChoice = () => defaultEngine.soundChoice();
export const onSoundChoiceChange = (cb: () => void) => defaultEngine.onSoundChoiceChange(cb);
/** Saves the choice and lets the person hear the new style. */
export function setSoundChoice(next: SoundChoice) {
  defaultEngine.setSoundChoice(next);
}

/** Whether a notification's sound is this tab's to play, and with the window behind others (`background`). */
export function notificationAudience(): { mine: boolean; background: boolean } {
  const background = document.visibilityState !== "visible" || !document.hasFocus();
  return { mine: document.visibilityState === "visible" || storage.get(STORAGE_KEYS.soundTab) === TAB_ID, background };
}

/** Once at start: the player for the shared code, and audio switched on by the person's first gesture. */
export function installSounds() {
  defaultEngine.install();
}
