import { frameAlignedOut } from "./clip-edits.js";

const $ = (id) => document.getElementById(id);
const initialLength = 20;
const placementLabels = { "range-in": "Set In point", "range-out": "Set Out point", "range-move": "Move excerpt" };
export const maximumExcerptLength = 120;

function savedRange(section) {
  return { start: section.start, end: section.start + section.duration, locked: false,
    inPlaced: true, outPlaced: true, placed: true };
}

export function createSongSource({ runJob, message, onSource, onRange, onEdit = () => {}, moveExcerpt = () => null }) {
  const audio = $("song-audio");
  const pathField = $("audio");
  const startField = $("start");
  const endField = $("end");
  const durationField = $("duration");
  const status = $("lyric-timeline-state");
  let song = null;
  let selection = null;
  let verifiedSection = null;
  let rangeContext = 0;
  let generation = 0;
  let pending = null;

  function current() {
    return song?.path === pathField.value.trim() ? song : null;
  }

  function renderFields(range = selection) {
    if (!range) {
      for (const field of [startField, endField, durationField]) field.value = "";
      return;
    }
    const { start, end } = range;
    startField.value = Number(start.toFixed(6));
    endField.value = Number(end.toFixed(6));
    durationField.value = Number((end - start).toFixed(3));
  }

  function checkedRange(next, duration) {
    const { start, end } = next;
    const shortest = Math.min(1, duration);
    if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end <= start ||
        end > duration + 1e-6 || end - start < shortest - 1e-6 ||
        end - start > maximumExcerptLength + 1e-6) {
      throw new Error("Set start and end inside the song. Select up to 120 seconds and at least one second when available.");
    }
    return { start, end: Math.min(end, duration) };
  }

  function updateRange(next, updateTimeline) {
    const previous = selection;
    selection = next ? { ...next } : null;
    try {
      updateTimeline?.();
    } catch (error) {
      selection = previous;
      throw error;
    }
    renderFields();
    if (selection) onRange(selection, previous?.start !== selection.start || previous?.end !== selection.end);
  }

  function setRange(next, placement = "range-move") {
    const source = current();
    if (!source) return false;
    const context = rangeContext;
    const { start, end } = checkedRange(next, source.duration);
    const previous = { ...selection };
    const inPlaced = previous.inPlaced || placement !== "range-out";
    const outPlaced = previous.outPlaced || placement !== "range-in";
    const out = outPlaced && placement !== "range-move"
      ? frameAlignedOut(start, end, Math.min(1, source.duration), Math.min(maximumExcerptLength, source.duration - start))
      : end;
    const updated = { start, end: out, locked: false, inPlaced, outPlaced, placed: inPlaced && outPlaced };
    const moving = placement === "range-move" && previous.placed && previous.start !== start &&
      Math.abs((end - start) - (previous.end - previous.start)) < 1e-7;
    const timeline = moving ? moveExcerpt(previous, updated) : null;
    updateRange(updated, timeline?.redo);
    if (previous.start !== start || previous.end !== out ||
        previous.inPlaced !== inPlaced || previous.outPlaced !== outPlaced) {
      const restore = (range, updateTimeline) => {
        if (current() !== source || rangeContext !== context) return false;
        updateRange(range, updateTimeline);
        return true;
      };
      onEdit({
        label: placementLabels[placement] ?? placementLabels["range-move"],
        undo: () => restore(previous, timeline?.undo),
        redo: () => restore(updated, timeline?.redo),
      });
    }
    return true;
  }

  function applySelection(section) {
    if (section && !current()) return;
    rangeContext += 1;
    if (section) {
      // The editor also calls this immediately after saving the active, analyzed recording.
      verifiedSection = { id: section.id, revision: section.revision };
      updateRange(savedRange(section));
    } else {
      updateRange(selection);
    }
  }

  function unload() {
    rangeContext += 1;
    song = selection = verifiedSection = null;
    audio.pause();
    audio.removeAttribute("src");
    audio.load();
    renderFields();
    onSource(null);
  }

  function bindSong(next, section, draft) {
    const restoredRange = draft?.range ? checkedRange(draft.range, next.duration) : null;
    const { inPlaced = false, outPlaced = false } = draft?.range || {};
    rangeContext += 1;
    song = next;
    verifiedSection = section ? { id: section.id, revision: section.revision } : null;
    selection = restoredRange ? { ...restoredRange, locked: false, inPlaced, outPlaced, placed: inPlaced && outPlaced }
      : section ? savedRange(section) : { start: 0, end: Math.min(initialLength, song.duration), locked: false,
        inPlaced: false, outPlaced: false, placed: false };
    renderFields();
  }

  function load(path, section = null, draft = null, { preserveCurrent = false } = {}) {
    const source = path.trim();
    if (pending?.path === source && pending.section?.id === section?.id &&
        pending.section?.revision === section?.revision && pending.draft?.revision === draft?.revision) {
      return pending.promise;
    }
    const request = { path: source, section, draft, token: ++generation };
    pending = null;
    if (!source) {
      unload();
      message(status, "");
      return Promise.resolve(null);
    }
    const verified = !section || (verifiedSection?.id === section.id && verifiedSection?.revision === section.revision);
    if (song?.path === source && verified && !draft) {
      applySelection(section);
      onSource(song);
      return Promise.resolve(song);
    }
    if (draft?.reusableSongId && song?.id === draft.reusableSongId && song.path === source) {
      bindSong(song, section, draft);
      onSource(song);
      return Promise.resolve(song);
    }

    pending = request;
    const previous = preserveCurrent ? song : null;
    if (!previous) unload();
    message(status, "Reading waveform and beats…");
    request.promise = (async () => {
      try {
        const isCurrent = () => generation === request.token && pathField.value.trim() === source;
        const saved = draft?.revision != null ? { draftRevision: draft.revision }
          : section ? { sectionId: section.id, sectionRevision: section.revision } : {};
        const completed = await runJob("/api/song", { audio: source, ...saved }, (stage) => {
          if (isCurrent()) message(status, stage);
        }, isCurrent);
        if (!completed || !isCurrent()) return null;
        const { id, result } = completed;
        bindSong({ ...result, id, path: source }, request.section, draft);
        audio.src = result.audioUrl;
        audio.load();
        message(status, result.warnings?.join(" ") || "");
        onSource(song);
        return song;
      } catch (error) {
        if (generation === request.token && pathField.value.trim() === source) {
          if (previous && song === previous) {
            pathField.value = previous.path;
            onSource(previous);
          } else if (song) unload();
          message(status, error.message, true);
        }
        return null;
      } finally {
        if (pending === request) pending = null;
      }
    })();
    return request.promise;
  }

  for (const field of [startField, endField]) {
    const place = () => {
      try {
        if (field === startField) setRange({ start: field.valueAsNumber, end: selection?.end }, "range-in");
        else setRange({ start: selection?.start, end: field.valueAsNumber }, "range-out");
      } catch (error) {
        renderFields();
        message($("lyric-timeline-notice"), error.message, true);
      }
    };
    field.addEventListener("change", place);
    field.addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      event.preventDefault();
      place();
    });
  }

  return { audio, current, range: () => current() ? selection : null, load, setRange, applySelection,
    showDraftRange: (range) => { if (!current()) renderFields(range); } };
}
