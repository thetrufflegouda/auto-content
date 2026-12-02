import { clipDragType, clipFPS, clipFrame, clipWithSource, deleteClip, editClipPlan, splitClipPlan } from "./clip-edits.js";

const svgNamespace = "http://www.w3.org/2000/svg";
const minimumWordLength = 1 / clipFPS;
const sharedEdgeTolerance = .002;
const zoomStepsPerDoubling = 4;
const closestViewSeconds = 1.2;
const maximumZoomLevel = 10 * zoomStepsPerDoubling;
// Browser media clocks can truncate fractional frame boundaries to microseconds.
const shotCueOffset = 2e-6;
const clipShortcuts = new Map([["v", "reorder"], ["n", "roll"], ["y", "slip"], ["u", "slide"]]);
const isShot = (cut) => cut?.file != null;

function clamp(value, minimum, maximum) {
  return Math.max(minimum, Math.min(maximum, value));
}

function clock(seconds, fraction = 0) {
  const rounded = Number(seconds.toFixed(fraction));
  const remainder = (rounded % 60).toFixed(fraction);
  return Math.floor(rounded / 60) + ":" + remainder.padStart(fraction ? 3 + fraction : 2, "0");
}

function rulerStep(secondsPerPixel) {
  const target = Math.max(.01, secondsPerPixel * 76);
  const magnitude = 10 ** Math.floor(Math.log10(target));
  return magnitude * [1, 2, 5, 10].find((multiple) => magnitude * multiple >= target);
}

function waveformPath(peaks) {
  if (!Array.isArray(peaks) || !peaks.length) return "";
  const upper = [];
  const lower = [];
  const step = 1000 / peaks.length;
  peaks.forEach((value, index) => {
    const x = ((index + .5) * step).toFixed(2);
    const peak = Number.isFinite(value) ? clamp(value, 0, 1) * 48 : 0;
    upper.push(x + "," + (50 - peak).toFixed(2));
    lower.push(x + "," + (50 + peak).toFixed(2));
  });
  return "M0,50 L" + upper.join(" ") + " 1000,50 " + lower.reverse().join(" ") + " Z";
}

function changedTimings({ word, neighbor, type, previousEnd, nextStart }, delta) {
  const minimum = Math.min(minimumWordLength, word.end - word.start);
  let start = word.start;
  let end = word.end;
  if (type === "divider") {
    const minimumNext = Math.min(minimumWordLength, neighbor.end - neighbor.start);
    const edge = clamp(word.end + delta, word.start + minimum, neighbor.end - minimumNext);
    return [{ id: word.id, start, end: edge }, { id: neighbor.id, start: edge, end: neighbor.end }];
  }
  if (type === "start") {
    start = clamp(word.start + delta, previousEnd, word.end - minimum);
  } else if (type === "end") {
    end = clamp(word.end + delta, word.start + minimum, nextStart);
  } else {
    const offset = clamp(delta, previousEnd - word.start, nextStart - word.end);
    start += offset;
    end += offset;
  }
  return [{ id: word.id, start, end }];
}

function control(className, action, word, label, neighbor = null) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = className;
  button.dataset.timelineAction = action;
  if (word) button.dataset.wordId = word.id;
  if (neighbor) button.dataset.neighborId = neighbor.id;
  button.setAttribute("aria-label", label);
  const deletion = word && !neighbor ? " Delete" : "";
  button.setAttribute("aria-keyshortcuts", "ArrowLeft ArrowRight Shift+ArrowLeft Shift+ArrowRight" + deletion);
  button.title = label;
  return button;
}

export function createLyricTimeline({
  viewport, track, zoom, zoomLabel, media, seek, onTimingChange, snap,
  getTime = () => media?.readyState ? media.currentTime : null,
  isPlaying = () => media && !media.paused && !media.ended,
  toggleReviewLoop,
  onRangeChange = () => {},
  onWordSelect = () => {},
  onStyleSelection = () => {},
  onStyleAction = () => {},
  onWordDelete = () => false,
  clipTools = viewport.closest(".lyric-timeline")?.querySelector("#clip-tools"),
  onCutsPreview = () => {},
  onCutsChange = () => {},
  onCutSelect = () => {},
  onClipDrop = () => {},
  minimumRange = 1,
  maximumRange = 120,
  onError = () => {},
}) {
  const ruler = document.createElement("div");
  ruler.className = "lyric-timeline-ruler";
  ruler.setAttribute("aria-hidden", "true");
  const wave = document.createElementNS(svgNamespace, "svg");
  wave.classList.add("lyric-timeline-waveform");
  wave.setAttribute("viewBox", "0 0 1000 100");
  wave.setAttribute("preserveAspectRatio", "none");
  wave.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(svgNamespace, "path");
  wave.append(path);
  const beatLayer = document.createElement("div");
  beatLayer.className = "lyric-timeline-beats";
  beatLayer.setAttribute("aria-hidden", "true");
  const selection = document.createElement("div");
  selection.className = "lyric-timeline-range";
  selection.setAttribute("role", "group");
  selection.setAttribute("aria-label", "Selected song range");
  selection.hidden = true;
  const rangeBody = control("lyric-timeline-range-body", "range-move", null, "Move selected song range");
  const rangeIn = control("lyric-timeline-trim start", "range-in", null, "Trim In");
  const rangeOut = control("lyric-timeline-trim end", "range-out", null, "Trim Out");
  rangeIn.textContent = "In";
  rangeOut.textContent = "Out";
  selection.append(rangeBody, rangeIn, rangeOut);
  const clipLane = document.createElement("div");
  clipLane.className = "lyric-timeline-clips";
  clipLane.dataset.tool = "reorder";
  clipLane.setAttribute("role", "group");
  clipLane.setAttribute("aria-label", "Video clips");
  const clipLaneEmpty = document.createElement("span");
  clipLaneEmpty.className = "clip-lane-empty";
  clipLaneEmpty.textContent = "Drop clips here";
  clipLane.append(clipLaneEmpty);
  const toolButtons = Array.from(clipTools?.querySelectorAll("[data-clip-tool]") || []);
  const splitButton = clipTools?.querySelector("#clip-split");
  const deleteButton = clipTools?.querySelector("#clip-delete");
  const replaceShot = clipTools?.querySelector("#clip-replace");
  const replacePrompt = replaceShot?.options[0];
  const lane = document.createElement("div");
  lane.className = "lyric-timeline-words";
  const reviewRange = document.createElement("div");
  reviewRange.className = "lyric-timeline-review-range";
  reviewRange.setAttribute("aria-hidden", "true");
  reviewRange.hidden = true;
  const snapGuide = document.createElement("div");
  snapGuide.className = "lyric-timeline-snap-guide";
  snapGuide.setAttribute("aria-hidden", "true");
  snapGuide.hidden = true;
  const playhead = document.createElement("div");
  playhead.className = "lyric-timeline-playhead";
  playhead.setAttribute("aria-hidden", "true");
  playhead.hidden = true;
  track.append(ruler, clipLane, wave, beatLayer, selection, reviewRange, lane, playhead, snapGuide);
  const styleMenu = document.createElement("div");
  styleMenu.className = "timeline-context-menu";
  styleMenu.setAttribute("role", "menu");
  styleMenu.setAttribute("aria-label", "Word style");
  styleMenu.hidden = true;
  const styleItems = [
    ["separate", "Separate style"],
    ["reset", "Return to project style"],
  ].map(([action, text]) => {
    const button = document.createElement("button");
    button.type = "button";
    button.tabIndex = -1;
    button.setAttribute("role", "menuitem");
    button.textContent = text;
    button.addEventListener("click", () => {
      if (busy || styleMenu.hidden || button.disabled) return;
      const ids = getStyleSelection();
      closeStyleMenu(true);
      onStyleAction(action, ids);
    });
    styleMenu.append(button);
    return button;
  });
  const clipMenu = document.createElement("div");
  clipMenu.className = "timeline-context-menu";
  clipMenu.setAttribute("role", "menu");
  clipMenu.setAttribute("aria-label", "Timeline clip");
  clipMenu.hidden = true;
  const clipMenuDelete = document.createElement("button");
  clipMenuDelete.type = "button";
  clipMenuDelete.tabIndex = -1;
  clipMenuDelete.setAttribute("role", "menuitem");
  clipMenuDelete.textContent = "Delete clip";
  clipMenuDelete.addEventListener("click", () => {
    if (clipMenu.hidden || busy) return;
    const index = Number(clipMenuTrigger.dataset.cutIndex);
    closeClipMenu(true);
    deleteShot(index);
  });
  clipMenu.append(clipMenuDelete);
  document.body.append(styleMenu, clipMenu);

  let duration = 0;
  let beats = [];
  let cuts = [];
  let cutButtons = [];
  let clipOffset = 0;
  let clipFootage = new Map();
  let selectedCut = null;
  let clipMenuTrigger = null;
  let range = null;
  let rangeRevision = 0;
  let words = [];
  let selectedWord = null;
  let selectedWordIds = [];
  let wordAnchor = null;
  let notifyingWordSelection = false;
  let movingWordFocus = false;
  let styleMenuWord = null;
  let wordIndex = new Map();
  let blocks = new Map();
  let lineRuns = [];
  let dividers = [];
  let rulerWindow = "";
  let busy = false;
  let drag = null;
  let handledPointerClick = false;
  let playbackFrame = 0;
  let wheelDelta = 0;
  let lastWheelEvent = 0;
  let followAfter = 0;

  function position(element, seconds) {
    element.style.left = clamp(seconds / duration, 0, 1) * 100 + "%";
  }

  function renderBeats() {
    const marks = document.createDocumentFragment();
    for (const beat of beats) {
      const mark = document.createElement("span");
      mark.className = "lyric-timeline-beat";
      position(mark, beat);
      marks.append(mark);
    }
    beatLayer.replaceChildren(marks);
  }

  function paintRange(value = range, snappedBeat = null) {
    selection.hidden = !value;
    showSnapBeat(snappedBeat);
    if (!value) return;
    position(selection, value.start);
    selection.style.width = (value.end - value.start) / duration * 100 + "%";
    selection.dataset.locked = String(Boolean(value.locked));
    const start = "In " + clock(value.start, 3);
    const end = "Out " + clock(value.end, 3);
    for (const [button, label] of [[rangeIn, start], [rangeOut, end], [rangeBody, "Move range, " + start + " to " + end]]) {
      button.setAttribute("aria-label", label);
      button.title = label;
    }
  }

  function showSnapBeat(beat) {
    snapGuide.hidden = beat === null;
    if (beat === null) return;
    position(snapGuide, beat);
    snapGuide.textContent = "Beat " + clock(beat, 3);
  }

  function setRange(value) {
    finishDrag(false);
    rangeRevision += 1;
    range = null;
    if (duration && value && Number.isFinite(value.start) && Number.isFinite(value.end)) {
      const maximum = Math.min(maximumRange, duration);
      const span = clamp(value.end - value.start, Math.min(minimumRange, maximum), maximum);
      const start = clamp(value.start, 0, duration - span);
      range = { start, end: start + span, locked: Boolean(value.locked) };
    }
    paintRange();
    updateControls();
  }

  function setReviewRange(value) {
    reviewRange.hidden = !duration || !value;
    if (reviewRange.hidden) return;
    position(reviewRange, value.start);
    reviewRange.style.width = (value.end - value.start) / duration * 100 + "%";
  }

  function snapEnabled() {
    return snap && (typeof snap.checked === "boolean" ? snap.checked : snap.getAttribute("aria-pressed") === "true");
  }

  function nearestBeat(seconds, lower, upper) {
    let best = null;
    let distance = Math.min(.25, 10 * duration / Math.max(1, track.clientWidth));
    for (const beat of beats) {
      if (beat > upper || beat > seconds + distance) break;
      const gap = Math.abs(beat - seconds);
      if (beat >= lower && gap <= distance) {
        best = beat;
        distance = gap;
      }
    }
    return best;
  }

  function snapClipEdge(frame, lower, upper) {
    const time = (count) => clipOffset + count / clipFPS;
    const beat = nearestBeat(time(frame), time(lower - .5), time(upper + .5));
    if (beat === null) return null;
    const snappedFrame = clipFrame(beat - clipOffset);
    return snappedFrame >= lower && snappedFrame <= upper ? { frame: snappedFrame, beat } : null;
  }

  function makeClipEdge(index, side) {
    const handle = control("lyric-timeline-cut", "clip-edge", null, "");
    handle.dataset.cutIndex = index;
    handle.dataset.clipEdge = side;
    return handle;
  }

  function paintCuts(plan = cuts, selectionIndex = selectedCut) {
    if (cutButtons.length !== plan.length || plan.some((cut, index) => cutButtons[index].gap !== !isShot(cut))) {
      const buttons = document.createDocumentFragment();
      cutButtons = plan.map((cut, index) => {
        const gap = !isShot(cut);
        const body = gap ? document.createElement("span") : control("lyric-timeline-clip", "clip-body", null, "");
        if (gap) body.className = "lyric-timeline-gap";
        else {
          body.dataset.cutIndex = index;
          body.setAttribute("aria-haspopup", "menu");
          body.setAttribute("aria-expanded", "false");
        }
        buttons.append(body);
        const startEdge = !gap && !isShot(plan[index - 1]) ? makeClipEdge(index, "start") : null;
        const endEdge = gap ? null : makeClipEdge(index, "end");
        if (startEdge) buttons.append(startEdge);
        if (endEdge) buttons.append(endEdge);
        return { body, gap, startEdge, endEdge };
      });
      clipLane.replaceChildren(clipLaneEmpty, buttons);
    }
    for (const [index, cut] of plan.entries()) {
      const { body, startEdge, endEdge, gap } = cutButtons[index];
      const name = gap ? "Gap" : clipFootage.get(cut.file)?.name || `Clip ${index + 1}`;
      const start = clipOffset + cut.start;
      const end = clipOffset + cut.end;
      position(body, start);
      body.style.width = (clamp(end, start, duration) - start) / duration * 100 + "%";
      if (body.textContent !== name) body.textContent = name;
      const label = `${name}, ${clock(start, 3)} to ${clock(end, 3)}`;
      if (gap) {
        body.title = label;
      } else {
        body.dataset.selected = String(index === selectionIndex);
        body.setAttribute("aria-pressed", body.dataset.selected);
        body.setAttribute("aria-label", label);
        body.title = `${label} · Source in ${clock(cut.source_start, 3)}`;
      }
      if (startEdge) {
        position(startEdge, start);
        startEdge.title = `Trim start of ${name} at ${clock(start, 3)}`;
        startEdge.setAttribute("aria-label", startEdge.title);
      }
      if (endEdge) {
        position(endEdge, end);
        endEdge.title = `${isShot(plan[index + 1]) ? "Roll cut after " : "Trim end of "}${name} at ${clock(end, 3)}`;
        endEdge.setAttribute("aria-label", endEdge.title);
      }
    }
  }

  function setCuts(next = [], { start = 0, footage = [] } = {}) {
    if (drag?.clip) finishDrag(false);
    closeClipMenu();
    const focus = clipLane.contains(document.activeElement) ? document.activeElement : null;
    const isValid = duration > 0 && Number.isFinite(start) && start >= 0 && start < duration && next.every((cut, index) => (
      [cut.start, cut.end, cut.source_start].every(Number.isFinite) && cut.source_start >= 0 &&
      (cut.file === null ? cut.source_start === 0 : typeof cut.file === "string") &&
      cut.start >= 0 && clipFrame(cut.start) === clipFrame(next[index - 1]?.end ?? 0) &&
      clipFrame(cut.end) > clipFrame(cut.start) && start + cut.end <= duration + 0.5 / clipFPS + 1e-6
    ));
    cuts = isValid ? next.map((cut) => ({ ...cut })) : [];
    clipOffset = start;
    clipFootage = new Map(footage.map((clip) => [clip.id, clip]));
    if (!isShot(cuts[selectedCut])) selectedCut = null;
    clipLaneEmpty.hidden = Boolean(cuts.length);
    if (clipTools) clipTools.hidden = !cuts.some(isShot);
    paintCuts();
    paintReplaceOptions();
    updateControls();
    if (focus && !focus.isConnected && !busy) {
      const entry = cutButtons[Number(focus.dataset.cutIndex)];
      const replacement = focus.dataset.clipEdge === "start" ? entry?.startEdge
        : focus.dataset.clipEdge === "end" ? entry?.endEdge : entry?.gap ? null : entry?.body;
      (replacement || viewport).focus({ preventScroll: true });
    }
  }

  function setSelectedCut(index) {
    selectedCut = Number.isInteger(index) && isShot(cuts[index]) ? index : null;
    if (!drag?.edit?.plan) paintCuts();
    paintReplaceOptions();
    updateClipActions();
  }

  function selectCut(index) {
    if (selectedCut === index) return;
    setSelectedCut(index);
    onCutSelect(index);
  }

  function setClipTool(tool) {
    if (!cuts.length || drag || busy) return;
    clipLane.dataset.tool = tool;
    for (const button of toolButtons) button.setAttribute("aria-pressed", String(button.dataset.clipTool === tool));
  }

  function handleClipShortcut(event) {
    if (!cuts.length || drag || busy || event.isComposing || event.altKey || event.ctrlKey || event.metaKey ||
      event.target.isContentEditable || event.target.closest("input, textarea, select")) return false;
    const key = event.key.toLowerCase();
    if (key === "s" && !event.shiftKey) {
      event.preventDefault();
      if (!event.repeat) splitAtPlayhead();
      return true;
    }
    const tool = clipShortcuts.get(key);
    if (!tool) return false;
    event.preventDefault();
    setClipTool(tool);
    return true;
  }

  function clipAction(button, seconds) {
    const selected = Number(button.dataset.cutIndex);
    const cut = cuts[selected];
    if (!isShot(cut)) return null;
    const side = button.dataset.clipEdge;
    if (side) return { clip: true, type: side === "end" && isShot(cuts[selected + 1]) ? "roll" : "trim",
      side, index: selected, selected };
    const type = clipLane.dataset.tool;
    let index = selected;
    if (type === "roll" && selected > 0 && (
      selected === cuts.length - 1 || (seconds !== null && seconds - clipOffset < (cut.start + cut.end) / 2)
    )) index -= 1;
    if (type === "roll" && !isShot(cuts[index])) return { clip: true, type: "trim", side: "start", index: selected, selected };
    if (type === "roll" && !isShot(cuts[index + 1])) return { clip: true, type: "trim", side: "end", index: selected, selected };
    return { clip: true, type, index, selected };
  }

  function clipTime(action, plan, index, anchor = null) {
    if (action.type === "roll" && plan[action.index + 1]) return clipOffset + plan[action.index + 1].start + .001;
    const cut = plan[index];
    if (action.type === "trim") {
      return clipOffset + (action.side === "start" ? cut.start : cut.end - 1 / clipFPS) + shotCueOffset;
    }
    return clipOffset + clamp(anchor ?? cut.start, cut.start, cut.end - .001);
  }

  function commitCuts(action, edit) {
    if (!edit.plan) return false;
    const selectEditedShot = action.type === "reorder" || action.type === "split" || action.type === "trim";
    const selectionIndex = selectEditedShot ? edit.index : action.selected;
    const original = cuts;
    try {
      if (onCutsChange(edit.plan, selectionIndex, { action: action.type, previousSelection: selectedCut }) === false) return false;
      // A caller may have pushed its canonical table back through setCuts during the callback.
      if (cuts === original) {
        if (cutButtons.length === edit.plan.length) cuts = edit.plan;
        else setCuts(edit.plan, { start: clipOffset, footage: Array.from(clipFootage.values()) });
      }
      setSelectedCut(selectionIndex);
      if (selectEditedShot) cutButtons[selectionIndex]?.body.focus({ preventScroll: true });
      return true;
    } catch (error) {
      onError(error);
      return false;
    }
  }

  function deleteShot(index = selectedCut) {
    if (busy || drag || !isShot(cuts[index])) return false;
    const removed = commitCuts({ type: "delete", selected: null }, deleteClip(cuts, index));
    if (removed) viewport.focus({ preventScroll: true });
    return removed;
  }

  function splitAtPlayhead() {
    if (busy || drag || !cuts.some(isShot)) return;
    const time = getTime();
    if (!Number.isFinite(time)) return;
    try {
      const edit = splitClipPlan(cuts, clipFootage, time - clipOffset);
      if (!edit) {
        onError(new RangeError("Move the playhead to a frame inside a shot to split it."));
        return;
      }
      if (commitCuts({ type: "split" }, edit)) seek(clipOffset + edit.time + shotCueOffset);
    } catch (error) {
      onError(error);
    }
  }

  function paintReplaceOptions() {
    if (!replaceShot) return;
    const cut = cuts[selectedCut];
    const options = document.createDocumentFragment();
    if (cut) {
      for (const clip of clipFootage.values()) {
        if (clip.id === cut.file || !(clip.duration > 0)) continue;
        options.append(new Option(clip.name || "Clip", clip.id));
      }
    }
    replaceShot.replaceChildren(replacePrompt, options);
    replaceShot.value = "";
  }

  function replaceSelectedShot() {
    const clip = clipFootage.get(replaceShot.value);
    replaceShot.value = "";
    const index = selectedCut;
    const cut = cuts[index];
    if (busy || drag || !cut || !(clip?.duration > 0) || clip.id === cut.file) return;
    const plan = cuts.slice();
    plan[index] = clipWithSource(cut, clip);
    if (!commitCuts({ type: "replace", selected: index }, { plan })) return;
    const time = getTime();
    const start = clipOffset + cut.start;
    if (!(time >= start && time < clipOffset + cut.end)) seek(start + shotCueOffset);
  }

  function trimPlacement(original, type, desired, bypass) {
    const maximum = Math.min(maximumRange, duration);
    const minimum = Math.min(minimumRange, maximum);
    const length = original.end - original.start;
    const lower = type === "range-in" ? Math.max(0, original.end - maximum)
      : type === "range-out" ? original.start + minimum : 0;
    const upper = type === "range-in" ? original.end - minimum
      : type === "range-out" ? Math.min(duration, original.start + maximum) : duration - length;
    let time = clamp(desired, lower, Math.max(lower, upper));
    let snappedBeat = null;
    if (!bypass && snapEnabled()) {
      const leading = nearestBeat(time, lower, upper);
      const trailing = type === "range-move" ? nearestBeat(time + length, lower + length, upper + length) : null;
      if (trailing !== null && (leading === null || Math.abs(trailing - time - length) < Math.abs(leading - time))) {
        time = trailing - length;
        snappedBeat = trailing;
      } else if (leading !== null) {
        time = leading;
        snappedBeat = leading;
      }
    }
    const start = type === "range-out" ? original.start : time;
    const end = type === "range-in" ? original.end : type === "range-move" ? time + length : time;
    return { type, value: { ...original, start, end }, snappedBeat };
  }

  function commitRange(placement, force = false) {
    const { type, value, snappedBeat } = placement;
    if (!range || (!force && Math.abs(value.start - range.start) + Math.abs(value.end - range.end) < 1e-7)) return;
    const revision = rangeRevision;
    try {
      if (onRangeChange({ start: value.start, end: value.end }, type) === false) return;
      if (revision === rangeRevision) range = value;
      paintRange(range, snappedBeat);
    } catch (error) {
      onError(error);
    }
  }

  function renderRuler() {
    const width = track.clientWidth;
    if (!duration || !width || !viewport.clientWidth) {
      rulerWindow = "";
      ruler.replaceChildren();
      return;
    }
    const secondsPerPixel = duration / width;
    const step = rulerStep(secondsPerPixel);
    // Keep a viewport of ticks on either side for smooth scrolling at close zoom.
    const secondsVisible = viewport.clientWidth * secondsPerPixel;
    const visibleStart = viewport.scrollLeft * secondsPerPixel;
    const first = Math.max(0, Math.floor((visibleStart - secondsVisible) / step));
    const last = Math.floor((Math.min(duration, visibleStart + 2 * secondsVisible) + 1e-7) / step);
    const windowKey = [duration, step, first, last].join(":");
    if (windowKey === rulerWindow) return;
    rulerWindow = windowKey;
    const fraction = step < .1 ? 2 : step < 1 ? 1 : 0;
    const ticks = document.createDocumentFragment();
    for (let index = first; index <= last; index += 1) {
      const seconds = index * step;
      const tick = document.createElement("span");
      tick.className = "lyric-timeline-tick";
      if (index === 0 || duration - seconds < step / 3) {
        tick.dataset.edge = index === 0 ? "start" : "end";
      }
      tick.textContent = clock(seconds, fraction);
      position(tick, seconds);
      ticks.append(tick);
    }
    ruler.replaceChildren(ticks);
  }

  function paintWords(edits = []) {
    const changed = new Map(edits.map((edit) => [edit.id, edit]));
    for (const { outline, members } of lineRuns) {
      let start = Infinity;
      let end = -Infinity;
      for (const word of members) {
        const timing = changed.get(word.id) || word;
        start = Math.min(start, timing.start);
        end = Math.max(end, timing.end);
      }
      position(outline, start);
      outline.style.width = (end - start) / duration * 100 + "%";
    }
    for (const word of words) {
      const timing = changed.get(word.id) || word;
      const block = blocks.get(word.id);
      position(block, timing.start);
      block.style.width = (timing.end - timing.start) / duration * 100 + "%";
    }
    for (const { left, right, button } of dividers) {
      const end = (changed.get(left.id) || left).end;
      const start = (changed.get(right.id) || right).start;
      button.hidden = Math.abs(start - end) > sharedEdgeTolerance;
      position(button, (end + start) / 2);
    }
  }

  function updateClipActions() {
    if (splitButton) splitButton.disabled = busy || !cuts.some(isShot);
    if (deleteButton) deleteButton.disabled = busy || !isShot(cuts[selectedCut]);
    if (replaceShot) replaceShot.disabled = busy || replaceShot.options.length < 2;
  }

  function updateControls() {
    zoom.disabled = busy || !duration;
    for (const button of [rangeBody, rangeIn, rangeOut]) button.disabled = busy || !range || range.locked;
    if (snap) snap.disabled = busy || !beats.length || (!cuts.length && (!range || range.locked));
    for (const button of lane.querySelectorAll("button")) button.disabled = busy;
    for (const button of clipLane.querySelectorAll("button")) button.disabled = busy;
    for (const button of toolButtons) button.disabled = busy;
    updateClipActions();
  }

  function getStyleSelection() {
    return selectedWordIds.slice();
  }

  function updateWordSelection(ids, primary, notifyPrimary = false) {
    const previous = selectedWordIds;
    const active = new Set(ids);
    selectedWordIds = ids.slice().sort((first, second) => wordIndex.get(first) - wordIndex.get(second));
    selectedWord = primary;
    for (const id of new Set([...previous, ...ids])) {
      const block = blocks.get(id);
      if (!block) continue;
      if (active.has(id)) block.dataset.selected = "true";
      else delete block.dataset.selected;
      block.firstElementChild.setAttribute("aria-pressed", String(active.has(id)));
    }
    if (notifyPrimary) {
      notifyingWordSelection = true;
      try {
        onWordSelect(primary);
      } finally {
        notifyingWordSelection = false;
      }
    }
    if (previous.length !== selectedWordIds.length || previous.some((id, index) => id !== selectedWordIds[index])) {
      onStyleSelection(getStyleSelection());
    }
  }

  function setSelectedWord(id) {
    // The lyric table echoes the primary selection when the timeline selects a word.
    if (notifyingWordSelection && id === selectedWord) return;
    const hasWord = wordIndex.has(id);
    wordAnchor = hasWord ? id : null;
    updateWordSelection(hasWord ? [id] : [], id);
  }

  function selectTimelineWord(id, event = {}) {
    const index = wordIndex.get(id);
    if (index === undefined) return;
    if (event.shiftKey && wordIndex.has(wordAnchor)) {
      const anchor = wordIndex.get(wordAnchor);
      const selection = words.slice(Math.min(index, anchor), Math.max(index, anchor) + 1).map((word) => word.id);
      updateWordSelection(selection, id, true);
      return;
    }
    wordAnchor = id;
    if (event.ctrlKey || event.metaKey) {
      const ids = getStyleSelection();
      if (ids.includes(id)) {
        const remaining = ids.filter((other) => other !== id);
        const primary = selectedWord === id ? remaining.at(-1) ?? null : selectedWord;
        updateWordSelection(remaining, primary, true);
      } else {
        updateWordSelection([...ids, id], id, true);
      }
      return;
    }
    updateWordSelection([id], id, true);
  }

  function focusTimelineWord(button) {
    movingWordFocus = true;
    try {
      button.focus({ preventScroll: true });
    } finally {
      movingWordFocus = false;
    }
  }

  function showContextMenu(menu, trigger, point) {
    const anchor = trigger.getBoundingClientRect();
    const x = point?.clientX ?? anchor.left;
    const y = point?.clientY ?? anchor.bottom;
    trigger.setAttribute("aria-expanded", "true");
    menu.hidden = false;
    const bounds = menu.getBoundingClientRect();
    const { clientWidth, clientHeight } = document.documentElement;
    menu.style.left = clamp(x, 4, Math.max(4, clientWidth - bounds.width - 4)) + "px";
    menu.style.top = clamp(y, 4, Math.max(4, clientHeight - bounds.height - 4)) + "px";
  }

  function closeClipMenu(restoreFocus = false) {
    if (clipMenu.hidden) return;
    const trigger = clipMenuTrigger;
    clipMenu.hidden = true;
    clipMenuTrigger = null;
    trigger.setAttribute("aria-expanded", "false");
    if (restoreFocus) trigger.focus({ preventScroll: true });
  }

  function openClipMenu(button, point) {
    if (busy || drag || button?.dataset.cutIndex === undefined) return false;
    const index = Number(button.dataset.cutIndex);
    if (!isShot(cuts[index])) return false;
    closeStyleMenu();
    closeClipMenu();
    selectCut(index);
    clipMenuTrigger = cutButtons[index].body;
    showContextMenu(clipMenu, clipMenuTrigger, point);
    clipMenuDelete.focus();
    return true;
  }

  function closeStyleMenu(restoreFocus = false) {
    if (styleMenu.hidden) return;
    const trigger = blocks.get(styleMenuWord)?.firstElementChild;
    trigger?.setAttribute("aria-expanded", "false");
    styleMenu.hidden = true;
    styleMenuWord = null;
    if (restoreFocus) focusTimelineWord(trigger ?? viewport);
  }

  function openStyleMenu(id, point) {
    if (busy || drag || !wordIndex.has(id)) return false;
    closeStyleMenu();
    closeClipMenu();
    if (!selectedWordIds.includes(id)) selectTimelineWord(id);
    const trigger = blocks.get(id).firstElementChild;
    styleItems[1].disabled = !selectedWordIds.some((wordId) => words[wordIndex.get(wordId)].styleOverride);
    styleMenuWord = id;
    showContextMenu(styleMenu, trigger, point);
    styleItems[0].focus();
    return true;
  }

  function setWords(nextWords) {
    finishDrag(false);
    closeStyleMenu();
    const focused = lane.contains(document.activeElement) ? document.activeElement : null;
    words = nextWords.filter((word) => (
      word.text && Number.isFinite(word.start) && Number.isFinite(word.end) &&
      word.start >= 0 && word.end > word.start && word.end <= duration
    )).sort((first, second) => first.start - second.start);
    wordIndex = new Map(words.map((word, index) => [word.id, index]));
    blocks = new Map();
    lineRuns = [];
    dividers = [];
    const items = document.createDocumentFragment();
    let run = null;
    for (const [index, word] of words.entries()) {
      const block = document.createElement("div");
      block.className = "lyric-timeline-word";
      block.dataset.review = String(Boolean(word.review));
      if (word.styleOverride) block.dataset.styleOverride = "true";
      if (Number.isSafeInteger(word.line) && word.line >= 0) {
        block.dataset.lineMember = "true";
        if (run?.line !== word.line) {
          const outline = document.createElement("span");
          outline.className = "lyric-timeline-line";
          outline.setAttribute("aria-hidden", "true");
          run = { line: word.line, outline, members: [] };
          lineRuns.push(run);
          items.append(outline);
          block.dataset.lineStart = "true";
        }
        run.members.push(word);
        if (words[index + 1]?.line !== word.line) block.dataset.lineEnd = "true";
      } else {
        run = null;
      }
      const range = clock(word.start, 3) + " to " + clock(word.end, 3);
      const style = word.styleOverride ? ", separate style" : "";
      const body = control("lyric-timeline-word-body", "move", word, word.text + ", " + range + style);
      body.setAttribute("aria-pressed", "false");
      body.setAttribute("aria-haspopup", "menu");
      body.setAttribute("aria-expanded", "false");
      body.textContent = word.text;
      block.append(
        body,
        control("lyric-timeline-handle start", "start", word, "Start of " + word.text + ", " + clock(word.start, 3)),
        control("lyric-timeline-handle end", "end", word, "End of " + word.text + ", " + clock(word.end, 3)),
      );
      blocks.set(word.id, block);
      items.append(block);
      const next = words[index + 1];
      if (next && Math.abs(next.start - word.end) <= sharedEdgeTolerance) {
        const button = control("lyric-timeline-divider", "divider", word,
          "Shared boundary between " + word.text + " and " + next.text, next);
        dividers.push({ left: word, right: next, button });
        items.append(button);
      }
    }
    lane.replaceChildren(items);
    const remaining = selectedWordIds.filter((id) => wordIndex.has(id));
    if (!wordIndex.has(wordAnchor)) wordAnchor = remaining[0] ?? null;
    const primary = wordIndex.has(selectedWord) ? selectedWord : remaining.at(-1) ?? null;
    updateWordSelection(remaining, primary);
    paintWords();
    updateControls();
    if (focused && !busy) {
      const replacement = [...lane.querySelectorAll("button")].find((button) => (
        button.dataset.wordId === focused.dataset.wordId &&
        button.dataset.timelineAction === focused.dataset.timelineAction &&
        button.dataset.neighborId === focused.dataset.neighborId
      ));
      focusTimelineWord(replacement ?? viewport);
    }
  }

  function secondsAt(clientX) {
    const bounds = track.getBoundingClientRect();
    return bounds.width ? clamp((clientX - bounds.left) / bounds.width, 0, 1) * duration : 0;
  }

  clipLane.addEventListener("dragover", (event) => {
    if (!event.dataTransfer.types.includes(clipDragType)) return;
    event.preventDefault();
    const allowed = duration > 0 && !busy && !drag;
    event.dataTransfer.dropEffect = allowed ? "copy" : "none";
    if (allowed) clipLane.classList.add("is-drop-target");
  });
  clipLane.addEventListener("dragleave", (event) => {
    if (!clipLane.contains(event.relatedTarget)) clipLane.classList.remove("is-drop-target");
  });
  clipLane.addEventListener("drop", (event) => {
    if (!event.dataTransfer.types.includes(clipDragType)) return;
    event.preventDefault();
    clipLane.classList.remove("is-drop-target");
    const id = event.dataTransfer.getData(clipDragType);
    if (id && duration && !busy && !drag) onClipDrop(id, secondsAt(event.clientX));
  });

  function actionFor(button, seconds = null) {
    const type = button.dataset.timelineAction;
    if (type.startsWith("clip-")) return clipAction(button, seconds);
    if (type.startsWith("range-")) return range && !range.locked ? { type, original: range } : null;
    const index = wordIndex.get(button.dataset.wordId);
    if (index == null) return null;
    const word = words[index];
    const neighbor = words[index + 1];
    if (type === "divider" && neighbor?.id !== button.dataset.neighborId) return null;
    return {
      word, neighbor, type,
      previousEnd: Math.min(word.start, words[index - 1]?.end ?? range?.start ?? 0),
      nextStart: Math.max(word.end, neighbor?.start ?? range?.end ?? duration),
    };
  }

  function actionTime(action, position = null) {
    if (action.clip) return clipTime(action, cuts, action.selected, position === null ? null : position - clipOffset);
    if (action.original) return action.type === "range-out" ? action.original.end
      : action.type === "range-move" && position !== null ? position : action.original.start;
    return action.type === "end" || action.type === "divider" ? action.word.end : action.word.start;
  }

  function commit(edits) {
    const changed = edits.some((edit) => {
      const word = words[wordIndex.get(edit.id)];
      return word && (Math.abs(word.start - edit.start) > 1e-6 || Math.abs(word.end - edit.end) > 1e-6);
    });
    if (!changed) return false;
    try {
      onTimingChange(edits);
      return true;
    } catch (error) {
      onError(error);
      return false;
    }
  }

  function finishDrag(apply) {
    if (!drag) return;
    const operation = drag;
    drag = null;
    track.classList.remove("is-dragging");
    if (track.hasPointerCapture(operation.pointer)) track.releasePointerCapture(operation.pointer);
    if (operation.type === "scrub") return;
    if (operation.clip) {
      const committed = apply && operation.edit && commitCuts(operation, operation.edit);
      if (!committed) {
        paintCuts();
        if (operation.type === "trim") cutButtons[operation.selected]?.body.focus({ preventScroll: true });
      }
      if (operation.edit?.plan) onCutsPreview(null);
      showSnapBeat(null);
      return;
    }
    if (operation.original) {
      paintRange();
      if (apply && operation.moved) commitRange(operation.placement, true);
    } else {
      paintWords();
      if (apply && operation.moved) commit(operation.edits);
    }
    if (apply && !operation.moved) seek(operation.seekTime);
  }

  function showPlayhead(forceFollow = false) {
    const time = getTime();
    playhead.hidden = !duration || !Number.isFinite(time);
    if (playhead.hidden) return;
    position(playhead, time);
    if (zoom.valueAsNumber === 0 || (!forceFollow && (!isPlaying() || drag || performance.now() < followAfter))) return;
    const pixel = time / duration * track.clientWidth;
    const left = viewport.scrollLeft;
    const width = viewport.clientWidth;
    if (pixel < left || pixel > left + width - 20) {
      viewport.scrollLeft = Math.max(0, pixel - width * .18);
    }
  }

  function followPlayback() {
    playbackFrame = 0;
    showPlayhead();
    if (isPlaying() && !playhead.hidden) {
      playbackFrame = requestAnimationFrame(followPlayback);
    }
  }

  function updatePlayback() {
    if (playbackFrame) cancelAnimationFrame(playbackFrame);
    followPlayback();
  }

  function applyZoom(focusTime, anchor = viewport.clientWidth / 2) {
    const oldWidth = track.clientWidth;
    const mediaTime = getTime();
    const visibleCenter = oldWidth
      ? (viewport.scrollLeft + viewport.clientWidth / 2) / oldWidth * duration : 0;
    const time = focusTime ?? (Number.isFinite(mediaTime) ? mediaTime : visibleCenter);
    const scale = 2 ** (zoom.valueAsNumber / zoomStepsPerDoubling);
    track.style.width = scale * 100 + "%";
    const label = Number(scale.toFixed(scale < 10 ? 1 : 0)) + "×";
    if (zoomLabel) zoomLabel.textContent = label;
    zoom.setAttribute("aria-valuetext", label);
    if (duration) viewport.scrollLeft = time / duration * track.clientWidth - anchor;
    renderRuler();
    showPlayhead();
  }

  function fitRange() {
    if (busy || !range) return;
    const { start, end } = range;
    const fitted = Math.log2(duration / ((end - start) * 1.12));
    zoom.valueAsNumber = clamp(Math.floor(fitted * zoomStepsPerDoubling), 0, Number(zoom.max));
    applyZoom((start + end) / 2);
  }

  function reset({ duration: span, waveform, words: nextWords, beats: nextBeats = [], range: nextRange = null }) {
    finishDrag(false);
    wheelDelta = 0;
    followAfter = 0;
    duration = Number.isFinite(span) && span > 0 ? span : 0;
    beats = Array.isArray(nextBeats)
      ? [...new Set(nextBeats.filter((beat) => Number.isFinite(beat) && beat >= 0 && beat <= duration))]
        .sort((first, second) => first - second)
      : [];
    path.setAttribute("d", waveformPath(waveform));
    renderBeats();
    setCuts();
    setRange(nextRange);
    setReviewRange(null);
    const closestZoom = Math.log2(Math.max(1, duration / closestViewSeconds));
    zoom.max = String(Math.min(maximumZoomLevel, Math.ceil(closestZoom * zoomStepsPerDoubling)));
    zoom.valueAsNumber = 0;
    applyZoom(0);
    setWords(nextWords || []);
    updatePlayback();
  }

  function setBusy(value) {
    busy = value;
    if (busy) {
      finishDrag(false);
      closeStyleMenu();
      closeClipMenu();
      clipLane.classList.remove("is-drop-target");
    }
    updateControls();
  }

  function moveDrag(clientX, bypass) {
    const seconds = secondsAt(clientX);
    if (drag.type === "scrub") {
      seek(seconds);
      return;
    }
    if (!drag.moved && Math.abs(clientX - drag.x) < 3) return;
    drag.moved = true;
    drag.lastX = clientX;
    const delta = seconds - drag.start;
    track.classList.add("is-dragging");
    if (drag.clip) {
      const snapToBeat = !bypass && snapEnabled() ? snapClipEdge : null;
      const edit = editClipPlan(cuts, clipFootage, drag, delta, snapToBeat);
      const previous = drag.edit;
      if (previous && previous.movement === edit.movement && previous.index === edit.index && previous.beat === edit.beat) return;
      drag.edit = edit;
      showSnapBeat(edit.beat);
      const plan = edit.plan || cuts;
      const index = drag.type === "reorder" || drag.type === "trim" ? edit.index : drag.selected;
      paintCuts(plan, index);
      if (edit.plan || previous?.plan) {
        onCutsPreview(edit.plan);
        const localOffset = drag.seekTime - clipOffset - cuts[drag.selected].start;
        const time = clipTime(drag, plan, index, plan[index].start + localOffset);
        if (Math.abs((getTime() ?? -1) - time) > .001) seek(time);
      }
    } else if (drag.original) {
      const boundary = drag.type === "range-out" ? drag.original.end : drag.original.start;
      drag.placement = trimPlacement(drag.original, drag.type, boundary + delta, bypass);
      paintRange(drag.placement.value, drag.placement.snappedBeat);
    } else {
      drag.edits = changedTimings(drag, delta);
      paintWords(drag.edits);
    }
  }

  track.addEventListener("pointerdown", (event) => {
    if (!event.isPrimary || event.button !== 0) return;
    handledPointerClick = false;
    const button = event.target.closest("[data-timeline-action]");
    if (!duration || drag) return;
    if (!button) {
      if (event.pointerType === "touch") return;
      event.preventDefault();
      viewport.focus({ preventScroll: true });
      paintRange();
      drag = { pointer: event.pointerId, type: "scrub" };
      track.setPointerCapture(event.pointerId);
      seek(secondsAt(event.clientX));
      return;
    }
    if (busy || button.disabled) return;
    const start = secondsAt(event.clientX);
    const action = actionFor(button, start);
    if (!action) return;
    event.preventDefault();
    if (action.word) {
      const selecting = action.type === "move" && (event.shiftKey || event.ctrlKey || event.metaKey);
      selectTimelineWord(action.word.id, selecting ? event : {});
      focusTimelineWord(button);
      if (selecting) {
        handledPointerClick = true;
        return;
      }
    } else {
      button.focus({ preventScroll: true });
    }
    drag = {
      ...action, pointer: event.pointerId, x: event.clientX, start, seekTime: actionTime(action, start),
      moved: false, edits: [],
    };
    track.setPointerCapture(event.pointerId);
    if (action.clip) {
      selectCut(action.selected);
      seek(drag.seekTime);
    }
  });
  track.addEventListener("pointermove", (event) => {
    if (!drag || event.pointerId !== drag.pointer) return;
    moveDrag(event.clientX, event.altKey);
  });
  track.addEventListener("pointerup", (event) => {
    if (drag && event.pointerId === drag.pointer) {
      if (drag.moved && (drag.original || drag.clip)) moveDrag(event.clientX, event.altKey);
      handledPointerClick = true;
      finishDrag(true);
    }
  });
  for (const event of ["pointercancel", "lostpointercapture"]) {
    track.addEventListener(event, (change) => {
      if (drag && change.pointerId === drag.pointer) finishDrag(false);
    });
  }
  track.addEventListener("click", (event) => {
    if (!duration) return;
    if (event.detail && handledPointerClick) {
      handledPointerClick = false;
      return;
    }
    const button = event.target.closest("[data-timeline-action]");
    if (button) {
      if (event.detail !== 0) return;
      const action = actionFor(button);
      if (action) seek(actionTime(action));
    } else if (event.target !== track || event.detail) {
      seek(secondsAt(event.clientX));
    }
  });
  track.addEventListener("contextmenu", (event) => {
    const button = event.target.closest("[data-timeline-action]");
    if (openClipMenu(button, event) || openStyleMenu(button?.dataset.wordId, event)) event.preventDefault();
  });
  document.addEventListener("pointerdown", (event) => {
    if (!styleMenu.contains(event.target)) closeStyleMenu();
    if (!clipMenu.contains(event.target)) closeClipMenu();
  });
  clipMenu.addEventListener("keydown", (event) => {
    if (event.key === "Escape" || event.key === "Tab") {
      if (event.key === "Escape") event.preventDefault();
      closeClipMenu(true);
    } else if (["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) {
      event.preventDefault();
      clipMenuDelete.focus();
    }
  });
  styleMenu.addEventListener("keydown", (event) => {
    if (event.key === "Escape" || event.key === "Tab") {
      if (event.key === "Escape") event.preventDefault();
      closeStyleMenu(true);
      return;
    }
    const enabled = styleItems.filter((item) => !item.disabled);
    const current = enabled.indexOf(document.activeElement);
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const direction = event.key === "ArrowDown" ? 1 : -1;
      enabled[(current + direction + enabled.length) % enabled.length].focus();
    } else if (event.key === "Home" || event.key === "End") {
      event.preventDefault();
      (event.key === "Home" ? enabled[0] : enabled.at(-1)).focus();
    }
  });
  viewport.addEventListener("focusin", (event) => {
    const button = event.target.closest("[data-timeline-action]");
    const id = button?.dataset.wordId;
    if (id && id !== selectedWord && !movingWordFocus) selectTimelineWord(id);
    if (button?.dataset.cutIndex !== undefined) {
      const action = clipAction(button, null);
      if (action) selectCut(action.selected);
    }
  });
  viewport.setAttribute("aria-keyshortcuts", "Enter I O V N Y U S Delete Home End ContextMenu Shift+F10" + (toggleReviewLoop ? " L" : ""));
  viewport.addEventListener("keydown", (event) => {
    if (!duration || event.ctrlKey || event.metaKey) return;
    if (event.key === "ContextMenu" || (event.key === "F10" && event.shiftKey)) {
      const button = event.target.closest("[data-timeline-action]");
      if (openClipMenu(button) || openStyleMenu(button?.dataset.wordId ?? selectedWord)) event.preventDefault();
      return;
    }
    if (event.key === "Delete") {
      if (busy || drag || event.defaultPrevented || event.repeat || event.isComposing
        || event.altKey || event.shiftKey) return;
      const shot = event.target.closest("[data-timeline-action]");
      if (shot?.dataset.cutIndex !== undefined || event.target === viewport) {
        const index = shot ? clipAction(shot, null)?.selected : selectedCut;
        if (deleteShot(index)) event.preventDefault();
        return;
      }
      const button = event.target.closest("[data-word-id]:not([data-neighbor-id])");
      const index = wordIndex.get(button?.dataset.wordId);
      if (index === undefined) return;
      const neighbor = words[index + 1] ?? words[index - 1];
      if (onWordDelete(button.dataset.wordId)) {
        event.preventDefault();
        (blocks.get(neighbor?.id)?.firstElementChild ?? viewport).focus({ preventScroll: true });
      }
      return;
    }
    if (drag && event.key === "Escape") {
      event.preventDefault();
      finishDrag(false);
      return;
    }
    if ((drag?.original || drag?.clip) && drag.moved && event.key === "Alt") {
      event.preventDefault();
      moveDrag(drag.lastX, true);
      return;
    }
    if (event.key === "Enter" && !event.altKey && !busy && !drag && range) {
      event.preventDefault();
      if (!event.repeat && seek(range.start) !== false) showPlayhead(true);
      return;
    }
    const time = getTime();
    const key = event.key.toLowerCase();
    if (key === "l" && !event.altKey && !busy && !drag && toggleReviewLoop) {
      event.preventDefault();
      if (!event.repeat) toggleReviewLoop();
      return;
    }
    if (handleClipShortcut(event)) return;
    if (!busy && !drag && range && !range.locked && Number.isFinite(time) && (key === "i" || key === "o")) {
      event.preventDefault();
      commitRange(trimPlacement(range, key === "i" ? "range-in" : "range-out", time, event.altKey), true);
      return;
    }
    const direction = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    const button = event.target.closest("[data-timeline-action]");
    if (button && direction && !busy) {
      const action = actionFor(button);
      if (action) {
        const delta = direction * (event.shiftKey ? .1 : .01);
        event.preventDefault();
        if (action.original) {
          // Arrow keys remain a precise nudge even when the pointer magnet is enabled.
          commitRange(trimPlacement(action.original, action.type, actionTime(action) + delta, true));
        } else if (action.clip && !event.altKey) {
          const edit = editClipPlan(cuts, clipFootage, action, direction * (event.shiftKey ? 3 : 1) / clipFPS, null, direction);
          if (commitCuts(action, edit)) seek(clipTime(action, cuts, selectedCut));
        } else if (!event.altKey) {
          const edits = changedTimings(action, direction * (event.shiftKey ? 3 : 1) / clipFPS);
          if (commit(edits)) seek(actionTime({ ...action, word: edits[0] }));
        }
      }
    } else if (event.target === viewport && !event.altKey) {
      if (event.key === "Home" || event.key === "End" || (direction && Number.isFinite(time))) {
        event.preventDefault();
        const target = event.key === "Home" ? 0 : event.key === "End" ? duration : time + direction * .1;
        seek(clamp(target, 0, duration));
      }
    }
  });
  viewport.addEventListener("keyup", (event) => {
    if ((drag?.original || drag?.clip) && drag.moved && event.key === "Alt") moveDrag(drag.lastX, false);
  });
  clipTools?.addEventListener("keydown", handleClipShortcut);
  for (const button of toolButtons) button.addEventListener("click", () => setClipTool(button.dataset.clipTool));
  splitButton?.addEventListener("click", splitAtPlayhead);
  deleteButton?.addEventListener("click", () => deleteShot());
  replaceShot?.addEventListener("change", replaceSelectedShot);
  snap?.addEventListener("click", () => {
    if (typeof snap.checked !== "boolean") snap.setAttribute("aria-pressed", String(!snapEnabled()));
    paintRange();
  });
  zoom.addEventListener("input", () => {
    finishDrag(false);
    applyZoom();
  });
  viewport.addEventListener("wheel", (event) => {
    if (!duration || busy || drag || event.shiftKey || Math.abs(event.deltaY) <= Math.abs(event.deltaX)) return;
    event.preventDefault();

    // Gather small trackpad deltas, but use one zoom step for a mouse notch.
    const pixels = event.deltaY * ([1, 40, 120][event.deltaMode] ?? 1);
    if (event.timeStamp - lastWheelEvent > 200 || Math.sign(wheelDelta) !== Math.sign(pixels)) wheelDelta = 0;
    lastWheelEvent = event.timeStamp;
    wheelDelta += pixels;
    if (Math.abs(wheelDelta) < 40) return;
    const next = clamp(zoom.valueAsNumber - Math.sign(wheelDelta), Number(zoom.min), Number(zoom.max));
    wheelDelta = 0;
    if (next === zoom.valueAsNumber) return;

    const focusTime = secondsAt(event.clientX);
    const anchor = event.clientX - viewport.getBoundingClientRect().left - viewport.clientLeft;
    // Give the pointer priority over playback following during the wheel gesture.
    followAfter = performance.now() + 650;
    zoom.valueAsNumber = next;
    applyZoom(focusTime, anchor);
  }, { passive: false });
  for (const event of ["play", "pause", "timeupdate", "seeking", "loadedmetadata", "emptied", "ended"]) {
    media?.addEventListener(event, updatePlayback);
  }
  new ResizeObserver(renderRuler).observe(viewport);
  viewport.addEventListener("scroll", () => {
    renderRuler();
    closeStyleMenu();
    closeClipMenu();
  }, { passive: true });
  updateControls();
  return { reset, setRange, setWords, setCuts, setSelectedCut, setSelectedWord, setReviewRange, setBusy,
    updatePlayback, fitRange, getStyleSelection, selectedClip: () => selectedCut, isEditing: () => drag !== null };
}
