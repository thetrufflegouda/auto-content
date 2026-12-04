import { clipFPS, clipFrame, editClipPlan } from "./clip-edits.js";

const timeTolerance = 1e-8;

function relocatePicture({ start, cuts }, current, offset, duration) {
  const indices = cuts.flatMap((cut, index) => cut.file !== null &&
    start + cut.start < current.end - timeTolerance && start + cut.end > current.start + timeTolerance
    ? [index] : []);
  const frames = clipFrame(offset);
  if (!indices.length || !frames) return { cutStart: start, cuts };

  const first = indices[0];
  const last = indices.at(-1);
  if (clipFrame(cuts[first].start) + frames < 0 ||
      start + (clipFrame(cuts[last].end) + frames) / clipFPS > duration + timeTolerance) {
    throw new RangeError("The moved clips must stay inside the song.");
  }
  const moved = editClipPlan(cuts, undefined, { type: "move", index: first, indices }, offset);
  // The clip move can find a nearby opening for a drag. The excerpt must use its requested offset.
  if (moved.movement !== frames) throw new RangeError("The moved excerpt would overlap other clips.");
  return { cutStart: start, cuts: moved.plan };
}

export function planExcerptRelocation({ current, next, duration, picture, cuts, words, coverage }) {
  const offset = next.start - current.start;
  const before = [];
  const after = [];
  const stationary = [];
  for (const { id, start, end } of words) {
    if (start < current.end && end > current.start) {
      const movedStart = start + offset;
      const movedEnd = end + offset;
      if (movedStart < -timeTolerance || movedEnd > duration + timeTolerance) {
        throw new RangeError("The moved lyrics must stay inside the song.");
      }
      before.push({ id, start, end });
      after.push({ id, start: Math.max(0, movedStart), end: Math.min(duration, movedEnd) });
    } else {
      stationary.push({ start, end });
    }
  }
  if (after.some((word) => stationary.some(({ start, end }) =>
    word.start < end - timeTolerance && word.end > start + timeTolerance))) {
    throw new RangeError("The moved excerpt would overlap other timed lyrics.");
  }
  let movedCoverage = coverage;
  if (coverage) {
    const first = Math.max(current.start, coverage.start);
    const last = Math.min(current.end, coverage.end);
    if (first < last) movedCoverage = { start: first + offset, end: last + offset };
  }
  return {
    before, after, coverage: movedCoverage,
    picture: picture?.cuts.length ? relocatePicture(picture, current, offset, duration)
      : cuts?.length ? { cutStart: next.start, cuts } : null,
  };
}
