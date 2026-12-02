const timeTolerance = 1e-8;

export function planExcerptRelocation({ current, next, duration, cuts, words, coverage }) {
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
    picture: cuts?.length ? { cutStart: next.start, cuts } : null,
  };
}
