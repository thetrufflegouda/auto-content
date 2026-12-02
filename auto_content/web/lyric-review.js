import { lyricLineNumbers, planLyricLineAssignment, planLyricLineEdits, planLyricWordGrouping } from "./lyric-phrases.js";

const $ = (id) => document.getElementById(id);
const wordInputs = (row) => row.querySelectorAll("input:not(.word-line)");

function hasTiming(word) {
  return Number.isFinite(word.start) && Number.isFinite(word.end) && word.end > word.start;
}

export function createLyricReview({
  timeInput, tableRow, onChange, seek, playhead, getRange,
  getSettings = () => ({}), canEditLines = () => true, canDelete = () => true,
  onSelection = () => {}, onEdit = () => {},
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
    { action: "previous", button: $("lyric-join-previous"), label: "Join previous lyric line" },
    { action: "separate", button: $("lyric-separate"), label: "Separate lyric word" },
    { action: "next", button: $("lyric-join-next"), label: "Join next lyric line" },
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
    const focusColumn = body.contains(focus) ? focus.closest("td")?.cellIndex : undefined;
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
    }
  }

  function recordEdit(label, before, after = captureEdit()) {
    if (JSON.stringify(before.rows) === JSON.stringify(after.rows)) return;
    onEdit({ label, undo: () => restoreEdit(before), redo: () => restoreEdit(after) });
  }

  function deleteWord(id, { focusRow = true } = {}) {
    if (!canDelete()) return false;
    const row = Array.from(body.rows).find((item) => item.dataset.timingId === id);
    if (!row) return false;
    const before = captureEdit();
    const neighbor = row.nextElementSibling || row.previousElementSibling;
    if (draggedRow === row || dropTarget?.row === row) finishLineDrag();
    row.remove();
    if (selectedRow === row) selectWord(neighbor?.dataset.timingId ?? null, false);
    onChange();
    if (focusRow) (neighbor?.querySelector(".word-delete") ?? entry).focus();
    recordEdit("Delete lyric", before);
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
    row.dataset.timingId = timingId;
    row.dataset.line = word.line ?? "";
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
    grip.title = "Drag into an adjacent line or to a word edge to split the line.";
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
    rowBreak.title = "Start a visual row here within the same lyric block";
    rowBreak.addEventListener("click", () => {
      if (rowBreak.disabled || !canEditLines()) return;
      const before = captureEdit();
      if (row.dataset.breakBefore === "true") delete row.dataset.breakBefore;
      else row.dataset.breakBefore = "true";
      onChange();
      recordEdit("Change visual lyric row", before);
    });
    wordCell.append(grip, text, rowBreak);
    const mark = document.createElement("span");
    mark.className = "word-timing";
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "word-delete";
    remove.textContent = "Delete";
    remove.setAttribute("aria-label", "Delete " + word.text.trim());
    remove.addEventListener("click", () => deleteWord(row.dataset.timingId));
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

  function setWordTiming(row, timing) {
    const [, start, end] = wordInputs(row);
    start.valueAsNumber = timing.start;
    end.valueAsNumber = timing.end;
    row.dataset.review = "false";
    updateMarker(row);
  }

  function commitTiming(changes) {
    if (!Array.isArray(changes) || changes.length < 1 || changes.length > 2) {
      throw new Error("Edit one word or a shared boundary between two words.");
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
    const before = captureEdit();
    for (const { row, timing } of edited) setWordTiming(row, timing);
    onChange();
    recordEdit("Adjust lyric timing", before);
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
    return planLyricWordGrouping(lineWords(), duration, getSettings(), selectedRow.dataset.timingId);
  }

  function refreshLineControls() {
    paintLineNumbers();
    const plan = lineEditPlan();
    for (const { action, button } of lineActions) button.disabled = !plan?.[action]?.length;
  }

  function applyLineChanges(changes, label) {
    if (!changes?.length) return;
    const before = captureEdit();
    const lines = new Map(changes.map(({ id, line }) => [id, String(line)]));
    for (const row of body.rows) {
      const line = lines.get(row.dataset.timingId);
      if (line !== undefined) row.dataset.line = line;
    }
    onChange();
    recordEdit(label, before);
  }

  function editSelectedLine({ action, button, label }) {
    applyLineChanges(lineEditPlan()?.[action], label);
    if (button.disabled) selectedRow?.querySelector(".word-line").focus({ preventScroll: true });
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

  function selectWord(id, scroll = true) {
    if (selectedRow?.dataset.timingId === id) return;
    const row = id == null ? null : Array.from(body.rows).find((item) => item.dataset.timingId === id) ?? null;
    if (selectedRow === row) return;
    if (selectedRow) delete selectedRow.dataset.selected;
    selectedRow = row;
    if (row) {
      row.dataset.selected = "true";
      if (scroll) row.scrollIntoView({ block: "nearest" });
    }
    refreshLineControls();
    onSelection(row?.dataset.timingId ?? null);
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
    selectWord(row.dataset.timingId);
    seek(start);
    showWordNotice("Added at " + Number(start.toFixed(3)) + " s.");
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
    if (event.key !== "Delete" || event.defaultPrevented || event.repeat || event.isComposing
      || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const row = event.target.closest(".word-delete")?.closest("tr");
    if (row && deleteWord(row.dataset.timingId)) event.preventDefault();
  });
  entry.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.isComposing) return;
    event.preventDefault();
    insertAtPlayhead();
  });

  return { reset, read, readTimedWords, readDraft, commitTiming, deleteWord, hasUntimedWords,
    selectWord, refreshLineControls, readWordStyles, setWordStyles, recordWordStyles };
}
