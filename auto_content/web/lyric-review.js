import { captionWordText, groupLyricPhrases, lyricLineNumbers, planLyricJoin, planLyricLineAssignment, planLyricLineEdits, planLyricSelectionGrouping } from "./lyric-phrases.js";
import { clipFPS, findPasteStart } from "./clip-edits.js";

const $ = (id) => document.getElementById(id);
const wordInputs = (row) => row.querySelectorAll("input:not(.word-line)");
const recordingBeatTolerance = 0.25;
const recordingStitchTolerance = 0.5;

function hasTiming(word) {
  return Number.isFinite(word.start) && Number.isFinite(word.end) && word.end > word.start;
}

export function createLyricReview({
  timeInput, tableRow, onChange, seek, playhead, getRange,
  getSettings = () => ({}), canEditLines = () => true, canDelete = () => true,
  getSelectedWords = () => [], onSelection = () => {}, onEdit = () => {},
}) {
  let duration = 0;
  let nextTimingId = 0;
  let selectedRow = null;
  let draggedRow = null;
  let dropTarget = null;
  const wordStyles = new WeakMap();
  const body = $("words");
  const entry = $("new-lyric-text");
  const add = $("add-word");
  const wordNotice = $("word-notice");
  const lineActions = [
    { action: "previous", button: $("lyric-join-previous"), label: "Join previous lyric line", key: "," },
    { action: "separate", button: $("lyric-separate"), label: "Separate lyric word", key: "/" },
    { action: "join", button: $("lyric-join"), label: "Join selected lyrics", key: ";" },
    { action: "next", button: $("lyric-join-next"), label: "Join next lyric line", key: "." },
  ];

  function values(row) {
    const [text, start, end] = wordInputs(row);
    const word = { text: text.value.trim(), start: start.valueAsNumber, end: end.valueAsNumber };
    if (row.dataset.line) word.line = Number(row.dataset.line);
    if (row.dataset.breakBefore === "true") word.breakBefore = true;
    if (wordStyles.has(row)) word.styleOverride = wordStyles.get(row);
    return word;
  }

  function validTiming(word) {
    return hasTiming(word) && word.start >= 0 && word.end <= duration;
  }

  function updateMarker(row) {
    const word = values(row);
    const mark = row.querySelector(".word-timing");
    mark.textContent = !validTiming(word)
      ? "Set timing"
      : row.dataset.review === "true" ? "Review" : "";
  }

  function captureEdit() {
    const rows = Array.from(body.rows);
    return {
      selected: rows.indexOf(selectedRow),
      rows: rows.map((row) => ({
        inputs: Array.from(wordInputs(row), (input) => input.value),
        id: row.dataset.timingId, line: row.dataset.line, review: row.dataset.review === "true",
        breakBefore: row.dataset.breakBefore === "true", styleOverride: wordStyles.get(row),
      })),
    };
  }

  function restoreEdit({ rows, selected }) {
    finishLineDrag();
    const focus = document.activeElement;
    const focusedList = body.contains(focus);
    const focusColumn = focusedList ? focus.closest("td")?.cellIndex : undefined;
    body.replaceChildren();
    const previous = selectedRow;
    selectedRow = null;
    rows.forEach(({ id, inputs, line, review, breakBefore, styleOverride }, index) => {
      const row = appendWord({ text: inputs[0], line, review, breakBefore, styleOverride }, index, false, id);
      wordInputs(row).forEach((input, field) => { input.value = inputs[field]; });
      updateMarker(row);
    });
    showWordNotice("");
    onChange();
    const target = body.rows[selected];
    if (target) selectWord(target.dataset.timingId, false);
    else if (previous) onSelection(null);
    if (focusColumn !== undefined) {
      const selector = focus.className === "word-row-break" ? ".word-row-break" : "input, button";
      (target?.cells[focusColumn]?.querySelector(selector) ?? entry).focus({ preventScroll: true });
    } else if (focusedList && focus.closest("tr") === focus && target) {
      target.focus({ preventScroll: true });
    }
  }

  function recordEdit(label, before, after = captureEdit()) {
    if (JSON.stringify(before.rows) === JSON.stringify(after.rows)) return;
    onEdit({ label, undo: () => restoreEdit(before), redo: () => restoreEdit(after) });
  }

  function deleteWords(ids, { focus = "button" } = {}) {
    if (!canDelete()) return false;
    const selected = new Set(ids);
    const rows = Array.from(body.rows);
    const removed = new Set(rows.filter((row) => selected.has(row.dataset.timingId)));
    if (!removed.size) return false;
    const before = captureEdit();
    const primary = removed.has(selectedRow) ? selectedRow : removed.values().next().value;
    const index = rows.indexOf(primary);
    const neighbor = rows.slice(index + 1).find((row) => !removed.has(row))
      ?? rows.slice(0, index).findLast((row) => !removed.has(row));
    if (removed.has(draggedRow) || removed.has(dropTarget?.row)) finishLineDrag();
    for (const row of removed) row.remove();
    if (removed.has(selectedRow)) selectWord(neighbor?.dataset.timingId ?? null, false);
    onChange();
    if (focus === "button") (neighbor?.querySelector(".word-delete") ?? entry).focus();
    if (focus === "row") (neighbor ?? $("inspector-lyrics").querySelector("summary") ?? add).focus({ preventScroll: true });
    recordEdit(removed.size > 1 ? "Delete lyrics" : "Delete lyric", before);
    return true;
  }

  function timingField(label, input) {
    const field = document.createElement("label");
    field.className = "word-time-field";
    const caption = document.createElement("span");
    caption.textContent = label;
    field.append(caption, input);
    return field;
  }

  function appendWord(word, index, preservePrecision = false, timingId = String(++nextTimingId)) {
    const number = index + 1;
    const row = tableRow();
    row.tabIndex = -1;
    row.dataset.timingId = timingId;
    row.dataset.line = String(word.line ?? "");
    row.dataset.review = String(Boolean(word.review));
    if (word.styleOverride) wordStyles.set(row, word.styleOverride);
    if (word.breakBefore === true) row.dataset.breakBefore = "true";
    const line = document.createElement("input");
    line.type = "text";
    line.inputMode = "numeric";
    line.autocomplete = "off";
    line.className = "word-line";
    line.placeholder = "—";
    line.setAttribute("aria-label", "Line number for word " + number);
    line.title = "Type a line number or double-click to seek.";
    const text = document.createElement("input");
    text.type = "text";
    text.className = "word-text";
    text.value = word.text;
    text.title = word.text;
    text.maxLength = 120;
    text.setAttribute("aria-label", "Word " + number);
    const start = timeInput(word.start, "Start of word " + number, { max: duration });
    const end = timeInput(word.end, "End of word " + number, { max: duration });
    if (preservePrecision) {
      if (Number.isFinite(word.start)) start.valueAsNumber = word.start;
      if (Number.isFinite(word.end)) end.valueAsNumber = word.end;
    }
    row.addEventListener("focusin", () => selectWord(row.dataset.timingId, false));
    const canSelectRow = (event) => !event.target.closest("button");
    row.addEventListener("pointerdown", (event) => {
      if (event.button !== 0 || !event.shiftKey || !canSelectRow(event)) return;
      // Keep the starting selection while extending it through an editable field.
      event.preventDefault();
      selectWord(row.dataset.timingId, false, { extend: true });
      row.focus({ preventScroll: true });
    });
    row.addEventListener("click", (event) => {
      if (event.shiftKey || !canSelectRow(event)) return;
      selectWord(row.dataset.timingId, false, { replace: true });
      if (!event.target.closest("input")) row.focus({ preventScroll: true });
    });
    line.addEventListener("focus", () => line.select());
    line.addEventListener("input", () => line.setCustomValidity(""));
    line.addEventListener("change", () => editLineNumber(row, line));
    line.addEventListener("blur", () => line.setCustomValidity(""));
    line.addEventListener("keydown", (event) => {
      if (event.isComposing) return;
      if (event.key === "Escape") {
        event.preventDefault();
        line.value = line.dataset.number;
        line.setCustomValidity("");
        line.select();
      }
      if (event.key === "Enter") {
        event.preventDefault();
        editLineNumber(row, line, true);
        line.select();
      }
    });
    line.addEventListener("dblclick", () => {
      selectWord(row.dataset.timingId);
      if (Number.isFinite(start.valueAsNumber)) seek(start.valueAsNumber);
      else start.focus();
    });
    const wordCell = document.createElement("div");
    wordCell.className = "word-line-editor";
    const grip = document.createElement("span");
    grip.className = "word-line-grip";
    grip.draggable = true;
    grip.title = "Click to select, or Shift-click to select through this word. Drag to change lines.";
    grip.setAttribute("aria-hidden", "true");
    grip.addEventListener("dragstart", (event) => {
      if (!canEditLines()) {
        event.preventDefault();
        return;
      }
      draggedRow = row;
      selectWord(row.dataset.timingId, false);
      row.dataset.lineDragging = "true";
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("application/x-auto-content-lyric-word", row.dataset.timingId);
    });
    grip.addEventListener("dragend", finishLineDrag);
    const rowBreak = document.createElement("button");
    rowBreak.type = "button";
    rowBreak.className = "word-row-break";
    rowBreak.textContent = "↵";
    rowBreak.title = "Toggle a visual row break before this word (L)";
    rowBreak.setAttribute("aria-keyshortcuts", "L");
    rowBreak.addEventListener("click", () => toggleVisualRowBreak(row));
    wordCell.append(grip, text, rowBreak);
    const mark = document.createElement("span");
    mark.className = "word-timing";
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "word-delete";
    remove.textContent = "Delete";
    remove.setAttribute("aria-label", "Delete " + word.text.trim());
    remove.addEventListener("click", () => deleteWords([row.dataset.timingId]));
    text.addEventListener("change", () => {
      text.title = text.value;
      remove.setAttribute("aria-label", "Delete " + text.value.trim());
    });
    for (const cell of [line, wordCell, timingField("Start (s)", start), timingField("End (s)", end), mark, remove]) {
      row.insertCell().append(cell);
    }
    for (const [field, control] of [text, start, end].entries()) {
      let before = null;
      control.addEventListener("focus", () => {
        selectWord(row.dataset.timingId, false);
        before = captureEdit();
      });
      control.addEventListener("blur", () => { before = null; });
      if (field !== 0) {
        control.addEventListener("input", () => {
          const original = before?.rows[row.sectionRowIndex];
          if (original && start.value === original.inputs[1] && end.value === original.inputs[2]) {
            row.dataset.review = String(original.review);
          } else if (validTiming(values(row))) row.dataset.review = "false";
          updateMarker(row);
        });
      }
      control.addEventListener("change", () => {
        if (!before) return;
        const after = captureEdit();
        recordEdit(field === 0 ? "Edit lyric text" : "Adjust lyric timing", before, after);
        before = after;
      });
    }
    updateMarker(row);
    body.append(row);
    return row;
  }

  function reset(words, span, { preservePrecision = false } = {}) {
    finishLineDrag();
    duration = span;
    body.replaceChildren();
    words.forEach((word, index) => appendWord(word, index, preservePrecision));
    if (selectedRow) selectWord(null);
    else refreshLineControls();
    entry.value = "";
    showWordNotice("");
  }

  function timedRows(requireComplete) {
    const selected = Array.from(body.rows, (row) => ({ row, word: values(row) }));
    if (requireComplete && selected.some(({ word }) => !word.text || !validTiming(word))) {
      throw new Error("Give each word a start and end time, or delete it from the edit.");
    }
    return selected.filter(({ word }) => word.text && validTiming(word))
      .sort((first, second) => first.word.start - second.word.start);
  }

  function read(requireComplete = true) {
    return timedRows(requireComplete).map(({ word }) => word);
  }

  function readTimedWords() {
    return timedRows(false).map(({ row, word }) => ({
      ...word, id: row.dataset.timingId, review: row.dataset.review === "true",
    }));
  }

  function readDraft() {
    return Array.from(body.rows, (row) => {
      const word = values(row);
      return { ...word, text: wordInputs(row)[0].value,
        start: Number.isFinite(word.start) ? word.start : null,
        end: Number.isFinite(word.end) ? word.end : null, review: row.dataset.review === "true" };
    });
  }

  function lyricPhrases() {
    const { aspect, letterCase } = getSettings();
    return groupLyricPhrases(readTimedWords(), duration, aspect, (text) => captionWordText(text, letterCase));
  }

  function copySelection(ids, { relative = false } = {}) {
    const selected = new Set(ids);
    const words = lyricPhrases().flatMap((phrase, line) => phrase.flatMap(({ source: { id, ...word } }) =>
      selected.has(id) ? [{ ...word, line }] : []));
    if (!relative || !words.length) return words;
    const start = words.reduce((first, word) => Math.min(first, word.start), Infinity);
    return structuredClone(words).map((word) => ({ ...word, start: word.start - start, end: word.end - start }));
  }

  function insertGroup(words, time, { label = "Insert saved lyrics", nextGap = false } = {}) {
    const range = getRange();
    if (!range?.placed || !Number.isFinite(time)) throw new Error("Set In and Out and move the playhead to insert lyrics.");
    const epsilon = 1e-7;
    const length = Math.max(...words.map((word) => word.end));
    const occupied = lyricPhrases().map((phrase) => ({
      start: phrase[0].start, end: Math.max(...phrase.map((word) => word.end)),
    }));
    const earliest = Math.max(time, range.start);
    const start = nextGap ? findPasteStart(earliest, length, occupied, range.end) : earliest;
    if (start === null) throw new Error("There is not enough empty space after the playhead to paste these lyrics.");
    const end = start + length;
    if (!nextGap && (time < range.start - epsilon || end > range.end + epsilon)) {
      throw new Error("Move the lyrics so the whole group fits between In and Out.");
    }
    if (!nextGap && occupied.some((span) => span.start < end - epsilon && span.end > start + epsilon)) {
      throw new Error("The saved lyrics overlap existing lyrics. Choose an empty part of the timeline.");
    }
    insertTimedWords(words.map((word) => ({
      ...word, start: start + word.start, end: Math.min(range.end, start + word.end),
    })), label, true);
    seek(start);
  }

  function insertLines(intervals, { recordingBeats = null } = {}) {
    const range = getRange();
    if (!range?.placed) throw new Error("Set In and Out before placing lyrics.");
    const epsilon = 1e-7;
    const frame = 1 / clipFPS;
    const existing = lyricPhrases();
    const beats = recordingBeats?.filter((beat) => Number.isFinite(beat) && beat >= range.start && beat <= range.end) ?? [];
    const overlaps = (start, end) => existing.some((phrase) => phrase[0].start < end - epsilon &&
      phrase.some((word) => word.end > start + epsilon));
    const nearbyBeat = (time, lower, upper, available = () => true) => {
      let closest = time;
      let distance = recordingBeatTolerance + epsilon;
      for (const beat of beats) {
        const gap = Math.abs(beat - time);
        if (beat >= lower && beat <= upper && gap < distance && available(beat)) {
          closest = beat;
          distance = gap;
        }
      }
      return closest;
    };
    let previousEnd = range.start;
    const placed = intervals.map(({ text, start, end }) => {
      if (!Number.isFinite(start) || !Number.isFinite(end) || start < previousEnd - epsilon || end > range.end + epsilon) {
        throw new Error("Place each lyric inside In and Out in time order.");
      }
      start = Math.max(previousEnd, start);
      end = Math.min(range.end, end);
      const tokens = text.trim().split(/\s+/u).filter(Boolean);
      const minimum = tokens.length * frame;
      if (!tokens.length || end - start + epsilon < minimum) {
        throw new Error("Give each word at least one frame of time.");
      }
      if (overlaps(start, end)) {
        throw new Error("The placement overlaps existing lyrics. Choose an empty part of the timeline.");
      }
      previousEnd = end;
      return { tokens, start, end, minimum };
    });

    if (recordingBeats !== null) {
      for (const [line, word] of placed.entries()) {
        const previous = placed[line - 1];
        const next = placed[line + 1];
        if (word.start !== previous?.end) {
          word.start = nearbyBeat(word.start, previous?.end ?? range.start, word.end - word.minimum + epsilon,
            (beat) => !overlaps(beat, word.end));
        }
        const earliestEnd = word.start + word.minimum - epsilon;
        if (next && next.start - word.end <= recordingStitchTolerance + epsilon && !overlaps(word.end, next.start)) {
          // Anchor the shared edge to the next word's press and move both sides to one beat.
          const boundary = nearbyBeat(next.start, earliestEnd, next.end - next.minimum + epsilon);
          word.end = boundary;
          next.start = boundary;
        } else {
          word.end = nearbyBeat(word.end, earliestEnd, next?.start ?? range.end,
            (beat) => !overlaps(word.start, beat));
        }
      }
    }

    const words = placed.flatMap(({ tokens, start, end }, line) => {
      const span = end - start;
      return tokens.map((text, index) => ({
        text, line, start: start + span * index / tokens.length,
        end: index + 1 === tokens.length ? end : start + span * (index + 1) / tokens.length,
      }));
    });
    if (words.length) insertTimedWords(words, "Place lyrics", false);
  }

  function insertTimedWords(words, label, scrollSelection) {
    const before = captureEdit();
    const existing = timedRows(false);
    const ordered = words.slice().sort((first, second) => first.start - second.start);
    let next = 0;
    let nextLine = before.rows.reduce((last, { line }) => Math.max(last, line === "" ? -1 : Number(line)), -1) + 1;
    const lines = new Map();
    const added = ordered.map((word, index) => {
      if (!lines.has(word.line)) lines.set(word.line, nextLine++);
      const row = appendWord({ ...word, line: lines.get(word.line) }, before.rows.length + index, true);
      while (existing[next] && existing[next].word.start < word.start) next += 1;
      existing[next]?.row.before(row);
      return row;
    });
    onChange();
    selectWord(added[0].dataset.timingId, scrollSelection);
    recordEdit(label, before);
  }

  function readWordStyles(ids) {
    const selected = new Set(ids);
    return new Map(Array.from(body.rows)
      .filter((row) => selected.has(row.dataset.timingId))
      .map((row) => [row.dataset.timingId, wordStyles.get(row)]));
  }

  function setWordStyles(styles) {
    const rows = Array.from(body.rows).filter((row) => styles.has(row.dataset.timingId));
    if (rows.length !== styles.size) return false;
    let changed = false;
    for (const row of rows) {
      const style = styles.get(row.dataset.timingId);
      if (JSON.stringify(wordStyles.get(row)) === JSON.stringify(style)) continue;
      if (style) wordStyles.set(row, style);
      else wordStyles.delete(row);
      changed = true;
    }
    if (changed) onChange();
    return true;
  }

  function recordWordStyles(label, before) {
    const after = readWordStyles(before.keys());
    if (before.size !== after.size ||
        JSON.stringify([...before]) === JSON.stringify([...after])) return;
    onEdit({ label, undo: () => setWordStyles(before), redo: () => setWordStyles(after) });
  }

  function setWordTiming(row, timing, preserveReview) {
    const [, start, end] = wordInputs(row);
    start.valueAsNumber = timing.start;
    end.valueAsNumber = timing.end;
    if (!preserveReview) row.dataset.review = "false";
    updateMarker(row);
  }

  function commitTiming(changes, { record = true, preserveReview = false } = {}) {
    if (!Array.isArray(changes) || !changes.length) {
      throw new Error("Select at least one timed word to edit.");
    }
    const available = new Map(timedRows(false).map(({ row }) => [row.dataset.timingId, row]));
    const checked = changes.map((change) => {
      const row = available.get(change?.id);
      if (!row) throw new Error("The selected words have changed. Select them again.");
      if (!validTiming(change)) throw new Error("Keep the word’s start and end inside the song.");
      available.delete(change.id);
      return { row, timing: change };
    });
    const edited = checked.filter(({ row, timing }) => {
      const current = values(row);
      return current.start !== timing.start || current.end !== timing.end;
    });
    if (!edited.length) return;
    const before = record ? captureEdit() : null;
    for (const { row, timing } of edited) setWordTiming(row, timing, preserveReview);
    onChange();
    if (record) recordEdit("Adjust lyric timing", before);
  }

  function hasUntimedWords() {
    return Array.from(body.rows, values).some((word) => !word.text || !validTiming(word));
  }

  function paintLineNumbers() {
    const numbers = lyricLineNumbers(lineWords(), duration);
    const editable = canEditLines();
    let previous = "";
    for (const row of body.rows) {
      const line = row.querySelector(".word-line");
      const number = numbers.get(values(row).line)?.toString() ?? "";
      if (line !== document.activeElement || line.value === line.dataset.number) line.value = number;
      line.dataset.number = number;
      line.readOnly = !editable;
      const startsLine = Boolean(number) && number !== previous;
      if (startsLine) row.dataset.lineStart = "true";
      else delete row.dataset.lineStart;
      const rowBreak = row.querySelector(".word-row-break");
      const hasBreak = row.dataset.breakBefore === "true";
      rowBreak.disabled = !editable || (!hasBreak && (startsLine || row === body.rows[0]));
      rowBreak.setAttribute("aria-pressed", String(hasBreak));
      rowBreak.setAttribute("aria-label", "Visual row break before " + wordInputs(row)[0].value.trim());
      previous = number;
    }
  }

  function lineWords() {
    return Array.from(body.rows, (row) => {
      const word = values(row);
      const id = row.dataset.timingId;
      return validTiming(word) ? { ...word, id } : { ...word, id, start: NaN, end: NaN };
    });
  }

  function lineEditPlan() {
    if (!selectedRow || !canEditLines()) return null;
    const primary = selectedRow.dataset.timingId;
    const selected = getSelectedWords();
    const ids = selected.includes(primary) ? selected : [primary];
    const words = lineWords();
    const settings = getSettings();
    return {
      ...planLyricSelectionGrouping(words, duration, settings, ids),
      join: planLyricJoin(words, duration, settings, ids),
    };
  }

  function refreshLineControls() {
    const selected = new Set(getSelectedWords());
    for (const row of body.rows) {
      if (row === selectedRow || selected.has(row.dataset.timingId)) row.dataset.selected = "true";
      else delete row.dataset.selected;
    }
    paintLineNumbers();
    const plan = lineEditPlan();
    for (const { action, button } of lineActions) button.disabled = !plan?.[action]?.length;
  }

  function applyLineChanges(changes, label) {
    if (!changes?.length) return;
    const after = new Map(changes.map(({ id, line }) => [id, String(line)]));
    const before = new Map(Array.from(body.rows).filter((row) => after.has(row.dataset.timingId))
      .map((row) => [row.dataset.timingId, row.dataset.line]));
    function restore(lines) {
      const rows = Array.from(body.rows).filter((row) => lines.has(row.dataset.timingId));
      if (rows.length !== lines.size) return false;
      for (const row of rows) row.dataset.line = lines.get(row.dataset.timingId);
      onChange();
      return true;
    }
    if (restore(after)) onEdit({ label, undo: () => restore(before), redo: () => restore(after) });
  }

  function editSelectedLine({ action, button, label }, moveFocus = true) {
    const multiple = getSelectedWords().length > 1;
    applyLineChanges(lineEditPlan()?.[action], label);
    if (moveFocus && button.disabled && !multiple) selectedRow?.querySelector(".word-line").focus({ preventScroll: true });
  }

  function toggleVisualRowBreak(row) {
    if (!row || row.querySelector(".word-row-break").disabled || !canEditLines()) return false;
    const before = captureEdit();
    if (row.dataset.breakBefore === "true") delete row.dataset.breakBefore;
    else row.dataset.breakBefore = "true";
    onChange();
    recordEdit("Change visual lyric row", before);
    return true;
  }

  function handleLineShortcut(event) {
    if (event.defaultPrevented || event.repeat || event.isComposing || event.altKey || event.ctrlKey || event.metaKey
      || event.shiftKey || event.target.isContentEditable || event.target.closest?.("input, textarea, select")) return;
    if (event.key.toLowerCase() === "l") {
      if (toggleVisualRowBreak(selectedRow)) event.preventDefault();
      return;
    }
    const action = lineActions.find(({ key }) => key === event.key);
    if (!action || action.button.disabled) return;
    event.preventDefault();
    editSelectedLine(action, false);
  }

  function planLineNumber(row, number) {
    return planLyricLineAssignment({
      words: lineWords(), selectedId: row.dataset.timingId, lineNumber: number,
      settings: { ...getSettings(), duration },
    });
  }

  function editLineNumber(row, input, showError = false) {
    const entered = input.value.trim();
    const previous = input.dataset.number ?? "";
    input.value = previous;
    if (!canEditLines() || entered === previous) return;
    const { changes, reason } = /^\d+$/.test(entered)
      ? planLineNumber(row, Number(entered)) : { reason: "Enter a whole line number." };
    if (reason && showError) {
      input.setCustomValidity(reason);
      input.reportValidity();
    }
    applyLineChanges(changes, "Change lyric line");
  }

  function markLineDrop(target) {
    if (dropTarget) delete dropTarget.row.dataset.lineDrop;
    dropTarget = target;
    if (target) target.row.dataset.lineDrop = target.action;
  }

  function lineDropAt(event) {
    const row = event.target.closest("tr");
    if (!row) return null;
    const sourceNumber = draggedRow.querySelector(".word-line").dataset.number;
    const number = row.querySelector(".word-line").dataset.number;
    if (number && number !== sourceNumber) return { row, action: "move", number: Number(number) };
    if (row !== draggedRow) return null;
    const { top, bottom, height } = row.getBoundingClientRect();
    const edge = Math.min(9, height / 4);
    const boundary = event.clientY - top <= edge ? row
      : bottom - event.clientY <= edge ? row.nextElementSibling : null;
    if (boundary?.querySelector(".word-line").dataset.number === sourceNumber) {
      return { row: boundary, action: "split" };
    }
    return null;
  }

  function planLineDrop(target) {
    if (target.action === "move") return planLineNumber(draggedRow, target.number).changes;
    return planLyricLineEdits(lineWords(), duration, getSettings(), target.row.dataset.timingId).split;
  }

  function finishLineDrag() {
    if (draggedRow) delete draggedRow.dataset.lineDragging;
    draggedRow = null;
    markLineDrop(null);
  }

  function selectWord(id, scroll = true, { extend = false, replace = false } = {}) {
    const row = selectedRow?.dataset.timingId === id ? selectedRow
      : Array.from(body.rows).find((item) => item.dataset.timingId === id) ?? null;
    if (row && scroll) row.scrollIntoView({ block: "center", inline: "nearest" });
    if (selectedRow === row && !extend && !replace) return;
    selectedRow = row;
    onSelection(row?.dataset.timingId ?? null, extend);
    refreshLineControls();
  }

  function showWordNotice(text, error = false) {
    wordNotice.textContent = text;
    wordNotice.hidden = !text;
    wordNotice.classList.toggle("error", error);
  }

  function insertAtPlayhead() {
    if (add.disabled) return;
    const text = entry.value.trim();
    if (!text) {
      showWordNotice("Type the lyric you want to add.", true);
      entry.focus();
      return;
    }
    const range = getRange();
    const time = playhead();
    const minimum = 1 / 30;
    if (!range || !Number.isFinite(time)) {
      showWordNotice("Load a song before adding a lyric at the playhead.", true);
      return;
    }
    let start = Math.max(time, range.start);
    let next = null;
    let previous = null;
    for (const item of timedRows(false)) {
      if (Math.min(range.end, item.word.start) - start >= minimum) {
        next = item;
        break;
      }
      start = Math.max(start, item.word.end);
      previous = item;
    }
    const end = Math.min(start + .3, range.end, next?.word.start ?? range.end);
    if (end - start < minimum) {
      showWordNotice("There’s no space before Out. Move the playhead back or extend the excerpt.", true);
      return;
    }
    const neighbors = [
      { line: next?.word.line, distance: (next?.word.start ?? Infinity) - end },
      { line: previous?.word.line, distance: start - (previous?.word.end ?? -Infinity) },
    ].filter((neighbor) => neighbor.line != null && neighbor.distance <= .45);
    const line = neighbors.sort((a, b) => a.distance - b.distance)[0]?.line ??
      Array.from(body.rows, (row) => values(row).line ?? -1).reduce((last, id) => Math.max(last, id), -1) + 1;
    const before = captureEdit();
    const row = appendWord({ text, start, end, line }, body.rows.length);
    if (next) next.row.before(row);
    entry.value = "";
    onChange();
    selectWord(row.dataset.timingId, false);
    seek(values(row).end);
    showWordNotice("Added at " + Number(start.toFixed(3)) + " s.");
    entry.focus({ preventScroll: true });
    row.scrollIntoView({ block: "nearest", inline: "nearest" });
    recordEdit("Add lyric", before);
  }

  add.addEventListener("click", insertAtPlayhead);
  for (const entry of lineActions) entry.button.addEventListener("click", () => editSelectedLine(entry));
  body.addEventListener("dragover", (event) => {
    if (!draggedRow || !canEditLines()) return;
    const target = lineDropAt(event);
    if (target && ((target.row === dropTarget?.row && target.action === dropTarget.action) || planLineDrop(target)?.length)) {
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
      if (target.row !== dropTarget?.row || target.action !== dropTarget.action) markLineDrop(target);
    } else {
      markLineDrop(null);
    }
  });
  body.addEventListener("dragleave", (event) => {
    if (draggedRow && !body.contains(event.relatedTarget)) markLineDrop(null);
  });
  body.addEventListener("drop", (event) => {
    if (!draggedRow || !dropTarget) return;
    const target = lineDropAt(event);
    const changes = target && canEditLines() ? planLineDrop(target) : null;
    finishLineDrag();
    if (changes?.length) {
      event.preventDefault();
      applyLineChanges(changes, target.action === "split" ? "Split lyric line" : "Change lyric line");
    }
  });
  body.addEventListener("keydown", (event) => {
    if ((event.key !== "Delete" && event.key !== "Backspace") || event.defaultPrevented || event.repeat || event.isComposing
      || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.target.isContentEditable || event.target.closest("input, textarea, select")) return;
    const id = event.target.closest("tr")?.dataset.timingId;
    if (id === undefined) return;
    const selected = getSelectedWords();
    if (deleteWords(selected.includes(id) ? selected : [id], { focus: "row" })) event.preventDefault();
  });
  entry.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.isComposing) return;
    event.preventDefault();
    insertAtPlayhead();
  });

  return { reset, read, readTimedWords, readDraft, commitTiming, deleteWords, hasUntimedWords,
    selectWord, refreshLineControls, readWordStyles, setWordStyles, recordWordStyles, copySelection, insertGroup,
    insertLines, handleLineShortcut, snapshot: captureEdit, restoreSnapshot: restoreEdit };
}
