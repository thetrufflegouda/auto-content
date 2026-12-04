// The export renderer uses a continuous 30 fps picture timeline.
export const clipFPS = 30;
export const clipFrame = (seconds) => Math.round(seconds * clipFPS);
export const clipDragType = "application/x-auto-content-clip";

export function frameAlignedOut(start, end, shortest, longest) {
  const first = Math.ceil(shortest * clipFPS - 1e-7);
  const last = Math.floor(longest * clipFPS + 1e-7);
  // Very short recordings can have no frame boundary inside their legal excerpt span.
  if (first > last) return end;
  const frame = Math.min(last, Math.max(first, clipFrame(end - start)));
  return start + frame / clipFPS;
}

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

export function padClipPlan(cuts, start, songDuration) {
  const first = floorFrames(start);
  const origin = Math.max(0, start - first / clipFPS);
  const plan = [];
  addGap(plan, 0, first / clipFPS);
  for (const cut of cuts) {
    plan.push({ ...cut, start: (first + clipFrame(cut.start)) / clipFPS,
      end: (first + clipFrame(cut.end)) / clipFPS });
  }
  addGap(plan, plan.at(-1).end, clipFrame(songDuration - origin) / clipFPS);
  return { start: origin, cuts: plan };
}

function addGap(cuts, start, end) {
  if (end > start) cuts.push({ file: null, start, end, source_start: 0 });
}

export function findPasteStart(start, length, occupied, end) {
  if (!Number.isFinite(start) || !(length > 0)) return null;
  for (const span of occupied.slice().sort((first, second) => first.start - second.start)) {
    if (span.end <= start + timeTolerance) continue;
    if (start + length <= span.start + timeTolerance) break;
    start = span.end;
  }
  return start + length <= end + timeTolerance ? start : null;
}

export function pasteClipGroup(cuts, group, seconds, limit = cuts.at(-1)?.end) {
  if (!group.length || !Number.isFinite(seconds) || !Number.isFinite(limit)) return null;
  const shots = cuts.filter((cut) => cut.file !== null);
  const start = findPasteStart(Math.max(0, clipFrame(seconds)), clipFrame(group.at(-1).end),
    shots.map((cut) => ({ start: clipFrame(cut.start), end: clipFrame(cut.end) })), floorFrames(limit));
  if (start === null) return null;
  const inserted = group.map((cut) => ({ ...cut, start: (start + clipFrame(cut.start)) / clipFPS,
    end: (start + clipFrame(cut.end)) / clipFPS }));
  const selected = new Set(inserted);
  const indices = [];
  const plan = [];
  for (const cut of [...shots, ...inserted].sort((first, second) => first.start - second.start)) {
    addGap(plan, plan.at(-1)?.end ?? 0, cut.start);
    if (selected.has(cut)) indices.push(plan.length);
    plan.push(cut);
  }
  addGap(plan, plan.at(-1).end, cuts.at(-1).end);
  return { plan, indices, time: start / clipFPS };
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

export function deleteClips(cuts, indices) {
  const removed = new Set(indices.filter((index) => Number.isInteger(index) && cuts[index]?.file != null));
  if (!removed.size) return null;

  const plan = [];
  const blank = (index) => removed.has(index) || cuts[index]?.file === null;
  for (let index = 0; index < cuts.length;) {
    const first = index++;
    if (!blank(first)) {
      plan.push(cuts[first]);
      continue;
    }
    let replaced = removed.has(first);
    while (blank(index)) {
      replaced ||= removed.has(index);
      index += 1;
    }
    // Coalesce only gaps adjoining a deleted shot, leaving all other slots as authored.
    if (replaced) plan.push({ file: null, start: cuts[first].start, end: cuts[index - 1].end, source_start: 0 });
    else plan.push(...cuts.slice(first, index));
  }
  return { plan, index: null };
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

export function splitClipGaps(cuts, boundaries) {
  const edges = boundaries.map((time) => clipFrame(time) / clipFPS).sort((first, second) => first - second);
  return cuts.flatMap((cut) => {
    if (cut.file !== null) return [cut];
    const points = [cut.start, ...edges.filter((edge) => cut.start < edge && edge < cut.end), cut.end];
    return points.slice(1).map((end, index) => ({ ...cut, start: points[index], end }));
  });
}

function floorFrames(seconds) {
  return Math.floor(seconds * clipFPS + 1e-7);
}

const timeTolerance = 1e-9;

function joinedIntervals(items, direction) {
  const ordered = items.map(({ start, end }) => direction > 0 ? { start, end } : { start: -end, end: -start });
  ordered.sort((left, right) => left.start - right.start);
  const spans = [];
  for (const { start, end } of ordered) {
    const previous = spans.at(-1);
    if (previous && start <= previous.end + timeTolerance) previous.end = Math.max(previous.end, end);
    else spans.push({ start, end });
  }
  return spans;
}

export function findGapOffset(moving, fixed, { start, end }, delta, adjacentOnly = false) {
  const still = { offset: 0, lower: 0, upper: 0 };
  if (!moving.length || !Number.isFinite(delta) || !delta) return still;
  const direction = Math.sign(delta);
  // Reflect times for leftward movement so the search always advances.
  const selection = joinedIntervals(moving, direction);
  const obstacles = joinedIntervals(fixed, direction);
  const extent = (direction > 0 ? end : -start) - selection.at(-1).end;
  if (!Number.isFinite(extent) || extent <= timeTolerance ||
      selection[0].start < (direction > 0 ? start : -end) - timeTolerance) return still;

  function placement(offset) {
    let lower = 0;
    let upper = extent;
    let after = Infinity;
    let index = 0;
    for (const shot of selection) {
      while (obstacles[index]?.end <= shot.start + offset + timeTolerance) index += 1;
      const previous = obstacles[index - 1];
      const next = obstacles[index];
      if (previous) lower = Math.max(lower, previous.end - shot.start);
      if (next) {
        const edge = next.start - shot.end;
        const beyond = next.end - shot.start;
        // This pair blocks every position up to the exact point at which its edges touch again.
        if (edge < offset - timeTolerance) return { next: beyond };
        if (edge < upper) {
          upper = edge;
          after = beyond;
        } else if (edge === upper) {
          after = Math.max(after, beyond);
        }
      }
    }
    return { offset, lower: Math.min(lower, offset), upper: Math.max(upper, offset), after };
  }

  function firstOpening(offset) {
    while (offset <= extent + timeTolerance) {
      const candidate = placement(Math.min(offset, extent));
      if (candidate.next === undefined) return candidate;
      offset = candidate.next;
    }
    return null;
  }

  const origin = placement(0);
  const adjacent = origin.upper ?? 0;
  const target = Math.min(Math.abs(delta), adjacentOnly ? adjacent : extent);
  if (!target) return still;
  let chosen = placement(target);
  if (chosen.next !== undefined) {
    const nextOpening = adjacent ? firstOpening(origin.after) : null;
    if (adjacent && (!nextOpening || target < nextOpening.offset - timeTolerance)) {
      chosen = placement(adjacent);
    } else {
      chosen = firstOpening(chosen.next) ?? placement(adjacent);
    }
  }
  if (!chosen.offset) return still;
  return direction > 0
    ? { offset: chosen.offset, lower: chosen.lower, upper: chosen.upper }
    : { offset: -chosen.offset, lower: -chosen.upper, upper: -chosen.lower };
}

function moveClipPlan(cuts, index, indices, deltaFrames, snap, keyboard) {
  const selection = new Set(indices ?? [index]);
  const result = { plan: null, index, indices: [...selection], beat: null, movement: 0 };
  if (!Number.isFinite(deltaFrames) || !deltaFrames || !selection.has(index) ||
      [...selection].some((item) => !Number.isInteger(item) || cuts[item]?.file == null)) return result;

  const moving = [];
  const fixed = [];
  for (const [position, cut] of cuts.entries()) {
    if (cut.file === null) continue;
    const shot = { cut, position, start: clipFrame(cut.start), end: clipFrame(cut.end) };
    (selection.has(position) ? moving : fixed).push(shot);
  }
  const first = moving[0].start;
  const last = moving.at(-1).end;
  const duration = clipFrame(cuts.at(-1).end);
  const { offset, lower, upper } = findGapOffset(moving, fixed, { start: 0, end: duration }, deltaFrames, keyboard);
  if (!offset) return result;
  let movement = offset;
  let beat = null;
  if (snap) {
    // A beat can refine the placement only inside the same legal opening.
    let nearest = Infinity;
    for (const edge of [first, last]) {
      const candidate = snap(edge + offset, edge + lower, edge + upper);
      if (!candidate) continue;
      const amount = candidate.frame - edge;
      const gap = Math.abs(amount - offset);
      if (Number.isInteger(amount) && amount >= lower && amount <= upper && gap < nearest) {
        movement = amount;
        beat = candidate.beat;
        nearest = gap;
      }
    }
  }
  if (!movement) return { ...result, beat };

  const moved = moving.map(({ cut, position, start, end }) => ({
    cut: { ...cut, start: (start + movement) / clipFPS, end: (end + movement) / clipFPS },
    position, start: start + movement, end: end + movement,
  }));
  const shots = [...fixed, ...moved].sort((first, second) => first.start - second.start);
  const plan = [];
  const newPositions = new Map();
  let frame = 0;
  for (const { cut, position, start, end } of shots) {
    if (start > frame) plan.push({ file: null, start: frame / clipFPS, end: start / clipFPS, source_start: 0 });
    if (selection.has(position)) newPositions.set(position, plan.length);
    plan.push(cut);
    frame = end;
  }
  if (frame < duration) plan.push({ file: null, start: frame / clipFPS, end: duration / clipFPS, source_start: 0 });
  return { plan, index: newPositions.get(index), indices: [...newPositions.values()], beat, movement };
}

export function editClipPlan(cuts, footage, { type, index, side, indices }, delta, snap = null, step = 0) {
  const original = cuts[index];
  const deltaFrames = clipFrame(delta);
  if (type === "move") return moveClipPlan(cuts, index, indices, deltaFrames, snap, step);
  const length = ({ start, end }) => clipFrame(end) - clipFrame(start);
  const result = (plan, selected = index, beat = null, movement = 0) => ({ plan, index: selected, beat, movement });
  if (!original || (original.file === null && type !== "roll")) return result(null);
  if (type === "trim") {
    const atStart = side === "start";
    const neighbor = cuts[index + (atStart ? -1 : 1)];
    const adjoiningGap = neighbor?.file === null;
    const duration = footage.get(original.file)?.duration;
    if (!(duration > 0) || !Number.isFinite(deltaFrames)) return result(null);
    const start = clipFrame(original.start);
    const end = clipFrame(original.end);
    const edge = atStart ? start : end;
    // A real neighbor stays fixed. Trimming away from it opens a gap at the old edge.
    const extent = adjoiningGap ? clipFrame(atStart ? neighbor.start : neighbor.end) : edge;
    const lower = atStart ? Math.max(extent, start - floorFrames(original.source_start)) : start + 1;
    const upper = atStart ? end - 1
      : Math.max(end, Math.min(extent, start + floorFrames(duration - original.source_start)));
    const frame = Math.max(lower, Math.min(upper, edge + deltaFrames));
    if (frame === edge) return result(null);
    const candidate = snap?.(frame, lower, upper);
    const snapped = candidate && Number.isInteger(candidate.frame) && candidate.frame >= lower && candidate.frame <= upper
      ? candidate : null;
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
    const first = index - (atStart && adjoiningGap ? 1 : 0);
    const replacement = atStart ? (hasGap ? [gap, trimmed] : [trimmed])
      : (hasGap ? [trimmed, gap] : [trimmed]);
    plan.splice(first, adjoiningGap ? 2 : 1, ...replacement);
    return result(plan, first + (atStart && hasGap ? 1 : 0), snapped?.beat, movement);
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

export function replaceClipSpan(picture, generated, footage) {
  const first = Math.max(0, clipFrame(generated.start - picture.start));
  const last = Math.min(clipFrame(picture.cuts.at(-1).end), first + clipFrame(generated.cuts.at(-1)?.end));
  if (!(last > first)) throw new RangeError("The generated cuts must fit inside the song timeline.");

  const durations = new Map(footage.map(({ id, duration }) => [id, duration]));
  const before = [];
  const after = [];
  for (const cut of picture.cuts) {
    const start = clipFrame(cut.start);
    const end = clipFrame(cut.end);
    if (end <= first) before.push(cut);
    else if (start < first) before.push({ ...cut, end: first / clipFPS });

    if (start >= last) after.push(cut);
    else if (end > last) {
      after.push({ ...cut, start: last / clipFPS, source_start: continuationStart(cut, last, durations.get(cut.file) ?? 0) });
    }
  }
  const replacement = generated.cuts.flatMap((cut) => {
    const start = first + clipFrame(cut.start);
    const end = Math.min(last, first + clipFrame(cut.end));
    return start < end ? [{ ...cut, start: start / clipFPS, end: end / clipFPS }] : [];
  });
  const cuts = [...before, ...replacement, ...after];
  // Old and newly analyzed footage can use the same ID. Only the parked shots need relinking.
  const parkedIndices = cuts.flatMap((cut, index) =>
    cut.file !== null && (index < before.length || index >= before.length + replacement.length) ? [index] : []);
  return { start: picture.start, cuts, parkedIndices };
}
