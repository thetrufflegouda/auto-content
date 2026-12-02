import { clipDragType, clipFPS, clipFrame, clipWithSource, deleteClips, editClipPlan, findGapOffset, splitClipPlan } from "./clip-edits.js";

export const savedLyricsDragType = "application/x-auto-content-lyric-group";

const svgNamespace = "http://www.w3.org/2000/svg";
const minimumWordLength = 1 / clipFPS;
const sharedEdgeTolerance = .002;
const zoomStepsPerDoubling = 4;
const closestViewSeconds = 1.2;
const maximumZoomLevel = 10 * zoomStepsPerDoubling;
// Browser media clocks can truncate fractional frame boundaries to microseconds.
const shotCueOffset = 2e-6;
const clipShortcuts = new Map([["1", "move"], ["2", "roll"], ["3", "slip"], ["4", "slide"]]);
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

function changedTimings({ word, neighbor, type, previousEnd, nextStart, wordGroup, obstacles, bounds }, delta,
  adjacentOnly = false, snap = null) {
  let beat = null;
  if (type === "move") {
    const { offset, lower, upper } = findGapOffset(wordGroup, obstacles, bounds, delta, adjacentOnly);
    let movement = offset;
    if (offset && snap) {
      const first = wordGroup[0].start;
      const last = wordGroup.reduce((end, cue) => Math.max(end, cue.end), wordGroup[0].end);
      let nearest = Infinity;
      for (const edge of [first, last]) {
        const candidate = snap(edge + delta, edge + lower, edge + upper);
        const distance = candidate === null ? Infinity : Math.abs(candidate - (edge + delta));
        if (distance >= nearest) continue;
        nearest = distance;
        movement = candidate - edge;
        beat = candidate;
      }
    }
    const edits = movement ? wordGroup.map(({ id, start, end }) => ({
      id, start: start + movement, end: end + movement,
    })) : [];
    return { edits, beat };
  }
  const boundary = (time, lower, upper) => {
    beat = snap?.(time, lower, upper) ?? null;
    return beat ?? clamp(time, lower, upper);
  };
  const minimum = Math.min(minimumWordLength, word.end - word.start);
  let start = word.start;
  let end = word.end;
  if (type === "divider") {
    const minimumNext = Math.min(minimumWordLength, neighbor.end - neighbor.start);
    const lower = word.start + minimum;
    const upper = neighbor.end - minimumNext;
    if (lower > upper) return { edits: [], beat };
    const edge = boundary((word.end + neighbor.start) / 2 + delta, lower, upper);
    return { edits: [{ id: word.id, start, end: edge }, { id: neighbor.id, start: edge, end: neighbor.end }], beat };
  }
  if (type === "start") {
    start = boundary(word.start + delta, previousEnd, word.end - minimum);
  } else {
    end = boundary(word.end + delta, word.start + minimum, nextStart);
  }
  return { edits: [{ id: word.id, start, end }], beat };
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
  viewport, track, zoom, zoomLabel, seek, onTimingChange, snap,
  getTime = () => null,
  isPlaying = () => false,
  onRangeChange = () => {},
  onWordSelect = () => {},
  onStyleSelection = () => {},
  onStyleAction = () => {},
  onWordDelete = () => false,
  clipTools = viewport.closest(".lyric-timeline")?.querySelector("#clip-tools"),
  onCutsPreview = () => {},
  onCutsChange = () => {},
  onCutSelect = () => {},
  onClipStyleAction = () => {},
  onClipDrop = () => {},
  onSavedLyricsDrop = () => {},
  onLyricDraw = () => {},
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
  const recording = document.createElement("div");
  recording.className = "lyric-timeline-recording";
  recording.setAttribute("aria-hidden", "true");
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
  clipLane.dataset.tool = "move";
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
  const marquee = document.createElement("div");
  marquee.className = "lyric-timeline-marquee";
  marquee.setAttribute("aria-hidden", "true");
  marquee.hidden = true;
  track.append(ruler, clipLane, wave, beatLayer, selection, reviewRange, recording, lane, playhead, snapGuide, marquee);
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
  const clipItems = [
    ["separate", "Separate style"],
    ["reset", "Return to project style"],
    ["delete", "Delete clip"],
  ].map(([action, text]) => {
    const button = document.createElement("button");
    button.type = "button";
    button.tabIndex = -1;
    button.setAttribute("role", "menuitem");
    button.textContent = text;
    button.addEventListener("click", () => {
      if (clipMenu.hidden || busy || button.disabled) return;
      const target = clipMenuTrigger;
      const index = Number(target.dataset.cutIndex);
      if (action === "delete") {
        closeClipMenu();
        if (!deleteShot(index)) target.focus({ preventScroll: true });
      } else {
        closeClipMenu(true);
        onClipStyleAction(action, index);
      }
    });
    clipMenu.append(button);
    return button;
  });
  document.body.append(styleMenu, clipMenu);

  let duration = 0;
  let beats = [];
  let cuts = [];
  let cutButtons = [];
  let clipOffset = 0;
  let clipFootage = new Map();
  let selectedCut = null;
  let selectedCuts = [];
  let clipMenuTrigger = null;
  let range = null;
  let rangeRevision = 0;
  let words = [];
  let selectedWord = null;
  let selectedWordIds = [];
  let wordAnchor = null;
  let notifyingWordSelection = false;
  let movingSelectionFocus = false;
  let styleMenuWord = null;
  let wordIndex = new Map();
  let blocks = new Map();
  let lineRuns = [];
  let dividers = [];
  let rulerWindow = "";
  let busy = false;
  let drag = null;
  let lyricDrawMode = false;
  let handledPointerClick = false;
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

  function setLyricRecordingMarkers(stamps = []) {
    const marks = document.createDocumentFragment();
    if (duration) {
      for (const seconds of stamps) {
        if (!Number.isFinite(seconds) || seconds < 0 || seconds > duration) continue;
        const marker = document.createElement("span");
        marker.className = "lyric-timeline-recording-stamp";
        position(marker, seconds);
        marks.append(marker);
      }
    }
    recording.replaceChildren(marks);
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

  function nearestBeat(seconds, lower, upper, radius = 10, secondsLimit = .25) {
    let best = null;
    let distance = Math.min(secondsLimit, radius * duration / Math.max(1, track.clientWidth));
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

  function snapLyricEdge(time, lower, upper) {
    return nearestBeat(time, lower, upper, 4, .06);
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

  function clipEdgeAction(index, side, plan = cuts) {
    const previous = side === "start";
    const shared = isShot(plan[index + (previous ? -1 : 1)]);
    const roll = clipLane.dataset.tool !== "move" && shared;
    return { clip: true, type: roll ? "roll" : "trim", side,
      index: roll && previous ? index - 1 : index, selected: index };
  }

  function paintCuts(plan = cuts, indices = selectedCuts) {
    const selected = new Set(indices);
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
        const startEdge = gap ? null : makeClipEdge(index, "start");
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
      const width = (clamp(end, start, duration) - start) / duration * 100;
      body.style.width = width + "%";
      if (body.textContent !== name) body.textContent = name;
      const label = `${name}, ${clock(start, 3)} to ${clock(end, 3)}`;
      if (gap) {
        body.title = label;
      } else {
        const separated = cut.footageLook !== undefined;
        if (separated) body.dataset.styleOverride = "true";
        else delete body.dataset.styleOverride;
        body.dataset.selected = String(selected.has(index));
        body.setAttribute("aria-pressed", body.dataset.selected);
        body.setAttribute("aria-label", separated ? label + ", separate style" : label);
        body.title = `${label} · Source in ${clock(cut.source_start, 3)}` + (separated ? " · Separate style" : "");
      }
      for (const [handle, side, time] of [[startEdge, "start", start], [endEdge, "end", end]]) {
        if (!handle) continue;
        const action = clipEdgeAction(index, side, plan);
        handle.hidden = side === "start" && action.type === "roll";
        position(handle, time);
        handle.style.maxWidth = width / 3 + "%";
        const label = action.type === "roll" ? "Roll cut after" : "Trim " + side + " of";
        handle.title = `${label} ${name} at ${clock(time, 3)}`;
        handle.setAttribute("aria-label", handle.title);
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
    selectedCuts = selectedCuts.filter((index) => isShot(cuts[index]));
    if (!selectedCuts.includes(selectedCut)) selectedCut = selectedCuts.at(-1) ?? null;
    clipLaneEmpty.hidden = Boolean(cuts.length);
    paintCuts();
    paintReplaceOptions();
    updateControls();
    if (focus && !focus.isConnected && !busy) {
      const entry = cutButtons[Number(focus.dataset.cutIndex)];
      const replacement = focus.dataset.clipEdge === "start" ? entry?.startEdge
        : focus.dataset.clipEdge === "end" ? entry?.endEdge : entry?.gap ? null : entry?.body;
      focusTimelineItem(replacement ?? viewport);
    }
  }

  function setSelectedCut(index, indices = [index]) {
    selectedCut = Number.isInteger(index) && isShot(cuts[index]) ? index : null;
    selectedCuts = selectedCut === null ? []
      : [...new Set([...indices, selectedCut])].filter((item) => isShot(cuts[item])).sort((a, b) => a - b);
    if (selectedCut !== null) {
      wordAnchor = null;
      if (selectedWord !== null || selectedWordIds.length) updateWordSelection([], null, true);
    }
    if (!drag?.edit?.plan) paintCuts();
    paintReplaceOptions();
    updateClipActions();
  }

  function selectCut(index, indices, activate = false) {
    const previous = selectedCut;
    setSelectedCut(index, indices);
    if (previous !== selectedCut || (activate && selectedCut !== null)) onCutSelect(selectedCut);
  }

  function setClipTool(tool) {
    clipLane.dataset.tool = tool;
    lane.dataset.tool = tool;
    for (const button of toolButtons) button.setAttribute("aria-pressed", String(button.dataset.clipTool === tool));
    paintCuts();
    paintWords();
  }

  function handleClipShortcut(event) {
    if (drag || busy || event.isComposing || event.altKey || event.ctrlKey || event.metaKey ||
      event.shiftKey || event.target.isContentEditable || event.target.closest("input, textarea, select")) return false;
    const hasShots = cuts.some(isShot);
    if (event.key === "5") {
      if (!hasShots) return false;
      event.preventDefault();
      if (!event.repeat) splitAtPlayhead();
      return true;
    }
    const tool = clipShortcuts.get(event.key);
    if (!tool || (!hasShots && (!words.length || (tool !== "move" && tool !== "roll")))) return false;
    event.preventDefault();
    setClipTool(tool);
    return true;
  }

  function clipAction(button, seconds) {
    const selected = Number(button.dataset.cutIndex);
    const cut = cuts[selected];
    if (!isShot(cut)) return null;
    const side = button.dataset.clipEdge;
    if (side) return clipEdgeAction(selected, side);
    const type = clipLane.dataset.tool;
    let index = selected;
    if (type === "roll" && selected > 0 && (
      selected === cuts.length - 1 || (seconds !== null && seconds - clipOffset < (cut.start + cut.end) / 2)
    )) index -= 1;
    if (type === "roll" && !isShot(cuts[index])) return { clip: true, type: "trim", side: "start", index: selected, selected };
    if (type === "roll" && !isShot(cuts[index + 1])) return { clip: true, type: "trim", side: "end", index: selected, selected };
    const indices = type === "move" && selectedCuts.includes(selected) ? selectedCuts.slice() : [selected];
    return { clip: true, type, index, selected, indices };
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
    const selectEditedShot = action.type === "move" || action.type === "split" || action.type === "trim";
    const selectionIndex = selectEditedShot ? edit.index : action.selected;
    const original = cuts;
    const details = { action: action.type, previousSelection: selectedCut };
    if (selectedCuts.length > 1 || edit.indices?.length > 1) {
      details.previousSelections = selectedCuts.slice();
      details.selections = edit.indices ?? (selectionIndex === null ? [] : [selectionIndex]);
    }
    try {
      if (onCutsChange(edit.plan, selectionIndex, details) === false) return false;
      // A caller may have pushed its canonical table back through setCuts during the callback.
      if (cuts === original) {
        if (cutButtons.length === edit.plan.length) cuts = edit.plan;
        else setCuts(edit.plan, { start: clipOffset, footage: Array.from(clipFootage.values()) });
      }
      setSelectedCut(selectionIndex, edit.indices);
      if (selectEditedShot && cutButtons[selectionIndex]) focusTimelineItem(cutButtons[selectionIndex].body);
      return true;
    } catch (error) {
      onError(error);
      return false;
    }
  }

  function deleteShot(index = selectedCut) {
    if (busy || drag || !isShot(cuts[index])) return false;
    const targets = selectedCuts.includes(index) ? selectedCuts : [index];
    const removed = commitCuts({ type: "delete", selected: null }, deleteClips(cuts, targets));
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
      const tolerance = lane.dataset.tool === "roll" ? minimumWordLength : sharedEdgeTolerance;
      button.hidden = Math.abs(start - end) > tolerance;
      position(button, (end + start) / 2);
    }
  }

  function updateClipActions() {
    if (splitButton) splitButton.disabled = busy || !cuts.some(isShot);
    if (deleteButton) {
      const multiple = selectedCuts.length > 1;
      deleteButton.disabled = busy || !isShot(cuts[selectedCut]);
      deleteButton.setAttribute("aria-label", multiple ? "Delete selected clips" : "Delete selected clip");
      deleteButton.title = multiple ? "Delete the selected clips and leave gaps (Delete)" : "Delete the selected clip and leave a gap (Delete)";
    }
    if (replaceShot) replaceShot.disabled = busy || replaceShot.options.length < 2;
  }

  function updateControls() {
    zoom.disabled = busy || !duration;
    for (const button of [rangeBody, rangeIn, rangeOut]) button.disabled = busy || !range || range.locked;
    if (snap) snap.disabled = busy || !beats.length || (!words.length && !cuts.length && (!range || range.locked));
    for (const button of lane.querySelectorAll("button")) button.disabled = busy;
    for (const button of clipLane.querySelectorAll("button")) button.disabled = busy;
    const hasShots = cuts.some(isShot);
    if (clipTools) clipTools.hidden = !hasShots && !words.length;
    for (const button of toolButtons) {
      const videoOnly = button.dataset.clipTool === "slip" || button.dataset.clipTool === "slide";
      button.hidden = !hasShots && videoOnly;
      button.disabled = busy || button.hidden;
    }
    for (const control of [splitButton, deleteButton, replaceShot]) if (control) control.hidden = !hasShots;
    if (!hasShots && ["slip", "slide"].includes(clipLane.dataset.tool)) setClipTool("move");
    updateClipActions();
  }

  function getStyleSelection() {
    return selectedWordIds.slice();
  }

  function updateWordSelection(ids, primary, notifyPrimary = false) {
    if (primary != null && selectedCut !== null) selectCut(null);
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
    if (notifyPrimary || previous.length !== selectedWordIds.length ||
        previous.some((id, index) => id !== selectedWordIds[index])) {
      onStyleSelection(getStyleSelection());
    }
  }

  function setSelectedWord(id, extend = false) {
    // The lyric table echoes the primary selection when the timeline selects a word.
    if (notifyingWordSelection && id === selectedWord) return;
    if (wordIndex.has(id)) selectTimelineWord(id, { shiftKey: extend }, false);
    else {
      wordAnchor = null;
      updateWordSelection([], id);
    }
  }

  function selectTimelineWord(id, event = {}, notifyPrimary = true) {
    const index = wordIndex.get(id);
    if (index === undefined) return;
    if (event.shiftKey && wordIndex.has(wordAnchor)) {
      const anchor = wordIndex.get(wordAnchor);
      const selection = words.slice(Math.min(index, anchor), Math.max(index, anchor) + 1).map((word) => word.id);
      updateWordSelection(selection, id, notifyPrimary);
      return;
    }
    wordAnchor = id;
    if (event.ctrlKey || event.metaKey) {
      const ids = getStyleSelection();
      if (ids.includes(id)) {
        const remaining = ids.filter((other) => other !== id);
        const primary = selectedWord === id ? remaining.at(-1) ?? null : selectedWord;
        updateWordSelection(remaining, primary, notifyPrimary);
      } else {
        updateWordSelection([...ids, id], id, notifyPrimary);
      }
      return;
    }
    updateWordSelection([id], id, notifyPrimary);
  }

  function focusTimelineItem(button) {
    movingSelectionFocus = true;
    try {
      button.focus({ preventScroll: true });
    } finally {
      movingSelectionFocus = false;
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
    if (restoreFocus) focusTimelineItem(trigger);
  }

  function openClipMenu(button, point) {
    if (busy || drag || button?.dataset.cutIndex === undefined) return false;
    const index = Number(button.dataset.cutIndex);
    if (!isShot(cuts[index])) return false;
    closeStyleMenu();
    closeClipMenu();
    selectCut(index, selectedCuts.includes(index) ? selectedCuts : [index]);
    clipMenuTrigger = cutButtons[index].body;
    clipItems[1].disabled = cuts[index].footageLook === undefined;
    clipItems[2].textContent = selectedCuts.length > 1 ? "Delete " + selectedCuts.length + " clips" : "Delete clip";
    showContextMenu(clipMenu, clipMenuTrigger, point);
    clipItems[0].focus();
    return true;
  }

  function closeStyleMenu(restoreFocus = false) {
    if (styleMenu.hidden) return;
    const trigger = blocks.get(styleMenuWord)?.firstElementChild;
    trigger?.setAttribute("aria-expanded", "false");
    styleMenu.hidden = true;
    styleMenuWord = null;
    if (restoreFocus) focusTimelineItem(trigger ?? viewport);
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
      if (next && Math.abs(next.start - word.end) <= minimumWordLength) {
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
      focusTimelineItem(replacement ?? viewport);
    }
  }

  function secondsAt(clientX) {
    const bounds = track.getBoundingClientRect();
    return bounds.width ? clamp((clientX - bounds.left) / bounds.width, 0, 1) * duration : 0;
  }

  function acceptDrop(target, type, onDrop) {
    target.addEventListener("dragover", (event) => {
      if (!event.dataTransfer.types.includes(type)) return;
      event.preventDefault();
      const allowed = duration > 0 && !busy && !drag;
      event.dataTransfer.dropEffect = allowed ? "copy" : "none";
      target.classList.toggle("is-drop-target", allowed);
    });
    target.addEventListener("dragleave", (event) => {
      if (!target.contains(event.relatedTarget)) target.classList.remove("is-drop-target");
    });
    target.addEventListener("drop", (event) => {
      if (!event.dataTransfer.types.includes(type)) return;
      event.preventDefault();
      target.classList.remove("is-drop-target");
      const id = event.dataTransfer.getData(type);
      if (id && duration && !busy && !drag) onDrop(id, secondsAt(event.clientX));
    });
  }
  acceptDrop(clipLane, clipDragType, onClipDrop);
  acceptDrop(lane, savedLyricsDragType, onSavedLyricsDrop);

  function actionFor(button, seconds = null) {
    const type = button.dataset.timelineAction;
    if (type.startsWith("clip-")) return clipAction(button, seconds);
    if (type.startsWith("range-")) return range && !range.locked ? { type, original: range } : null;
    const index = wordIndex.get(button.dataset.wordId);
    if (index == null) return null;
    const word = words[index];
    const neighbor = words[index + 1];
    if (type === "divider" && neighbor?.id !== button.dataset.neighborId) return null;
    if (type === "move") {
      const ids = new Set(selectedWordIds.includes(word.id) ? selectedWordIds : [word.id]);
      const wordGroup = [];
      const obstacles = [];
      let start = range?.start ?? 0;
      let end = range?.end ?? duration;
      for (const cue of words) {
        if (ids.has(cue.id)) {
          wordGroup.push(cue);
          start = Math.min(start, cue.start);
          end = Math.max(end, cue.end);
        } else obstacles.push(cue);
      }
      return { word, type, wordGroup, obstacles, bounds: { start, end } };
    }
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
    if (action.type === "divider") return (action.word.end + action.neighbor.start) / 2;
    return action.type === "end" ? action.word.end : action.word.start;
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
    if (operation.type === "lyric-draw") {
      marquee.hidden = true;
      showSnapBeat(null);
      const drawn = operation.drawn;
      if (apply && drawn && drawn.start < drawn.end) {
        try {
          onLyricDraw(drawn.start, drawn.end);
        } catch (error) {
          onError(error);
        }
      }
      return;
    }
    if (operation.type === "marquee") {
      marquee.hidden = true;
      if (apply) finishMarquee(operation);
      return;
    }
    if (operation.clip) {
      if (apply && !operation.moved && operation.type === "move") setSelectedCut(operation.selected);
      const committed = apply && operation.edit && commitCuts(operation, operation.edit);
      if (!committed) {
        paintCuts();
        if (operation.type === "trim" && cutButtons[operation.selected]) focusTimelineItem(cutButtons[operation.selected].body);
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
      showSnapBeat(null);
      if (apply && operation.moved) commit(operation.edits);
      if (apply && !operation.moved && operation.wordGroup?.length > 1) selectTimelineWord(operation.word.id);
    }
    if (apply && !operation.moved) seek(operation.seekTime);
  }

  function showPlayhead(forceFollow = false, time = getTime()) {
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

  function updatePlayback(time) {
    showPlayhead(false, time);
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
    setLyricRecordingMarkers();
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
      lane.classList.remove("is-drop-target");
    }
    updateControls();
  }

  function setLyricDrawMode(enabled) {
    if (lyricDrawMode === enabled) return;
    finishDrag(false);
    lyricDrawMode = enabled;
    track.classList.toggle("is-drawing-lyrics", enabled);
    lane.title = enabled ? "Drag to place the next lyric line" : "";
  }

  function marqueeLane(event, button) {
    if (busy || event.pointerType === "touch") return null;
    if (button && (!event.shiftKey || !["move", "clip-body"].includes(button.dataset.timelineAction))) return null;
    return clipLane.contains(event.target) ? "clips" : lane.contains(event.target) ? "words" : null;
  }

  function finishMarquee(operation) {
    const { start, end, lane: target, button } = operation;
    if (!operation.moved) {
      if (button?.dataset.wordId) {
        selectTimelineWord(button.dataset.wordId, { shiftKey: true });
        focusTimelineItem(button);
      } else if (button?.dataset.cutIndex !== undefined) {
        const action = clipAction(button, start);
        if (action) {
          focusTimelineItem(button);
          selectCut(action.selected, undefined, true);
          seek(actionTime(action, start));
        }
      } else {
        seek(start);
      }
      return;
    }
    const left = Math.min(start, end);
    const right = Math.max(start, end);
    const intersects = (first, last) => first < right && last > left;
    if (target === "clips") {
      const indices = cuts.flatMap((cut, index) =>
        isShot(cut) && intersects(clipOffset + cut.start, clipOffset + cut.end) ? [index] : []);
      const primary = (end >= start ? indices.at(-1) : indices[0]) ?? null;
      selectCut(primary, indices);
    } else {
      const ids = words.filter((word) => intersects(word.start, word.end)).map((word) => word.id);
      const primary = (end >= start ? ids.at(-1) : ids[0]) ?? null;
      wordAnchor = primary;
      updateWordSelection(ids, primary, true);
      if (primary !== null) focusTimelineItem(blocks.get(primary).firstElementChild);
    }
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
    if (drag.type === "marquee" || drag.type === "lyric-draw") {
      let start = drag.start;
      let end = seconds;
      if (drag.type === "lyric-draw") {
        const snapping = !bypass && snapEnabled();
        const startBeat = snapping ? snapLyricEdge(start, 0, duration) : null;
        const endBeat = snapping ? snapLyricEdge(end, 0, duration) : null;
        start = startBeat ?? start;
        end = endBeat ?? end;
        drag.drawn = { start: Math.min(start, end), end: Math.max(start, end) };
        showSnapBeat(endBeat ?? startBeat);
      }
      drag.end = end;
      marquee.dataset.lane = drag.lane;
      marquee.hidden = false;
      position(marquee, Math.min(start, end));
      marquee.style.width = Math.abs(end - start) / duration * 100 + "%";
      return;
    }
    if (drag.clip) {
      const snapToBeat = !bypass && snapEnabled() ? snapClipEdge : null;
      const edit = editClipPlan(cuts, clipFootage, drag, delta, snapToBeat);
      const previous = drag.edit;
      if (previous && previous.movement === edit.movement && previous.index === edit.index && previous.beat === edit.beat) return;
      drag.edit = edit;
      showSnapBeat(edit.beat);
      const plan = edit.plan || cuts;
      const index = edit.plan && (drag.type === "move" || drag.type === "trim") ? edit.index : drag.selected;
      const shown = drag.type === "move" ? (edit.plan ? edit.indices ?? [index] : drag.indices) : [index];
      paintCuts(plan, shown);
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
      const snapEdge = !bypass && snapEnabled() ? snapLyricEdge : null;
      const { edits, beat } = changedTimings(drag, delta, false, snapEdge);
      drag.edits = edits;
      showSnapBeat(beat);
      paintWords(drag.edits);
    }
  }

  track.addEventListener("pointerdown", (event) => {
    if (!event.isPrimary || event.button !== 0) return;
    handledPointerClick = false;
    const button = event.target.closest("[data-timeline-action]");
    if (!duration || drag) return;
    const start = secondsAt(event.clientX);
    if (lyricDrawMode && !busy && event.target === lane) {
      event.preventDefault();
      viewport.focus({ preventScroll: true });
      handledPointerClick = true;
      drag = { pointer: event.pointerId, type: "lyric-draw", lane: "lyric-draw", x: event.clientX, start };
      track.setPointerCapture(event.pointerId);
      return;
    }
    const target = marqueeLane(event, button);
    if (target) {
      event.preventDefault();
      viewport.focus({ preventScroll: true });
      drag = { pointer: event.pointerId, type: "marquee", lane: target, button, x: event.clientX, start };
      track.setPointerCapture(event.pointerId);
      return;
    }
    if (!button) {
      if (event.pointerType === "touch") return;
      event.preventDefault();
      viewport.focus({ preventScroll: true });
      paintRange();
      drag = { pointer: event.pointerId, type: "scrub" };
      track.setPointerCapture(event.pointerId);
      seek(start);
      return;
    }
    if (busy || button.disabled) return;
    const action = actionFor(button, start);
    if (!action) return;
    event.preventDefault();
    if (action.word) {
      const selecting = action.type === "move" && (event.shiftKey || event.ctrlKey || event.metaKey);
      if (!selecting && action.wordGroup?.length > 1) updateWordSelection(selectedWordIds, action.word.id, true);
      else selectTimelineWord(action.word.id, selecting ? event : {});
      focusTimelineItem(button);
      if (selecting) {
        handledPointerClick = true;
        return;
      }
    } else {
      focusTimelineItem(button);
    }
    drag = {
      ...action, pointer: event.pointerId, x: event.clientX, start, seekTime: actionTime(action, start),
      moved: false, edits: [],
    };
    track.setPointerCapture(event.pointerId);
    if (action.clip) {
      selectCut(action.selected, action.indices, true);
      seek(drag.seekTime);
    }
  });
  track.addEventListener("pointermove", (event) => {
    if (!drag || event.pointerId !== drag.pointer) return;
    moveDrag(event.clientX, event.altKey);
  });
  track.addEventListener("pointerup", (event) => {
    if (drag && event.pointerId === drag.pointer) {
      if (drag.moved || drag.type === "lyric-draw") moveDrag(event.clientX, event.altKey);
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
      if (action) {
        if (action.clip) selectCut(action.selected, action.indices, true);
        if (action.word) selectTimelineWord(action.word.id);
        seek(actionTime(action));
      }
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
  for (const [menu, items, close] of [[clipMenu, clipItems, closeClipMenu], [styleMenu, styleItems, closeStyleMenu]]) {
    menu.addEventListener("keydown", (event) => {
      if (event.key === "Escape" || event.key === "Tab") {
        if (event.key === "Escape") event.preventDefault();
        close(true);
        return;
      }
      const enabled = items.filter((item) => !item.disabled);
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
  }
  viewport.addEventListener("focusin", (event) => {
    if (movingSelectionFocus) return;
    const button = event.target.closest("[data-timeline-action]");
    const id = button?.dataset.wordId;
    if (id && id !== selectedWord) selectTimelineWord(id);
    if (button?.dataset.cutIndex !== undefined) {
      const action = clipAction(button, null);
      if (action) selectCut(action.selected, action.indices);
    }
  });
  viewport.setAttribute("aria-keyshortcuts", "Enter I O L 1 2 3 4 5 Delete Home End ContextMenu Shift+F10");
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
      const inViewport = event.target === viewport;
      if (shot?.dataset.cutIndex !== undefined || (inViewport && (selectedCut !== null || !selectedWordIds.length))) {
        const index = shot ? clipAction(shot, null)?.selected : selectedCut;
        if (deleteShot(index)) event.preventDefault();
        return;
      }
      const button = event.target.closest("[data-word-id]:not([data-neighbor-id])");
      const id = button?.dataset.wordId ?? (inViewport ? selectedWord : null);
      const index = wordIndex.get(id);
      if (index === undefined) return;
      const removing = selectedWordIds.includes(id) ? selectedWordIds : [id];
      const ids = new Set(removing);
      const neighbor = words.slice(index + 1).find((word) => !ids.has(word.id))
        ?? words.slice(0, index).findLast((word) => !ids.has(word.id));
      if (onWordDelete(removing)) {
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
    if ((drag?.original || drag?.clip || drag?.word || drag?.type === "lyric-draw") && drag.moved && event.key === "Alt") {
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
          const { edits } = changedTimings(action, direction * (event.shiftKey ? 3 : 1) / clipFPS, true);
          if (commit(edits)) {
            seek(action.type === "divider" ? edits[0].end
              : actionTime({ ...action, word: edits.find(({ id }) => id === action.word.id) }));
          }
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
    if ((drag?.original || drag?.clip || drag?.word || drag?.type === "lyric-draw") && drag.moved && event.key === "Alt") {
      moveDrag(drag.lastX, false);
    }
  });
  clipTools?.addEventListener("keydown", handleClipShortcut);
  for (const button of toolButtons) button.addEventListener("click", () => {
    if (!busy && !drag && !button.disabled) setClipTool(button.dataset.clipTool);
  });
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
  new ResizeObserver(renderRuler).observe(viewport);
  viewport.addEventListener("scroll", () => {
    renderRuler();
    closeStyleMenu();
    closeClipMenu();
  }, { passive: true });
  updateControls();
  return { reset, setRange, setWords, setCuts, setSelectedCut, setSelectedWord, setReviewRange, setBusy, setLyricDrawMode,
    setLyricRecordingMarkers,
    updatePlayback, fitRange, getStyleSelection, selectedClip: () => selectedCut,
    selectedClips: () => selectedCuts.slice(), isEditing: () => drag !== null };
}
