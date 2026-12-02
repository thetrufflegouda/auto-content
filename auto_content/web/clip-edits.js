// The export renderer uses a continuous 30 fps picture timeline.
export const clipFPS = 30;
export const clipFrame = (seconds) => Math.round(seconds * clipFPS);
export const clipDragType = "application/x-auto-content-clip";

export function clipWithSource(cut, clip, placement = .5) {
  const room = Math.max(0, clip.duration - (cut.end - cut.start));
  return { ...cut, file: clip.id, source_start: Math.floor(placement * room * 1000) / 1000 };
}

// A seek needs a decodable frame to seed the renderer's last-frame hold.
function sourceTail(duration) {
  return Math.max(0, duration - Math.min(.1, duration / 2));
}

function continuationStart(cut, frame, duration) {
  if (cut.file === null) return 0;
  const source = cut.source_start + (frame - clipFrame(cut.start)) / clipFPS;
  return Math.max(0, Math.min(source, Math.max(cut.source_start, sourceTail(duration))));
}

export function fitClipPlan(cuts, footage, offset, duration) {
  const shift = clipFrame(offset);
  const frames = Math.max(1, clipFrame(duration));
  if (!shift && clipFrame(cuts.at(-1).end) === frames) return cuts;

  function slice(cut, start, end, localStart) {
    const seconds = footage.find(({ id }) => id === cut.file)?.duration ?? 0;
    // When a trim lands in an existing freeze, leave enough source to decode its last frame.
    return { ...cut, start: start / clipFPS, end: end / clipFPS,
      source_start: continuationStart(cut, localStart, seconds) };
  }

  const fitted = [];
  if (shift < 0) {
    const first = cuts[0];
    const end = Math.min(frames, -shift);
    const needed = -shift / clipFPS;
    if (end === frames || (first.file !== null && first.source_start < needed)) fitted.push(slice(first, 0, end, shift));
  }
  for (const cut of cuts) {
    const localStart = clipFrame(cut.start);
    const start = Math.max(0, localStart - shift);
    const end = Math.min(frames, clipFrame(cut.end) - shift);
    if (start >= end) continue;
    const edge = fitted.length ? start : 0;
    fitted.push(slice(cut, edge, end, edge + shift));
  }
  if (!fitted.length) fitted.push(slice(cuts.at(-1), 0, frames, shift));
  else if (fitted.at(-1).end < frames / clipFPS) {
    fitted.at(-1).end = frames / clipFPS;
  }
  return fitted;
}

export function splitClipPlan(cuts, footage, seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return null;
  const frame = clipFrame(seconds);
  const index = cuts.findIndex(({ start, end }) => clipFrame(start) < frame && frame < clipFrame(end));
  if (index < 0) return null;

  const cut = cuts[index];
  if (cut.file === null) return null;
  const duration = footage.get(cut.file)?.duration;
  if (!Number.isFinite(duration) || duration <= 0 || !Number.isFinite(cut.source_start) || cut.source_start < 0) return null;
  const sourceStart = cut.source_start + (frame - clipFrame(cut.start)) / clipFPS;
  if (sourceStart > sourceTail(duration) + 1e-9) {
    throw new RangeError("This split is too close to the end of the source footage or inside a held frame. Move the playhead earlier in the clip.");
  }

  const time = frame / clipFPS;
  const plan = cuts.slice();
  plan.splice(index, 1, { ...cut, end: time }, { ...cut, start: time, source_start: sourceStart });
  return { plan, index: index + 1, time };
}

export function deleteClip(cuts, index) {
  if (cuts[index]?.file == null) return null;
  let first = index;
  let last = index;
  while (cuts[first - 1]?.file === null) first -= 1;
  while (cuts[last + 1]?.file === null) last += 1;
  const gap = { file: null, start: cuts[first].start, end: cuts[last].end, source_start: 0 };
  return { plan: [...cuts.slice(0, first), gap, ...cuts.slice(last + 1)], index: null };
}

export function insertClipAt(cuts, footage, seconds, clip, { fillGap = false } = {}) {
  if (!Number.isFinite(seconds) || seconds < 0 || !clip?.id || !Number.isFinite(clip.duration) || clip.duration <= 0) return null;
  const start = clipFrame(seconds);
  const index = cuts.findIndex((cut) => clipFrame(cut.start) <= start && start < clipFrame(cut.end));
  if (index < 0) return null;
  const cut = cuts[index];
  if (fillGap && cut.file === null) {
    const plan = cuts.slice();
    plan[index] = { ...cut, file: clip.id, source_start: 0 };
    return { plan, index, time: cut.start };
  }
  const limit = clipFrame(cut.end);
  const end = Math.min(limit, start + Math.max(1, floorFrames(clip.duration)));
  const time = start / clipFPS;
  const plan = cuts.slice(0, index);
  if (start > clipFrame(cut.start)) plan.push({ ...cut, end: time });
  const inserted = plan.length;
  plan.push({ file: clip.id, start: time, end: end / clipFPS, source_start: 0 });
  if (end < limit) {
    plan.push({ ...cut, start: end / clipFPS,
      source_start: continuationStart(cut, end, footage.get(cut.file)?.duration ?? 0) });
  }
  plan.push(...cuts.slice(index + 1));
  return { plan, index: inserted, time };
}

function floorFrames(seconds) {
  return Math.floor(seconds * clipFPS + 1e-7);
}

export function editClipPlan(cuts, footage, { type, index, side }, delta, snap = null, step = 0) {
  const original = cuts[index];
  const deltaFrames = clipFrame(delta);
  const length = ({ start, end }) => clipFrame(end) - clipFrame(start);
  const result = (plan, selected = index, beat = null, movement = 0) => ({ plan, index: selected, beat, movement });
  if (!original || (original.file === null && type !== "roll")) return result(null);
  if (type === "trim") {
    const atStart = side === "start";
    const neighbor = cuts[index + (atStart ? -1 : 1)];
    const duration = footage.get(original.file)?.duration;
    if (neighbor?.file != null || !(duration > 0)) return result(null);
    const start = clipFrame(original.start);
    const end = clipFrame(original.end);
    const edge = atStart ? start : end;
    const extent = neighbor ? clipFrame(atStart ? neighbor.start : neighbor.end) : edge;
    const lower = atStart ? Math.max(extent, start - floorFrames(original.source_start)) : start + 1;
    const upper = atStart ? end - 1
      : Math.max(end, Math.min(extent, start + floorFrames(duration - original.source_start)));
    const frame = Math.max(lower, Math.min(upper, edge + deltaFrames));
    const snapped = snap?.(frame, lower, upper);
    const next = snapped?.frame ?? frame;
    const movement = next - edge;
    if (!movement) return result(null, index, snapped?.beat);
    const time = next / clipFPS;
    const trimmed = atStart
      ? { ...original, start: time, source_start: continuationStart(original, next, duration) }
      : { ...original, end: time };
    const gap = { file: null, start: (atStart ? extent : next) / clipFPS,
      end: (atStart ? next : extent) / clipFPS, source_start: 0 };
    const hasGap = next !== extent;
    const plan = cuts.slice();
    const first = index - (atStart && neighbor ? 1 : 0);
    const replacement = atStart ? (hasGap ? [gap, trimmed] : [trimmed])
      : (hasGap ? [trimmed, gap] : [trimmed]);
    plan.splice(first, neighbor ? 2 : 1, ...replacement);
    return result(plan, first + (atStart && hasGap ? 1 : 0), snapped?.beat, movement);
  }
  if (type === "reorder") {
    const center = (cut) => (clipFrame(cut.start) + clipFrame(cut.end)) / 2;
    const target = center(original) + delta * clipFPS;
    let destination = index;
    const direction = Math.sign(step || delta);
    while (direction && cuts[destination + direction]?.file != null) {
      const next = destination + direction;
      if (!step && direction * (target - center(cuts[next])) < 0) break;
      destination = next;
      if (step) break;
    }
    if (destination === index) return result(null);
    const order = cuts.slice();
    order.splice(index, 1);
    order.splice(destination, 0, original);
    let start = 0;
    return result(order.map((cut) => {
      const end = start + length(cut);
      const next = { ...cut, start: start / clipFPS, end: end / clipFPS };
      start = end;
      return next;
    }), destination);
  }

  const sourceBefore = (cut) => cut.file === null ? Infinity : floorFrames(cut.source_start);
  // A generated shot may already extend past the source and rely on frame padding.
  const sourceAfter = (cut) => cut.file === null ? Infinity
    : Math.max(0, floorFrames((footage.get(cut.file)?.duration ?? 0) - cut.source_start) - length(cut));
  if (type === "slip") {
    const amount = Math.max(-sourceBefore(original), Math.min(sourceAfter(original), deltaFrames));
    if (!amount) return result(null);
    const plan = cuts.slice();
    plan[index] = { ...original, source_start: original.source_start + amount / clipFPS };
    return result(plan, index, null, amount);
  }

  const sliding = type === "slide";
  const leftIndex = sliding ? index - 1 : index;
  const rightIndex = index + 1;
  const left = cuts[leftIndex];
  const right = cuts[rightIndex];
  if (!left || !right || (!sliding && left.file === null && right.file === null)) return result(null);
  const lower = -Math.min(length(left) - 1, sourceBefore(right));
  const upper = Math.min(length(right) - 1, sourceAfter(left));
  let amount = Math.max(lower, Math.min(upper, deltaFrames));
  let beat = null;
  const leading = clipFrame(left.end);
  const trailing = clipFrame(original.end);
  if (snap) {
    const edges = sliding ? [leading, trailing] : [leading];
    for (const edge of edges) {
      const candidate = snap(edge + amount, edge + lower, edge + upper);
      if (candidate && (beat === null || Math.abs(candidate.frame - edge - amount) < beat.gap)) {
        beat = { amount: candidate.frame - edge, time: candidate.beat, gap: Math.abs(candidate.frame - edge - amount) };
      }
    }
    if (beat) amount = beat.amount;
  }
  if (!amount) return result(null, index, beat?.time);
  const plan = cuts.slice();
  plan[leftIndex] = { ...left, end: (leading + amount) / clipFPS };
  plan[rightIndex] = { ...right, start: (trailing + amount) / clipFPS,
    source_start: right.file === null ? 0 : Math.max(0, right.source_start + amount / clipFPS) };
  if (sliding) plan[index] = { ...original, start: plan[leftIndex].end, end: plan[rightIndex].start };
  return result(plan, index, beat?.time, amount);
}
