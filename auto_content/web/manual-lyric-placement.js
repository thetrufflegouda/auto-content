import { clipFPS } from "./clip-edits.js";

const minimumSpan = 1 / clipFPS;
const tolerance = 1e-7;

export function createManualLyricPlacement({
  getRange, getTime, getInputTime = getTime, getBeats = () => [], play, pause, setDrawMode, insert,
  onError = () => {}, onRecordingChange = () => {}, onRecordMarkers = () => {},
}) {
  const source = document.getElementById("lyrics-text");
  const draw = document.getElementById("draw-lyric-lines");
  const recordStart = document.getElementById("record-lyric-start");
  const record = document.getElementById("record-lyric-placement");
  const mark = document.getElementById("mark-lyric-word");
  const done = document.getElementById("done-lyric-placement");
  const stop = document.getElementById("cancel-lyric-placement");
  const status = document.getElementById("manual-lyrics-status");
  let canPlace = false;
  let placement = null;
  let feedback = "";
  let hasError = false;

  const isRecording = () => placement?.mode === "record";
  const lines = () => source.value.split(/\r\n?|\n/).map((line) => line.trim()).filter(Boolean);

  function showMarkers(take) {
    const markers = take.marks.map(({ text, start }) => ({ text, start }));
    if (take.pending) markers.push({ text: take.words[take.index], start: take.pending.start });
    onRecordMarkers(markers);
  }

  function canFinishRecording(take) {
    return Boolean(take.pending || take.marks.length);
  }

  function render() {
    const drawing = placement?.mode === "draw";
    const recording = isRecording();
    const available = canPlace && !placement && Boolean(source.value.trim());
    draw.disabled = record.disabled = !available;
    recordStart.disabled = !canPlace || Boolean(placement);
    draw.setAttribute("aria-pressed", String(drawing));
    record.setAttribute("aria-pressed", String(recording));
    source.readOnly = Boolean(placement);
    mark.hidden = !recording || placement.index === placement.words.length;
    const time = recording ? (placement.starting ? placement.preRoll : getTime()) : null;
    done.hidden = !recording;
    done.disabled = !recording || !canFinishRecording(placement);
    stop.hidden = !placement;
    renderCue(time);
  }

  function renderCue(time) {
    let cue = "";
    if (placement) {
      const next = placement.index;
      if (placement.mode === "draw") {
        cue = "Draw line " + (next + 1) + " of " + placement.lines.length + " · " + placement.lines[next];
      } else {
        const remaining = Math.ceil(placement.start - time - tolerance);
        const text = placement.words[next];
        if (!text) cue = "All words marked. Click Done to finish placement.";
        else if (remaining > 0) cue = "Pre-roll " + remaining + " s · " + text;
        else if (placement.pending) cue = "Recording word · " + text;
        else cue = "Press T for word " + (next + 1) + " of " + placement.words.length + " · " + text;
      }
    }
    const announcement = [cue, feedback].filter(Boolean).join(" ");
    if (status.textContent !== announcement) status.textContent = announcement;
    status.hidden = !announcement;
    status.classList.toggle("error", hasError);
  }

  function showFeedback(text, error = false) {
    feedback = text;
    hasError = error;
    render();
  }

  function fail(error) {
    showFeedback(error.message, true);
    onError(error);
    return false;
  }

  function finish(text = "") {
    const previous = placement;
    if (!previous) return;
    placement = null;
    if (previous.mode === "draw") {
      setDrawMode(false);
    } else {
      pause();
      onRecordMarkers([]);
      onRecordingChange(false);
    }
    showFeedback(text);
  }

  function cancel() {
    finish("Placement canceled.");
  }

  function setContext(available) {
    canPlace = available;
    if (!canPlace && placement) cancel();
    else {
      currentPlacement();
      render();
    }
  }

  async function start(mode) {
    if (!canPlace || placement) return;
    const range = getRange();
    const pasted = lines();
    if (!range?.placed || !pasted.length) return;
    const fromPlayhead = mode === "record" && recordStart.value === "playhead";
    const startTime = fromPlayhead ? getTime() : range.start;
    if (fromPlayhead && (!Number.isFinite(startTime) || startTime < range.start || startTime >= range.end)) {
      fail(new Error("Move the playhead to In or later, before Out, to start recording there."));
      return;
    }
    const take = { mode, lines: pasted, rangeStart: range.start, start: startTime, end: range.end, index: 0 };
    if (mode === "record") Object.assign(take, {
      words: pasted.flatMap((line) => line.split(/\s+/u)),
      marks: [], pending: null, preRoll: Math.max(0, startTime - 3), starting: true,
    });
    placement = take;
    showFeedback("");
    if (mode === "draw") {
      setDrawMode(true);
      stop.focus({ preventScroll: true });
      return;
    }
    onRecordingChange(true);
    mark.focus({ preventScroll: true });
    try {
      await play(take.preRoll);
      if (placement === take) {
        take.starting = false;
        transportChanged();
      }
    } catch (error) {
      if (placement === take) {
        finish();
        fail(error);
      }
    }
  }

  function currentPlacement() {
    if (!placement) return null;
    const range = getRange();
    if (range?.placed && range.start === placement.rangeStart && range.end === placement.end) return placement;
    cancel();
    return null;
  }

  function drawSpan(start, end) {
    const drawing = currentPlacement();
    if (drawing?.mode !== "draw") return false;
    try {
      insert([{ text: drawing.lines[drawing.index], start, end }]);
    } catch (error) {
      return fail(error);
    }
    drawing.index += 1;
    if (drawing.index === drawing.lines.length) finish("Placed " + drawing.lines.length + (drawing.index === 1 ? " line." : " lines."));
    else showFeedback("");
    return true;
  }

  function startWord(input, event) {
    const take = currentPlacement();
    if (take?.mode !== "record" || take.starting || take.pending || take.index === take.words.length) return false;
    const time = getInputTime(event);
    if (!Number.isFinite(time) || time < take.start - tolerance) return false;
    if (time >= take.end - tolerance) {
      transportChanged();
      return false;
    }
    const previous = take.marks.at(-1);
    if (previous && time < previous.end - tolerance) {
      return fail(new Error("Move forward from the previous mark before marking again."));
    }
    if (take.end - time < minimumSpan - tolerance) {
      return fail(new Error("Leave space before Out for the next word."));
    }
    take.pending = { start: Math.max(take.start, previous?.end ?? take.start, time), input };
    showMarkers(take);
    showFeedback("");
    return true;
  }

  function releaseWord(take, time) {
    if (!take.pending) return;
    const { start } = take.pending;
    const end = Math.min(take.end, Math.max(start + minimumSpan, Number.isFinite(time) ? time : start));
    take.marks.push({ text: take.words[take.index], start, end });
    take.index += 1;
    take.pending = null;
    showFeedback("");
  }

  function endRecording(take, endTime = take.end) {
    releaseWord(take, endTime);
    finish();
    if (!take.marks.length) {
      fail(new Error("Reached Out before you marked a word."));
      return;
    }
    try {
      const recordingBeats = getBeats().filter((beat) => beat >= take.start);
      insert(take.marks, { recordingBeats });
      const total = take.words.length;
      showFeedback(take.index < total ? "Placed " + take.index + " of " + total + " words."
        : "Placed " + total + (total === 1 ? " word." : " words."));
    } catch (error) {
      fail(error);
    }
  }

  function transportChanged({ reachedOut = false } = {}) {
    const take = currentPlacement();
    if (take?.mode !== "record" || take.starting) return;
    const time = getTime();
    if (!reachedOut && (!Number.isFinite(time) || time < take.end - tolerance)) {
      renderCue(time);
      return;
    }
    endRecording(take);
  }

  source.addEventListener("input", () => {
    showFeedback("");
  });
  draw.addEventListener("click", () => void start("draw"));
  recordStart.addEventListener("change", () => showFeedback(""));
  record.addEventListener("click", () => void start("record"));
  mark.addEventListener("pointerdown", (event) => {
    if (event.isPrimary && event.button === 0 && startWord(event.pointerId, event)) mark.setPointerCapture(event.pointerId);
  });
  for (const eventName of ["pointerup", "pointercancel", "lostpointercapture"]) {
    mark.addEventListener(eventName, (event) => {
      if (isRecording() && placement.pending?.input === event.pointerId) releaseWord(placement, getInputTime(event));
    });
  }
  mark.addEventListener("click", (event) => {
    // Keyboard and accessibility actions still place a one-frame word.
    if (event.detail === 0 && startWord("button", event)) releaseWord(placement, getInputTime(event));
  });
  done.addEventListener("click", (event) => {
    const take = currentPlacement();
    const time = getInputTime(event);
    if (take?.mode !== "record" || !canFinishRecording(take)) return;
    endRecording(take, time);
    record.focus({ preventScroll: true });
  });
  stop.addEventListener("click", cancel);
  document.addEventListener("keydown", (event) => {
    if (!placement || event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey
      || event.metaKey || document.querySelector("dialog[open]")) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      cancel();
    } else if (isRecording() && event.key.toLowerCase() === "t" &&
      !event.target?.isContentEditable && !event.target?.matches?.("input, select, textarea:not([readonly])")) {
      event.preventDefault();
      event.stopPropagation();
      if (!event.repeat) startWord("keyboard", event);
    }
  }, { capture: true });
  document.addEventListener("keyup", (event) => {
    if (!isRecording() || event.key.toLowerCase() !== "t" || placement.pending?.input !== "keyboard") return;
    event.preventDefault();
    event.stopPropagation();
    releaseWord(placement, getInputTime(event));
  }, { capture: true });
  document.defaultView?.addEventListener("blur", () => {
    if (isRecording()) releaseWord(placement, getTime());
  });
  render();
  return { drawSpan, transportChanged, setContext, cancel, isActive: () => Boolean(placement), isRecording };
}
