import { groupLyricPhrases } from "./lyric-phrases.js";

const literalCharacters = { "<": "＜", ">": "＞", "{": "｛", "}": "｝", "\\": "＼" };
const styledSequence = /<\/?[a-zA-Z][\w:.-]*(?:\s+[^<>]*)?>|\{\s*\\[^{}]*\}|\\[Nnh](?![\p{L}\p{N}_])/gu;
const timingLine = /^\d+:\d+:\d+[,.]\d+\s*-->\s*\d+:\d+:\d+[,.]\d+/;

function normalizeText(text) {
  return text.replace(/[\s\p{Cc}]+/gu, " ").trim();
}

function plainText(text) {
  // Subtitle readers can interpret these sequences as formatting or as a new cue.
  const literal = text.replace(styledSequence, (sequence) =>
    sequence.replace(/[<>{}\\]/g, (value) => literalCharacters[value]));
  return timingLine.test(literal) ? literal.replace("-->", "--＞") : literal;
}

function timestamp(milliseconds) {
  const hours = String(Math.floor(milliseconds / 3_600_000)).padStart(2, "0");
  const minutes = String(Math.floor(milliseconds / 60_000) % 60).padStart(2, "0");
  const seconds = String(Math.floor(milliseconds / 1000) % 60).padStart(2, "0");
  const remainder = String(milliseconds % 1000).padStart(3, "0");
  return `${hours}:${minutes}:${seconds},${remainder}`;
}

export function serializeSrt(words, duration, aspect = "9:16") {
  if (!Array.isArray(words) || !Number.isFinite(duration)) return "";
  // Keep the final cue inside the excerpt, allowing for subtraction at exact milliseconds.
  const lastMillisecond = Math.floor(duration * 1000 + 1e-7);
  if (!Number.isSafeInteger(lastMillisecond) || lastMillisecond <= 0) return "";

  const cues = [];
  for (const phrase of groupLyricPhrases(words, duration, aspect, normalizeText)) {
    const start = Math.round(phrase[0].start * 1000);
    const lastWordEnd = phrase.reduce((latest, word) => Math.max(latest, word.end), 0);
    const end = Math.min(lastMillisecond, Math.round(lastWordEnd * 1000));
    if (end <= start) continue;
    const text = plainText(phrase.map((word) => word.text).join(" "));
    cues.push(`${cues.length + 1}\n${timestamp(start)} --> ${timestamp(end)}\n${text}\n`);
  }
  return cues.join("\n");
}
