import { clipFPS } from "./clip-edits.js";

const literalCharacters = { "\\": "＼", "{": "｛", "}": "｝" };

export const captionOnsetFrame = (seconds) => Math.ceil(seconds * clipFPS - 1e-8);

export function captionWordText(original, letterCase) {
  const text = original.trim().replace(/\s+/g, " ").replace(/[\\{}]/g, (value) => literalCharacters[value]);
  if (letterCase === "lowercase") return text.toLowerCase();
  if (letterCase === "uppercase") return text.toUpperCase();
  return text;
}

export function groupLyricPhrases(words, duration, aspect, textForWord, { authoredRuns = false } = {}) {
  const phrases = [];
  const byLine = new Map();
  const limit = aspect === "9:16" ? 22 : 36;
  let automatic = null;
  let length = 0;
  for (const word of words.filter((item) => typeof item?.text === "string" &&
    Number.isFinite(item.start) && Number.isFinite(item.end))
    .sort((first, second) => first.start - second.start)) {
    const text = textForWord(word.text);
    const start = Math.max(0, word.start);
    const end = Math.min(duration, word.end);
    if (!text || end <= start) continue;
    const timed = { text, start, end, source: word };
    if (Number.isInteger(word.line)) {
      automatic = null;
      let authored = byLine.get(word.line);
      if (!authored || (authoredRuns && authored !== phrases.at(-1))) {
        authored = [];
        byLine.set(word.line, authored);
        phrases.push(authored);
      }
      authored.push(timed);
      continue;
    }
    const characters = Array.from(text).length;
    if (!automatic || automatic.length >= 7 || length + characters + 1 > limit ||
        start - automatic.at(-1).end > .45 || end - automatic[0].start > 3) {
      automatic = [];
      length = 0;
      phrases.push(automatic);
    }
    automatic.push(timed);
    length += characters + 1;
  }
  return phrases;
}

function authoredLine(word) {
  return Number.isSafeInteger(word?.line) && word.line >= 0 ? word.line : undefined;
}

function chronologicalLyricWords(words, duration) {
  return words.filter((word) => typeof word?.text === "string" && word.text.trim() &&
    Number.isFinite(word.start) && Number.isFinite(word.end) &&
    word.start >= 0 && word.end > word.start && word.end <= duration)
    .sort((first, second) => first.start - second.start);
}

export function lyricLineNumbers(words, duration = Infinity) {
  const numbers = new Map();
  for (const word of [...chronologicalLyricWords(words, duration), ...words]) {
    const line = authoredLine(word);
    if (line !== undefined && !numbers.has(line)) numbers.set(line, numbers.size + 1);
  }
  return numbers;
}

function contiguousLine(words, line) {
  const first = words.findIndex((word) => authoredLine(word) === line);
  const last = words.findLastIndex((word) => authoredLine(word) === line);
  return first < 0 || words.slice(first, last + 1).every((word) => authoredLine(word) === line);
}

export function planLyricLineAssignment({ words, selectedId, lineNumber, settings = {} }) {
  const reject = (reason) => ({ changes: null, reason });
  const duration = settings.duration ?? Infinity;
  const numbers = lyricLineNumbers(words, duration);
  const selected = words.find((word) => word?.id === selectedId);
  if (!selected || selectedId == null) return reject("Choose a lyric word first.");
  if (!Number.isSafeInteger(lineNumber) || lineNumber < 1 || lineNumber > numbers.size + 1) {
    return reject("Enter an existing line number or the next new line.");
  }
  const current = authoredLine(selected);
  const currentNumber = numbers.get(current);
  if (lineNumber === currentNumber) return { changes: [], reason: null };

  const timed = chronologicalLyricWords(words, duration);
  const selectedTimed = timed.includes(selected);
  const target = [...numbers.keys()][lineNumber - 1];
  let changes;
  if (target !== undefined) {
    if (currentNumber !== undefined && Math.abs(lineNumber - currentNumber) !== 1) {
      return reject("Move the word to a neighboring line.");
    }
    // Pending lyrics have no chronological position, so use their order in the lyric sheet.
    const order = selectedTimed && timed.some((word) => authoredLine(word) === target) ? timed : words;
    const index = order.indexOf(selected);
    if (![order[index - 1], order[index + 1]].some((word) => authoredLine(word) === target)) {
      return reject("Move a word at the boundary between the two lines.");
    }
    const moved = order.map((word) => word === selected ? { ...word, line: target } : word);
    if (!contiguousLine(moved, target)) return reject("Split the repeated line before moving this word.");
    changes = [{ id: selectedId, line: target }];
  } else {
    let fresh = 0;
    while (numbers.has(fresh)) fresh += 1;
    if (current === undefined) {
      changes = [{ id: selectedId, line: fresh }];
    } else if (currentNumber !== numbers.size) {
      return reject("Start a new line inside the last existing line.");
    } else if (selectedTimed) {
      const span = Number.isFinite(duration) ? duration : timed.reduce((latest, word) => Math.max(latest, word.end), 0);
      const plan = planLyricLineEdits(words, span, settings, selectedId);
      if (!plan.split) return reject(plan.splitReason ?? "Choose a word after the first word of the last line.");
      changes = plan.split;
    } else {
      const index = words.indexOf(selected);
      if (authoredLine(words[index - 1]) !== current) {
        return reject("Choose a word after the first word of the last line.");
      }
      changes = [];
      for (let next = index; authoredLine(words[next]) === current; next += 1) {
        const id = words[next].id;
        if (id == null) return reject("Could not identify a word in the selected line.");
        changes.push({ id, line: fresh });
      }
    }
  }

  const assignments = new Map(changes.map(({ id, line }) => [id, line]));
  const moved = words.map((word) => assignments.has(word?.id) ? { ...word, line: assignments.get(word.id) } : word);
  const assigned = assignments.get(selectedId);
  const movedTimed = chronologicalLyricWords(moved, duration);
  if (!contiguousLine(movedTimed, assigned) || (current !== undefined && !contiguousLine(movedTimed, current))) {
    return reject("Keep the words in each line together in time.");
  }
  const nextNumbers = lyricLineNumbers(moved, duration);
  const keptOrder = [...numbers.keys()].filter((line) => nextNumbers.has(line));
  const nextOrder = [...nextNumbers.keys()].filter((line) => numbers.has(line));
  if (keptOrder.some((line, index) => line !== nextOrder[index])) {
    return reject("Keep the lines in their existing order.");
  }
  if (target === undefined && nextNumbers.get(assigned) !== lineNumber) {
    return reject("Start the new line after the existing lines.");
  }
  return { changes, reason: null };
}

function assignLine(words, line) {
  return words.filter((word) => word.line !== line).map(({ id }) => ({ id, line }));
}

function reserveLine(used) {
  let line = 0;
  while (used.has(line)) line += 1;
  used.add(line);
  return line;
}

function sharedCaptionOnset(previous, next, excerptStart) {
  const origin = Number.isFinite(excerptStart) ? excerptStart : 0;
  const previousStart = next.start >= origin && previous.end > origin ? Math.max(previous.start, origin) : previous.start;
  return captionOnsetFrame(previousStart - origin) === captionOnsetFrame(next.start - origin);
}

export function planLyricWordGrouping(words, duration, settings, selectedId) {
  const result = { previous: null, separate: null, next: null };
  const selected = words.find((word) => word?.id === selectedId);
  if (selectedId == null || !selected) return result;

  const timed = chronologicalLyricWords(words, duration);
  const groups = groupLyricPhrases(timed, duration, settings.aspect,
    (text) => captionWordText(text, settings.letterCase), { authoredRuns: true })
    .map((phrase) => phrase.map(({ source }) => source));
  const groupIndex = groups.findIndex((group) => group.includes(selected));
  const currentLine = authoredLine(selected);
  const numbers = lyricLineNumbers(words, duration);
  const authored = currentLine === undefined ? [] : words.filter((word) => authoredLine(word) === currentLine);
  const group = groups[groupIndex] ?? (authored.length ? authored : [selected]);
  const position = group.indexOf(selected);

  const assignmentSettings = { ...settings, duration };
  function join(offset) {
    const target = groupIndex < 0 ? undefined : groups[groupIndex + offset];
    if (!target) {
      const number = numbers.get(currentLine);
      if (number === undefined) return null;
      const lineNumber = number + offset;
      const pendingLine = [...numbers.keys()][lineNumber - 1];
      if (pendingLine === undefined || (groupIndex >= 0 && timed.some((word) => authoredLine(word) === pendingLine))) {
        return null;
      }
      return planLyricLineAssignment({ words, selectedId, lineNumber, settings: assignmentSettings }).changes;
    }
    if (position !== (offset < 0 ? 0 : group.length - 1) ||
        group.some(({ id }) => id == null) || target.some(({ id }) => id == null)) return null;
    // Give an affected automatic group an ID so regrouping leaves the other words in their original run.
    const used = new Set(numbers.keys());
    const targetLine = authoredLine(target[0]) ?? reserveLine(used);
    if (timed.filter((word) => authoredLine(word) === targetLine).length > target.length) return null;
    const current = currentLine ?? reserveLine(used);
    const seeded = [...assignLine(group, current), ...assignLine(target, targetLine)];
    const assigned = new Map(seeded.map(({ id, line }) => [id, line]));
    const planned = words.map((word) => assigned.has(word?.id) ? { ...word, line: assigned.get(word.id) } : word);
    const lineNumber = lyricLineNumbers(planned, duration).get(targetLine);
    const { changes } = planLyricLineAssignment({ words: planned, selectedId, lineNumber, settings: assignmentSettings });
    return changes?.length ? [...seeded.filter(({ id }) => id !== selectedId), ...changes] : null;
  }

  result.previous = join(-1);
  result.next = join(1);
  if (group.length < 2 || group.some(({ id }) => id == null)) return result;
  // Do not assign the pending half of a partly timed line to a new run without knowing its placement.
  if (groupIndex >= 0 ? authored.length > group.length
    : authored.some((word) => timed.includes(word)) || !contiguousLine(words, currentLine)) return result;
  if (groupIndex >= 0 && (
    (group[position - 1] && sharedCaptionOnset(group[position - 1], selected, settings.excerptStart)) ||
    (group[position + 1] && sharedCaptionOnset(selected, group[position + 1], settings.excerptStart))
  )) return result;

  const used = new Set(numbers.keys());
  const isolated = reserveLine(used);
  const prefix = group.slice(0, position);
  const suffix = group.slice(position + 1);
  const prefixLine = currentLine ?? reserveLine(used);
  const suffixLine = prefix.length && suffix.length ? reserveLine(used) : prefixLine;
  result.separate = [
    ...assignLine(prefix, prefixLine),
    { id: selectedId, line: isolated },
    ...assignLine(suffix, suffixLine),
  ];
  return result;
}

export function planLyricSelectionGrouping(words, duration, settings, selectedIds) {
  if (selectedIds.length <= 1) return planLyricWordGrouping(words, duration, settings, selectedIds[0]);
  const selected = new Set(selectedIds);
  const ordered = [...new Set([...chronologicalLyricWords(words, duration), ...words])]
    .filter(({ id }) => selected.has(id));
  const result = {};
  for (const action of ["previous", "separate", "next"]) {
    let planned = words;
    const order = action === "next" ? [...ordered].reverse() : ordered;
    // Start at the relevant boundary so consecutive selected words can move together.
    for (const { id } of order) {
      const changes = planLyricWordGrouping(planned, duration, settings, id)[action];
      if (!changes?.length) continue;
      const assigned = new Map(changes.map((word) => [word.id, word.line]));
      planned = planned.map((word) => assigned.has(word.id) ? { ...word, line: assigned.get(word.id) } : word);
    }
    const changes = planned.flatMap(({ id, line }, index) => line === words[index].line ? [] : [{ id, line }]);
    result[action] = changes.length ? changes : null;
  }
  return result;
}

export function planLyricJoin(words, duration, settings, selectedIds) {
  const selected = new Set(selectedIds);
  if (selected.size < 2 || selected.has(null) || selected.has(undefined)) return [];
  const timed = chronologicalLyricWords(words, duration);
  const isSelected = ({ id }) => selected.has(id);
  const members = timed.filter(isSelected);
  if (new Set(members.map(({ id }) => id)).size !== selected.size || members.length !== selected.size ||
      timed.indexOf(members.at(-1)) - timed.indexOf(members[0]) + 1 !== members.length) return [];

  const groups = groupLyricPhrases(timed, duration, settings.aspect,
    (text) => captionWordText(text, settings.letterCase), { authoredRuns: true })
    .map((phrase) => phrase.map(({ source }) => source));
  const affected = groups.filter((group) => group.some(isSelected));
  const uniqueLine = (group) => {
    const line = authoredLine(group[0]);
    return groups.some((other) => other !== group && authoredLine(other[0]) === line) ? undefined : line;
  };
  if (affected.length === 1 && affected[0].length === members.length && uniqueLine(affected[0]) !== undefined) return [];

  const used = new Set(lyricLineNumbers(words, duration).keys());
  const changes = assignLine(members, reserveLine(used));
  for (const group of affected) {
    const prefix = group.slice(0, group.findIndex(isSelected));
    const suffix = group.slice(group.findLastIndex(isSelected) + 1);
    if (!prefix.length && !suffix.length) continue;

    // Keep the remainders as the same visible runs. A reused ID must not
    // link a leftover piece of the edited run to a distant caption.
    const line = uniqueLine(group);
    if (prefix.length) changes.push(...assignLine(prefix, line ?? reserveLine(used)));
    if (suffix.length) {
      const suffixLine = prefix.length || line === undefined ? reserveLine(used) : line;
      changes.push(...assignLine(suffix, suffixLine));
    }
  }
  return changes.some(({ id }) => id == null) ? [] : changes;
}

export function planLyricLineEdits(words, duration, settings, selectedId) {
  const result = { split: null, join: null, splitReason: null };
  if (selectedId == null || !Number.isFinite(duration) || duration <= 0) return result;
  const ready = words.filter((word) => word?.id != null && typeof word.text === "string" && word.text.trim() &&
    Number.isFinite(word.start) && Number.isFinite(word.end) &&
    word.start >= 0 && word.end > word.start && word.end <= duration);
  const phrases = groupLyricPhrases(ready, duration, settings.aspect,
    (text) => captionWordText(text, settings.letterCase), { authoredRuns: true });
  const phraseIndex = phrases.findIndex((phrase) => phrase.some(({ source }) => source.id === selectedId));
  if (phraseIndex < 0) return result;

  const current = phrases[phraseIndex];
  const previous = phrases[phraseIndex - 1];
  const currentLine = authoredLine(current[0].source);
  const previousLine = authoredLine(previous?.[0].source);
  const position = current.findIndex(({ source }) => source.id === selectedId);
  const readyWords = new Set(ready);
  const occupied = new Set();
  const untimed = new Map();
  for (const word of words) {
    const line = authoredLine(word);
    if (line === undefined) continue;
    occupied.add(line);
    if (word.id == null || readyWords.has(word)) continue;
    if (!untimed.has(line)) untimed.set(line, []);
    untimed.get(line).push(word);
  }
  function freeLine(start = 0) {
    while (occupied.has(start)) start += 1;
    return start;
  }

  const fresh = freeLine();
  const reentry = currentLine !== undefined &&
    phrases.slice(0, phraseIndex).some((phrase) => authoredLine(phrase[0].source) === currentLine);
  if (position > 0 || reentry) {
    const prior = position ? current[position - 1] : previous.at(-1);
    const selected = current[position];
    if (untimed.has(currentLine)) {
      result.splitReason = "Set timing for the rest of this line before splitting it.";
    } else if (sharedCaptionOnset(prior, selected, settings.excerptStart)) {
      result.splitReason = "These words start on the same video frame.";
    } else {
      const prefix = current.slice(0, position).map(({ source }) => source);
      const suffix = current.slice(position).map(({ source }) => source);
      result.split = [...assignLine(prefix, currentLine ?? freeLine(fresh + 1)), ...assignLine(suffix, fresh)];
    }
  }

  const singleRun = (line) => line === undefined ||
    phrases.filter((phrase) => authoredLine(phrase[0].source) === line).length === 1;
  // A legacy ID can appear in separate runs. Joining one run must not pull in a distant run.
  if (previous && singleRun(previousLine) && singleRun(currentLine)) {
    const line = previousLine ?? fresh;
    const members = [...previous, ...current].map(({ source }) => source);
    result.join = assignLine([...members, ...(untimed.get(currentLine) ?? [])], line);
  }
  return result;
}
