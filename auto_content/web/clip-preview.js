import { createFootagePreview } from "./footage-preview.js";
import { clipFPS } from "./clip-edits.js";

const stillTolerance = .004;
const frameDuration = 1 / clipFPS;
const playbackSeekTolerance = 2 * frameDuration;
const playbackCorrectionLimit = .08;
const edgeTolerance = 2e-6;
const previewWindowStep = 8;

function sameCut(first, second) {
  return first?.file === second.file && first.start === second.start &&
    first.end === second.end && first.source_start === second.source_start;
}

function validCut(cut) {
  return typeof cut?.file === "string" && Boolean(cut.file) &&
    Number.isFinite(cut.start) && Number.isFinite(cut.end) &&
    Number.isFinite(cut.source_start) && cut.start >= 0 &&
    cut.end > cut.start && cut.source_start >= 0;
}

function cutAt(cuts, time) {
  const edgeTime = time + edgeTolerance;
  let first = 0;
  let last = cuts.length;
  while (first < last) {
    const index = (first + last) >> 1;
    if (cuts[index].start <= edgeTime) first = index + 1;
    else last = index;
  }
  const index = first - 1;
  return index >= 0 && edgeTime < cuts[index].end ? index : -1;
}

function sourcePosition(seconds, duration) {
  return Math.max(0, Math.min(seconds, duration == null ? seconds : duration - .5 / clipFPS));
}

function covers(entry, seconds) {
  if (!entry?.url) return false;
  const target = sourcePosition(seconds, entry.duration);
  return entry.sourceStart <= target && target < entry.sourceStart + entry.span;
}

export function createClipPreview({ mount, runJob, onStatus = () => {} }) {
  const footage = createFootagePreview(mount);
  const canvas = document.createElement("canvas");
  canvas.className = "clip-preview-canvas";
  const slots = Array.from({ length: 2 }, () => {
    const video = document.createElement("video");
    video.className = "clip-preview-video";
    video.muted = video.defaultMuted = true;
    video.playsInline = true;
    video.preload = "auto";
    video.hidden = true;
    footage.picture.append(video);
    return { video, cut: null, entry: null, url: null, positioned: false, playing: null, blocked: false };
  });
  mount.hidden = true;
  const proxies = new Map();
  let analysisId = null;
  let generation = 0;
  let cuts = [];
  let time = null;
  let playing = false;
  let playbackRate = 1;
  let visible = null;
  let presented = null;
  let context;
  let projectLook;
  let displayedLook;
  let active = null;
  let preparing = 0;
  let status = "";
  let failed = false;

  function report(message, error = false) {
    if (message === status && error === failed) return;
    status = message;
    failed = error;
    onStatus(message, error);
  }

  function pause(slot) {
    if (!slot.video.paused || slot.playing) slot.video.pause();
    if (slot.video.playbackRate !== 1) slot.video.playbackRate = 1;
  }

  function updateLook() {
    const look = visible?.cut?.footageLook ?? projectLook;
    if (look === displayedLook) return;
    displayedLook = look;
    footage.set(look);
  }

  function show(slot) {
    if (visible === slot) return;
    if (!slot) presented = null;
    mount.hidden = !slot;
    visible = slot;
    updateLook();
  }

  function paint(slot) {
    const { video, cut, url } = slot;
    const { videoWidth, videoHeight } = video;
    if (video.seeking || video.readyState < 2 || !videoWidth || !videoHeight) return false;
    // Decode on source time; sample the displayed picture on the project's frame grid.
    const clock = playing ? Math.floor((time + edgeTolerance) * clipFPS) : time;
    if (presented?.slot === slot && presented.cut === cut && presented.url === url &&
        presented.playing === playing && presented.clock === clock) return true;

    if (canvas.width !== videoWidth) canvas.width = videoWidth;
    if (canvas.height !== videoHeight) canvas.height = videoHeight;
    context ??= canvas.getContext("2d", { alpha: false });
    context.drawImage(video, 0, 0);
    // The Batch Review card captures its own lyric canvas when its player is constructed.
    if (!canvas.parentNode) footage.picture.append(canvas);
    presented = { slot, cut, url, playing, clock };
    return true;
  }

  function prepareProxy(file, seconds, previous = null) {
    let source = proxies.get(file);
    if (!source) {
      source = { duration: null, full: null, windows: new Map(), forceEncode: false };
      proxies.set(file, source);
    }
    if (source.full) return source.full;
    if (previous?.file === file && previous.forceEncode === source.forceEncode && covers(previous, seconds)) {
      return previous;
    }
    const windowStart = Math.floor(sourcePosition(seconds, source.duration) / previewWindowStep) * previewWindowStep;
    const existing = source.windows.get(windowStart);
    const overlapping = source.windows.get(windowStart - previewWindowStep);
    if (!existing?.url && covers(overlapping, seconds)) return overlapping;
    if (existing) return existing;
    // Scrubbing across a long edit should not queue every briefly visible source.
    if (preparing >= slots.length) return null;
    const version = generation;
    const isCurrent = () => generation === version;
    const entry = { file, url: null, error: null, mode: null, seen: false, forceEncode: source.forceEncode, stage: "" };
    source.windows.set(windowStart, entry);
    preparing += 1;
    void (async () => {
      try {
        const request = { analysisId, file, windowStart };
        if (entry.forceEncode) request.forceEncode = true;
        const response = await runJob("/api/clip", request, (stage) => {
          if (!isCurrent()) return;
          entry.stage = /queued/i.test(stage) ? "Preview queued…" : "Preparing shot…";
          if (active?.entry === entry && !active.positioned) report(entry.stage);
        }, isCurrent);
        if (!isCurrent()) return;
        const result = response?.result ?? response;
        const { previewUrl, duration, sourceStart = 0, previewDuration = duration } = result || {};
        if (typeof previewUrl !== "string" || !/^\/clip\/[A-Za-z0-9_-]+$/.test(previewUrl)) {
          throw new Error("The clip preview is unavailable.");
        }
        if (!Number.isFinite(duration) || !Number.isFinite(sourceStart) || !Number.isFinite(previewDuration)
          || duration <= 0 || sourceStart < 0 || sourceStart >= duration || previewDuration <= 0
          || sourceStart + previewDuration > duration + 1 / clipFPS) {
          throw new Error("The clip preview has an invalid source range.");
        }
        entry.duration = source.duration = duration;
        entry.sourceStart = sourceStart;
        entry.span = previewDuration;
        entry.url = new URL(previewUrl, document.baseURI).href;
        entry.mode = result.previewMode;
        if (entry.forceEncode === source.forceEncode && sourceStart === 0 && previewDuration >= duration - .5 / clipFPS) {
          source.full = entry;
        }
      } catch (error) {
        if (!isCurrent()) return;
        entry.error = error.message || "The clip preview could not be prepared.";
      } finally {
        if (isCurrent()) preparing -= 1;
      }
      reconcile();
    })();
    return entry;
  }

  function assign(slot, cut) {
    if (slot.cut === cut) return;
    pause(slot);
    slot.cut = cut;
    slot.positioned = false;
    slot.blocked = false;
    slot.playing = null;
  }

  function play(slot) {
    if (!slot.video.paused || slot.playing || slot.blocked) return;
    const request = {};
    slot.playing = request;
    void slot.video.play().catch((error) => {
      if (slot.playing === request && active === slot && playing && error.name !== "AbortError") {
        // When the browser refuses muted autoplay, keep scrubbing against the master clock.
        slot.blocked = true;
      }
    }).finally(() => {
      if (slot.playing === request) slot.playing = null;
    });
  }

  function synchronize(slot, sourceTime, playNow) {
    const entry = prepareProxy(slot.cut.file, sourceTime, slot.entry);
    slot.entry = entry;
    if (!entry?.url || entry.error) {
      slot.positioned = false;
      pause(slot);
      return entry?.error;
    }
    if (!covers(entry, sourceTime)) {
      slot.positioned = false;
      pause(slot);
      return "The clip preview does not cover this frame.";
    }
    const { video } = slot;
    if (slot.url !== entry.url) {
      pause(slot);
      slot.positioned = false;
      slot.blocked = false;
      slot.url = entry.url;
      video.src = entry.url;
      video.load();
    }
    if (video.error && (!video.currentSrc || video.currentSrc === slot.url)) {
      if ((entry.mode === "copy" || entry.mode === "direct") && !entry.forceEncode && video.error.code !== 1) {
        // Both playback slots share one replacement for this source.
        slot.positioned = false;
        pause(slot);
        const source = proxies.get(slot.cut.file);
        if (!source.forceEncode) {
          source.forceEncode = true;
          source.full = null;
          source.windows.clear();
        }
        slot.entry = prepareProxy(slot.cut.file, sourceTime);
        return null;
      }
      return "The browser could not read this clip preview.";
    }
    if (video.currentSrc !== slot.url) return null;
    if (video.readyState < 1 || !Number.isFinite(video.duration)) return null;

    // A cut may intentionally hold the last available frame when its source is shorter.
    const finalFrame = Math.max(0, Math.min(video.duration, entry.span) - .5 / clipFPS);
    const localTime = sourceTime - entry.sourceStart;
    const target = Math.max(0, Math.min(localTime, finalFrame));
    const running = playNow && localTime < finalFrame;
    if (!running) pause(slot);
    const drift = target - video.currentTime;
    const precise = !running || !slot.positioned || video.paused;
    // The master clock can cross a cut between display frames. Reuse the primed picture at the cut.
    const primedIncoming = running && slot.positioned && video.paused && slot !== visible && !slot.blocked;
    const tolerance = primedIncoming ? frameDuration : !running ? edgeTolerance
      : precise ? stillTolerance : playbackSeekTolerance;
    if (!video.seeking && Math.abs(drift) > tolerance) {
      if (visible !== slot) slot.positioned = false;
      video.currentTime = target;
    }
    if (!video.seeking && video.readyState >= 2) slot.positioned = true;
    if (running && slot.positioned && !video.seeking) {
      // Nudge the decoder toward the song clock within one frame, without seeking for normal jitter.
      const correction = Math.min(1, Math.max(0, (Math.abs(drift) - stillTolerance) / (frameDuration - stillTolerance)));
      video.playbackRate = playbackRate * (1 + Math.sign(drift) * playbackCorrectionLimit * correction);
      play(slot);
    }
    return null;
  }

  function reconcile() {
    const index = analysisId && Number.isFinite(time) ? cutAt(cuts, time) : -1;
    if (index < 0) {
      active = null;
      for (const slot of slots) pause(slot);
      show(null);
      report("");
      return;
    }

    const cut = cuts[index];
    // currentTime can round just below a cut. An incoming shot still starts at its own source in.
    const sourceTime = cut.source_start + Math.max(0, time - cut.start);
    active = slots.find((slot) => slot.cut === cut && (slot !== visible || covers(slot.entry, sourceTime))) ||
      slots.find((slot) => slot !== visible);
    const alternate = slots.find((slot) => slot !== active);
    assign(active, cut);
    const error = synchronize(active, sourceTime, playing);
    const ready = active.positioned && !error && paint(active);
    if (ready) {
      active.entry.seen = true;
      show(active);
    }
    else if (visible === active && error) show(null);
    else if (visible && visible !== active) pause(visible);

    if (playing && ready) {
      const { sourceStart, span, duration } = active.entry;
      const boundary = sourceStart + span;
      if (sourceTime >= boundary - 2 && boundary < Math.min(duration - .5 / clipFPS, cut.source_start + cut.end - cut.start)) {
        prepareProxy(cut.file, boundary);
      }
    }
    const upcoming = cuts[index + 1] ?? null;
    // Keep the last decoded picture until the next slot can take over.
    if (alternate !== visible) {
      assign(alternate, upcoming);
      if (upcoming && active.entry?.url) synchronize(alternate, upcoming.source_start, false);
    }
    if (error) report(error, true);
    else if (ready || active.entry?.seen || (visible && active.entry?.url)) report("");
    else report(active.entry?.url ? "Loading shot…" : active.entry?.stage || "Preparing shot…");
  }

  function reset(analysis) {
    generation += 1;
    analysisId = analysis;
    cuts = [];
    active = null;
    preparing = 0;
    proxies.clear();
    presented = null;
    show(null);
    for (const slot of slots) {
      assign(slot, null);
      if (slot.url) {
        slot.video.removeAttribute("src");
        slot.video.load();
      }
      slot.entry = slot.url = null;
    }
  }

  // The following render supplies the clock relative to this plan.
  function set({ analysisId: nextAnalysis, cuts: nextCuts, framing }) {
    if (analysisId !== nextAnalysis) reset(nextAnalysis);
    cuts = (Array.isArray(nextCuts) ? nextCuts : []).filter(validCut)
      .sort((first, second) => first.start - second.start)
      .map((cut, index) => {
        const current = cuts[index];
        if (!sameCut(current, cut)) return { ...cut };
        // A look edit keeps the decoded picture and its pending seek.
        current.footageLook = cut.footageLook;
        return current;
      });
    canvas.style.objectFit = framing === "fit" ? "contain" : "cover";
    updateLook();
  }

  function setLook(look) {
    projectLook = look;
    updateLook();
  }

  function render(seconds, running, rate = 1) {
    const nextTime = Number.isFinite(seconds) ? seconds : null;
    if (nextTime !== null && time !== null && nextTime < time - edgeTolerance) presented = null;
    time = nextTime;
    footage.render(time);
    playbackRate = rate;
    if (playing && !running) {
      for (const slot of slots) slot.blocked = false;
    }
    playing = Boolean(running);
    reconcile();
  }

  function clear() {
    time = null;
    playing = false;
    reset(null);
    report("");
  }

  function hold() {
    playing = false;
    for (const slot of slots) pause(slot);
  }

  for (const { video } of slots) {
    for (const event of ["loadedmetadata", "loadeddata", "seeked", "error", "ended"]) {
      video.addEventListener(event, reconcile);
    }
  }
  return { set, setLook, render, hold, clear };
}
