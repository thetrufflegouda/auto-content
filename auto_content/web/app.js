import { createLyricReview } from "./lyric-review.js";
import { createManualLyricPlacement } from "./manual-lyric-placement.js";
import { createBatchEditor } from "./batch.js";
import { createTimelineVersions } from "./timeline-versions.js";
import { createLyricBox } from "./lyric-box.js";
import { createLyricTimeline, savedLyricsDragType } from "./lyric-timeline.js";
import { paintPlatformGuide } from "./platform-guide.js";
import { createSongSource, maximumExcerptLength } from "./song-source.js";
import { createLiveLyrics, defaultLyricBox } from "./live-lyrics.js";
import { prepareExportCaptions } from "./export-captions.js";
import { localCaptionFace } from "./local-caption-font.js";
import { createClipPreview } from "./clip-preview.js";
import { createClipsBin } from "./clips-bin.js";
import { createFootageLookControls } from "./footage-look.js";
import { createLookPicker } from "./look-picker.js";
import { clipFPS, clipFrame, fitClipPlan, insertClipAt, padClipPlan, pasteClipGroup, replaceClipSpan,
  splitClipGaps } from "./clip-edits.js";
import { createTimingReview } from "./timing-review.js";
import { createDraftClient } from "./draft-client.js";
import { createEditHistory } from "./edit-history.js";
import { planExcerptRelocation } from "./excerpt-relocation.js";
import { editorProjectFingerprint, projectHasChanges } from "./project-changes.js";
import { captionOnsetFrame, captionWordText, groupLyricPhrases } from "./lyric-phrases.js";

const $ = (id) => document.getElementById(id);
const isMac = /Mac/.test(navigator.platform);
const mediaClockTolerance = 2e-6;
const fieldNames = ["aspect", "framing", "captions", "position", "accent", "font", "letterCase", "layout", "lineSpacing"];
const defaultSettings = {
  cutRhythm: "adaptive", every: 2, aspect: "9:16", framing: "fill", captions: "reveal",
  position: "top", accent: "#f5f7fa", font: "default", letterCase: "original", layout: "justify",
  lineSpacing: 1.25, textBlur: 0, textGrain: 0,
};
const styleDefaults = {
  textSize: 100, textTracking: 0, textStretchX: 100, textStretchY: 100,
  textOutline: 4, textOutlineColor: "#000000", textShadow: 2, textShadowAngle: 45,
  textShadowSoftness: 4, textShadowColor: "#000000", textGlow: 0, textGlowColor: "#f5f7fa",
  textBlur: 0, textGrain: 0, textMotion: "none", textMotionDuration: .22,
};
const wordAppearanceFields = ["font", "letterCase", "accent", ...Object.keys(styleDefaults)];
const wordStyleFields = [...wordAppearanceFields, "layout", "lineSpacing"];
const positiveCaptionFields = new Set(["textSize", "textStretchX", "textStretchY", "textMotionDuration", "lineSpacing"]);
const captionSliders = new Map();
const paragraphOptions = Array.from(document.querySelectorAll(".paragraph-options [data-layout]"));
const builtIns = [
  { id: "chorus", name: "Chorus cut", settings: defaultSettings },
  { id: "left-block", name: "Left lyric block", settings: { ...defaultSettings, layout: "left" } },
  { id: "wide-frame", name: "Wide-frame reveal", settings: { ...defaultSettings, framing: "fit", position: "middle" } },
  { id: "steady", name: "Plain lyrics", settings: { ...defaultSettings, captions: "plain" } },
  { id: "karaoke", name: "Karaoke highlight", settings: { ...defaultSettings, captions: "karaoke", accent: "#8be8c1" } },
  { id: "lowercase-block", name: "Lowercase block", settings: { ...defaultSettings, letterCase: "lowercase" } },
  { id: "editorial", name: "Editorial serif", settings: { ...defaultSettings, font: "Georgia", layout: "center", captions: "plain", accent: "#fff0dc", textMotion: "fade", textMotionDuration: .32 } },
  { id: "condensed", name: "Condensed title", settings: { ...defaultSettings, font: "Bahnschrift", letterCase: "uppercase", textStretchX: 80, textStretchY: 142, textMotion: "pop" } },
  { id: "neon", name: "Afterglow", settings: { ...defaultSettings, font: "Arial", accent: "#fff2fa", textOutline: 1, textGlow: 14, textGlowColor: "#f46bbb", textMotion: "blur" } },
  { id: "instrumental", name: "Instrumental", settings: { ...defaultSettings, captions: "off" } },
];

const state = {
  templates: [], videoLooks: [], sections: [], savedLyrics: [], busy: false, edit: null, output: null,
  recording: null, timelineSong: null, lyricsKey: null, lyricsCoverage: null, modelReady: false,
  styleOverrides: new Set(), lineSpacingSet: true, hasParkedUnnamedEdit: false,
};
const form = $("setup");
const clipsBin = createClipsBin({ onPick: pickBinClips, onPlace: placeClip, runJob });
const clipsPanel = clipsBin.panel;
let clipCatalogue = null;
let catalogueRequest = null;
let draftSource = null;
let retainedPlan = null;
let retainedFootage = null;
let restoringDraft = false;
let draftCueGeneration = 0;
let audioRecovery = false;
let clearDraftBinding = false;
let recoveryNote = "";
let workingSectionId = "";
let approvedSectionView = null;
let wordStyleScope = null;
let wordStyleGesture = null;
const copiedStyles = new Map();
let timelineClipboard = null;
let projectFootageLook;
let projectFootageGesture = null;
let videoStyleClip = null;
let saveLookType = "full";
let projectName = null;
let blankProject = null;
let projectBaseline = null;
let openingEditor = null;
let editorReady = false;
let projectRequestPoll = null;
let checkingProjectRequest = null;
const versionsChangedKey = "auto-content-versions-changed";
const draftClient = createDraftClient({ api, snapshot: captureDraft,
  onStatus: (text, error) => message($("draft-status"), text, error),
});
const editHistory = createEditHistory({ onChange: updateHistoryControls });
const lyrics = createLyricReview({
  timeInput, tableRow, onChange: lyricsChanged, seek: seekSong, playhead: sourceTime,
  onEdit: (edit) => editHistory.record("lyrics", edit),
  getRange: () => songSource.range(),
  getSettings: () => ({
    aspect: $("aspect").value, letterCase: wordStyleScope?.project.letterCase ?? $("letterCase").value,
    excerptStart: songSource.range()?.start ?? 0,
  }),
  canEditLines: () => !state.busy && Boolean(songSource.current()) &&
    (!selectedSection() || state.lyricsKey === currentLyricsKey()),
  canDelete: () => !state.busy && !restoringDraft,
  getSelectedWords: () => lyricTimeline.getStyleSelection(),
  onSelection: (id, extend) => {
    selectedLyricId = id;
    lyricTimeline.setSelectedWord(id, extend);
    syncBoxSample();
  },
});
const timelinePlay = $("lyric-timeline-play");
const timelineNotice = $("lyric-timeline-notice");
const songSource = createSongSource({
  runJob, message, onSource: syncSong, onRange: syncRange,
  onEdit: (edit) => editHistory.record("range", edit),
  moveExcerpt: prepareExcerptMove,
});
const liveLyrics = createLiveLyrics($("live-lyrics"));
const boxSample = createLiveLyrics($("lyric-box-sample"));
const clipPreview = createClipPreview({
  mount: $("clip-preview"), runJob,
  onStatus: (text, error) => message($("preview-note"), text, error),
});
const footageControls = createFootageLookControls($("footage-look"), changeVideoStyle);
let previewAnimation = 0;
let lookAudition = null;
let selectedLyricId = null;
let previewStart = null;
let previewPlan = null;
let cutLanePlan = null;
const lyricTimeline = createLyricTimeline({
  viewport: $("lyric-timeline-viewport"), track: $("lyric-timeline-track"),
  zoom: $("lyric-timeline-zoom"), zoomLabel: $("lyric-timeline-zoom-label"),
  snap: $("lyric-timeline-snap"), maximumRange: maximumExcerptLength,
  getTime: sourceTime, seek: seekSong, isPlaying: () => !songSource.audio.paused,
  onRangeChange: (range, placement) => songSource.setRange(range, placement),
  onCutsPreview: (cuts) => syncCutPlan(cuts),
  onCutsChange: commitCutTrack,
  onCutSelect: (index) => showVideoStyle(index, true),
  onClipStyleAction: editClipStyle,
  canPasteStyle: (type) => copiedStyles.has(type),
  onCopySelection: copyTimelineSelection,
  onPasteSelection: pasteTimelineSelection,
  canPasteSelection: (type) => timelineClipboard?.type === type && Boolean(songSource.range()?.placed),
  onClipDrop: placeClip,
  onSavedLyricsDrop: insertSavedLyrics,
  onLyricDraw: (start, end) => manualLyricPlacement.drawSpan(start, end),
  onWordSelect: (id) => {
    if (id !== null) $("inspector-lyrics").open = true;
    lyrics.selectWord(id);
  },
  onStyleSelection: (ids) => {
    showWordStyle(ids);
    if (ids.length && $("style-video-tab").getAttribute("aria-selected") === "true") {
      selectStyleTab($("style-type-tab"));
    }
    updateSavedLyricsControls();
    lyrics.refreshLineControls();
  },
  onStyleAction: editWordStyle,
  onWordDelete: (ids) => lyrics.deleteWords(ids, { focus: null }),
  onTimingChange: (changes) => {
    lyrics.commitTiming(changes);
    message(timelineNotice, "");
  },
  onError: (error) => message(timelineNotice, error.message, true),
});
const timingReview = createTimingReview({
  audio: songSource.audio,
  loopButton: $("lyric-timeline-loop"), speedSelect: $("lyric-timeline-speed"),
  getRange: () => {
    const range = songSource.range();
    return range?.placed && !manualLyricPlacement.isRecording() ? range : null;
  },
  getReady: () => !state.busy && sourceTime() !== null,
  onLoopChange: (range) => lyricTimeline.setReviewRange(range),
  onError: (error) => message(timelineNotice, error.message, true),
});
const manualLyricPlacement = createManualLyricPlacement({
  getRange: () => songSource.range(), getTime: sourceTime, getInputTime: (event) => timingReview.inputTime(event),
  getBeats: () => songSource.current()?.beats ?? [], pause: pauseMedia,
  play(start) {
    if (!seekSong(start, true)) throw new Error("Wait for the soundtrack to load before recording placement.");
    return songSource.audio.play();
  },
  setDrawMode: lyricTimeline.setLyricDrawMode,
  insert: lyrics.insertLines,
  onRecordMarkers: (markers) => lyricTimeline.setLyricRecordingMarkers(markers.map(({ start }) => start)),
  onRecordingChange: (recording) => {
    timingReview.update();
    $("audition-look").disabled = recording || state.busy || $("captions").value === "off";
    $("preview-enlarge").disabled = recording;
    if (isMac && recording) clipPreview.hold();
    if (isMac && !recording) paintPreview();
  },
  onError: (error) => message(timelineNotice, error.message, true),
});
const lyricBox = createLyricBox({
  getDefaultBox: () => defaultLyricBox(getSettings()),
  onChange: updateCaptionStyle,
  onEdit: (edit) => editHistory.record("box", edit),
  onVisibility: () => {
    if (lyricBox.visible()) pauseMedia();
    updatePreviewFrame();
    syncBoxSample();
    paintPreview();
  },
});
const exportLifetime = new AbortController();
window.addEventListener("pagehide", () => exportLifetime.abort(), { once: true });
const prepareCaptionLayer = (id, onProgress) => prepareExportCaptions(id, { onProgress, signal: exportLifetime.signal });
const batch = createBatchEditor({
  api, runJob, message, pausePlayback: pauseMedia, prepareExportCaptions: prepareCaptionLayer,
  onExportStatus: (text, error) => message($("batch-export-status"), text, error),
  flush: () => draftClient.flush(),
  chooseFolder: () => window.pywebview?.api?.choose_batch_export_folder?.(),
});
const versions = createTimelineVersions({
  api, saveEdit: () => draftClient.flush(),
  saveDraft: async () => await window.flushAutoContentDraft() ? draftClient.revision() : null,
  activate: activateVersion,
  setBusy: (busy) => {
    setBusy(busy);
    if (!busy && !restoringDraft) void refreshClipCatalogue();
  },
  markChanged: (revision) => {
    if (revision > 0) window.sessionStorage.setItem(versionsChangedKey, "true");
  },
  confirmDelete: confirmEditorAction,
  readySong: () => songSource.range()?.placed ? songSource.current() : null,
  pause: pauseMedia, message,
});
window.flushAutoContentDraft = () => draftClient.flush();
window.projectCloseState = projectCloseState;
window.saveProjectForClose = async () => {
  if (state.busy) {
    message($("status"), "Wait for the current operation to finish before saving the project.", true);
    return false;
  }
  return await saveProject() && projectCloseState() === "clean";
};
const lookPicker = createLookPicker({
  trigger: $("template-select"), dialog: $("look-picker"), groups: $("look-picker-groups"),
  apply: $("look-picker-apply"), cancel: $("look-picker-cancel"),
  onApply(template) {
    if (state.busy) return false;
    const section = selectedSection();
    finishWordStyleGesture();
    finishProjectFootageGesture();
    const before = JSON.stringify(getSettings());
    const previousLook = lookPicker.current().id;
    loadSettings({
      ...template.settings,
      ...(section ? {
        every: section.settings.every, cutRhythm: section.settings.cutRhythm ?? "fixed",
        position: $("position").value,
      } : cutRhythmSettings()),
    });
    const after = JSON.stringify(getSettings());
    const restore = (settings, look) => {
      loadSettings(JSON.parse(settings));
      lookPicker.setLooks(builtIns, state.templates, look);
    };
    if (before !== after || previousLook !== template.id) editHistory.record("look", {
      label: "apply look preset",
      undo: () => restore(before, previousLook), redo: () => restore(after, template.id),
    });
  },
});

function setBusy(busy) {
  if (busy) {
    finishWordStyleGesture();
    finishProjectFootageGesture();
  }
  state.busy = busy;
  if (busy && lookAudition !== null) setLookAudition(false);
  for (const field of form.elements) field.disabled = busy;
  form.setAttribute("aria-busy", String(busy));
  $("review").setAttribute("aria-busy", String(busy));
  for (const field of $("review").querySelectorAll("input, select, tbody button")) {
    field.disabled = busy || field.dataset.locked === "true";
  }
  batch.setBusy(busy);
  versions.setBusy(busy);
  clipsBin.setBusy(busy);
  for (const id of ["project-new", "project-open", "project-save"]) $(id).disabled = busy;
  lyricBox.setBusy(busy);
  lyricTimeline.setBusy(busy);
  updateInputMode();
  updateDraftRecovery();
}

function message(target, text, error = false) {
  target.textContent = text;
  target.hidden = !text;
  target.classList.toggle("error", error);
}

function updateHistoryControls() {
  const labels = editHistory.labels();
  for (const [direction, shortcut, verb] of [["undo", "Ctrl+Z", "Undo"], ["redo", "Ctrl+Shift+Z", "Redo"]]) {
    const button = $(direction + "-edit");
    const label = labels[direction];
    button.disabled = state.busy || restoringDraft || !label;
    button.title = label ? verb + " " + label + " (" + shortcut + ")" : verb + " (" + shortcut + ")";
  }
}

function applyHistory(direction) {
  finishWordStyleGesture();
  finishProjectFootageGesture();
  if (state.busy || restoringDraft || lyricBox.isEditing() || lyricTimeline.isEditing()
    || document.querySelector("dialog[open]")) return false;
  const label = editHistory.labels()[direction];
  if (!label) return false;
  pauseMedia();
  if (!editHistory[direction]()) return false;
  const action = direction === "undo" ? "Undid" : "Redid";
  message(timelineNotice, action + " " + label.toLowerCase() + ".");
  return true;
}

function rememberDraftSource() {
  const song = songSource.current();
  if (!song) return;
  const { start, end, inPlaced, outPlaced } = songSource.range();
  const section = selectedSection();
  const samePath = draftSource?.audio === song.path;
  draftSource = {
    audio: song.path, audioBound: true, range: { start, end, inPlaced, outPlaced },
    playhead: lookAudition?.returnTime ?? sourceTime() ?? (samePath ? draftSource.playhead : null),
    section: section ? { id: section.id, revision: section.revision } : null,
    lyricsCurrent: state.lyricsKey !== null && state.lyricsKey === currentLyricsKey(),
  };
  clearDraftBinding = false;
}

function captureDraft() {
  if (restoringDraft) return null;
  rememberDraftSource();
  const song = songSource.current();
  const edit = state.edit;
  return {
    audio: draftSource?.audio ?? $("audio").value.trim(),
    footage: retainedFootage ?? parseFootage($("footage").value), vocal: $("vocal-audio").value.trim(),
    range: draftSource?.range ?? null, playhead: draftSource?.playhead ?? null,
    lyrics: lyrics.readDraft(), lyricsCoverage: state.lyricsCoverage,
    lyricsCurrent: draftSource?.lyricsCurrent ?? false,
    lyricsMode: $("lyrics-mode").value, lyricsScope: lyricsScope(), lyricsText: $("lyrics-text").value,
    settings: getSettings(), section: draftSource?.section ?? null,
    ...(song?.id ? { songId: song.id } : clearDraftBinding ? { songId: null } : {}),
    ...(edit?.cuts.length ? { plan: { id: edit.id, cutStart: edit.cutStart, cuts: edit.cuts, footage: edit.sourceFootage } }
      : retainedPlan ? {} : { plan: null }),
  };
}

function updateDraftRecovery() {
  $("draft-recovery").hidden = state.busy || (!audioRecovery && !retainedPlan);
  $("draft-new").hidden = !audioRecovery;
  $("draft-recovery-note").textContent = recoveryNote || (audioRecovery
    ? "Relink the original song."
    : "Relink the original clips.");
}

function restoreLyricRows(rows, duration) {
  lyrics.reset(rows, duration, { preservePrecision: true });
  $("lyrics-note").textContent = rows.length
    ? "Word and line times are measured from the start of the song."
    : "Generate lyrics or add them at the playhead.";
  lyricTimeline.setWords(lyrics.readTimedWords());
}

async function restoreDraftMedia(revision, { audio = draftSource?.audio, footage, reusableSongId } = {}) {
  const original = draftSource;
  let song = songSource.current();
  if (audioRecovery) {
    const cueGeneration = ++draftCueGeneration;
    $("audio").value = audio || original.audio;
    const source = song;
    song = await songSource.load($("audio").value, selectedSection(), {
      revision: original.audioBound ? revision : null, range: original.range,
      reusableSongId,
    });
    if (!song) {
      songSource.showDraftRange(original.range);
      return;
    }
    audioRecovery = false;
    state.recording = song.path;
    state.lyricsKey = original.lyricsCurrent ? currentLyricsKey() : null;
    const range = songSource.range();
    draftSource = { ...original, audio: song.path, audioBound: true, range };
    if (song === source) lyricTimeline.setRange(range);
    else restoreLyricRows(lyrics.readDraft(), song.duration);
    const cue = () => {
      if (songSource.current() === song && cueGeneration === draftCueGeneration &&
          seekSong(original.playhead ?? range.start)) {
        lyricTimeline.revealPlayhead();
      }
    };
    if (songSource.audio.readyState) cue();
    else songSource.audio.addEventListener("loadedmetadata", cue, { once: true });
    updateReviewInfo(lyrics.readTimedWords().length);
    syncLiveLyrics();
  }
  if (!song || !retainedPlan) return;
  try {
    const opened = await runJob("/api/draft/resume", { revision, songId: song.id, ...(footage?.length ? { footage } : {}) },
      (text) => message($("status"), text));
    const { id, result } = opened;
    const sourceFootage = result.restoredFootage || retainedPlan.footage;
    if (result.restoredFootage) $("footage").value = sourceFootage.join(" | ");
    const section = selectedSection();
    editHistory.discard("cuts");
    state.edit = { id, ...result, sourceFootage, cutSource: currentCutSource(song.path, sourceFootage),
      sectionId: section?.id ?? null, sectionRevision: section?.revision };
    retainedPlan = null;
    retainedFootage = null;
    recoveryNote = "";
    message($("status"), "");
    showWarnings(result.warnings || []);
    syncCutPlan();
  } catch (error) {
    recoveryNote = error.message;
    message($("status"), "");
  }
}

async function retryDraft(replacements) {
  if (state.busy || (!audioRecovery && !retainedPlan)) return;
  setBusy(true);
  try {
    if (!await draftClient.flush()) return;
    restoringDraft = true;
    await restoreDraftMedia(draftClient.revision(), replacements);
  } finally {
    restoringDraft = false;
    setBusy(false);
    draftClient.queue();
  }
}

function replacementFootage() {
  const footage = parseFootage($("footage").value);
  if (retainedPlan && JSON.stringify(footage) !== JSON.stringify(retainedFootage)) return footage;
}

async function startNewDraft() {
  if (!audioRecovery || state.busy) return;
  if (!await confirmEditorAction(
    "Start a new edit and clear the current timeline? Save a project first to keep this edit.", "Start new edit",
  )) return;
  if (state.busy || !audioRecovery || !await draftClient.flush()) return;
  editHistory.clear();
  draftSource = retainedPlan = retainedFootage = null;
  audioRecovery = false;
  clearDraftBinding = true;
  recoveryNote = "";
  state.lyricsKey = state.lyricsCoverage = state.edit = state.output = state.recording = null;
  for (const id of ["audio", "footage", "vocal-audio", "lyrics-text"]) $(id).value = "";
  $("lyrics-mode").value = "auto";
  $("lyrics-scope-song").checked = true;
  showSections();
  restoreLyricRows([], 0);
  lyricBox.load(null);
  loadSettings(defaultSettings);
  await songSource.load("");
  draftClient.queue();
}

async function restoreDraft({ revision, draft, projectSections, hasParkedUnnamedEdit, reusableSongId, activeDraftName }) {
  versions.setActiveName(activeDraftName);
  state.sections = projectSections;
  state.hasParkedUnnamedEdit = hasParkedUnnamedEdit;
  if (!draft) { draftClient.start(revision); return; }
  restoringDraft = true;
  try {
    draftCueGeneration += 1;
    pauseMedia();
    manualLyricPlacement.cancel();
    editHistory.clear();
    state.edit = state.output = state.recording = state.lyricsKey = null;
    draftSource = retainedPlan = retainedFootage = approvedSectionView = null;
    recoveryNote = "";
    audioRecovery = Boolean(draft.audio);
    clearDraftBinding = false;
    message($("status"), "");
    message(timelineNotice, "");
    clipsBin.setStatus("");
    showWarnings([]);
    const savedSection = sectionById(draft.section?.id);
    const section = savedSection?.revision === draft.section?.revision ? savedSection : null;
    showSections(section?.id, { untitled: !draft.section && projectSections.length > 0 });
    $("audio").value = draft.audio;
    $("footage").value = draft.footage.join(" | ");
    $("vocal-audio").value = draft.vocal;
    $("lyrics-mode").value = draft.lyricsMode;
    $(draft.lyricsScope === "excerpt" ? "lyrics-scope-excerpt" : "lyrics-scope-song").checked = true;
    $("lyrics-text").value = draft.lyricsText;
    lyricBox.load(draft.settings.lyricBox);
    lookPicker.setLooks(builtIns, state.templates, builtIns[0].id);
    loadSettings(draft.settings);
    state.lyricsCoverage = draft.lyricsCoverage;
    const song = songSource.current();
    const duration = reusableSongId && song?.id === reusableSongId ? song.duration
      : draft.lyrics.reduce((last, { start, end }) => Math.max(last, start ?? 0, end ?? 0),
        Math.max(draft.range?.end ?? 0, draft.playhead ?? 0));
    restoreLyricRows(draft.lyrics, duration);
    draftSource = { audio: draft.audio, audioBound: draft.audioBound, range: draft.range, playhead: draft.playhead,
      section: section ? draft.section : null, lyricsCurrent: draft.lyricsCurrent };
    retainedPlan = draft.plan;
    retainedFootage = retainedPlan ? draft.footage : null;
    updateDraftRecovery();
    if (draft.audio) await restoreDraftMedia(revision, { reusableSongId });
    else await songSource.load("");
    if (draft.section && !section) {
      message($("status"), "The saved song section changed. This draft is open as a new section with its own edits.");
    }
  } finally {
    restoringDraft = false;
    draftClient.start(revision);
  }
}

function setEngineStatus(text, warning = false) {
  const badge = $("engine-state");
  badge.classList.toggle("warning", warning);
  badge.lastChild.textContent = text;
}

async function api(path, payload, { signal } = {}) {
  const response = await fetch(path, payload === undefined ? { signal } : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal,
  });
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.error || "The local app could not complete that action.");
    error.status = response.status;
    throw error;
  }
  return result;
}

async function runJob(path, payload, onStage, isCurrent) {
  const { id } = await api(path, payload);
  if (id === null) return { id, result: null };
  const pollDelay = path === "/api/clip" || path === "/api/draft/resume" ? 100 : 400;
  return waitForJob(id, pollDelay, onStage, isCurrent);
}

async function waitForJob(id, pollDelay, onStage = (stage) => message($("status"), stage), isCurrent = () => true) {
  while (isCurrent()) {
    const job = await api("/api/jobs/" + encodeURIComponent(id));
    if (job.status === "cancelled") return null;
    if (job.status === "error") throw new Error(job.error || "The local job failed.");
    if (job.status === "done") return { id, result: job.result };
    onStage?.(job.stage || "Working locally…");
    await new Promise((resolve) => setTimeout(resolve, pollDelay));
  }
  return null;
}

async function offerLyricModel() {
  const dialog = $("lyric-model-dialog");
  dialog.returnValue = "later";
  const install = await new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "install"), { once: true });
    dialog.showModal();
  });
  if (install) {
    setBusy(true);
    pauseMedia();
    message($("status"), "Preparing the local lyric generator…");
  }
  try {
    if (!install) {
      await api("/api/model/setup", { install });
      return false;
    }
    await runJob("/api/model/setup", { install });
    state.modelReady = true;
    setEngineStatus("Local engine");
    message($("status"), "Auto Lyric Generator installed.");
    return true;
  } catch (error) {
    message($("status"), error.message, true);
    return false;
  } finally {
    if (install) setBusy(false);
  }
}

function showCaptionControl(control) {
  const unit = control.dataset.effectUnit;
  if (unit) {
    const editor = captionSliders.get(control.id)?.editor;
    if (editor && editor !== document.activeElement) editor.value = control.value;
    control.setAttribute("aria-valuetext", `${control.value} ${unit}`);
  }
  if (control.id === "layout") showParagraphAlignment();
  if (control.id === "accent") $("type-fill-value").value = control.value.toUpperCase();
}

function showParagraphAlignment() {
  const value = $("layout").value;
  for (const option of paragraphOptions) {
    option.hidden = option.dataset.layout === "" && $("layout-project").hidden;
    option.setAttribute("aria-pressed", String(option.dataset.layout === value));
  }
}

function setCaptionControl(control, value) {
  const slider = captionSliders.get(control.id);
  if (slider) {
    control.min = String(Math.min(slider.minimum, value));
    control.max = String(Math.max(slider.maximum, value));
  }
  control.value = String(value);
  showCaptionControl(control);
}

function loadSettings(settings) {
  showProjectStyle();
  const values = { ...defaultSettings, ...settings };
  const rhythm = $("cut-rhythm");
  const mode = settings.cutRhythm ?? (Object.hasOwn(settings, "every") ? "fixed" : "adaptive");
  const interval = mode === "adaptive" ? "adaptive" : String(values.every);
  rhythm.querySelector("[data-custom-interval]")?.remove();
  if (!Array.from(rhythm.options).some(({ value }) => value === interval)) {
    const option = new Option("Every " + interval + " beats", interval);
    option.dataset.customInterval = "";
    rhythm.add(option);
  }
  rhythm.value = interval;
  ensureFontOption(values.font);
  for (const field of fieldNames) setCaptionControl($(field), values[field]);
  state.styleOverrides.clear();
  for (const [field, fallback] of Object.entries(styleDefaults)) {
    const control = $(field);
    setCaptionControl(control, settings[field] ?? fallback);
    if (Object.hasOwn(settings, field)) state.styleOverrides.add(field);
  }
  state.lineSpacingSet = Object.hasOwn(settings, "lineSpacing");
  projectFootageLook = settings.footageLook;
  showVideoStyle(null);
  clipPreview.setLook(projectFootageLook);
  flagChanged();
  updatePreviewFrame();
}

function cutRhythmSettings() {
  const value = $("cut-rhythm").value;
  return value === "adaptive" ? { cutRhythm: "adaptive", every: defaultSettings.every }
    : { cutRhythm: "fixed", every: Number(value) };
}

function getSettings() {
  const values = Object.fromEntries(fieldNames.map((name) => [name, $(name).value]));
  const project = wordStyleScope?.project;
  if (project) {
    for (const name of ["font", "letterCase", "accent", "layout"]) values[name] = project[name];
  }
  const style = Object.fromEntries(Array.from(state.styleOverrides, (name) =>
    [name, project?.[name] ?? captionControlValue(name)]));
  const spacing = project?.lineSpacing ?? $("lineSpacing").valueAsNumber;
  return {
    ...values, ...cutRhythmSettings(),
    lineSpacing: state.lineSpacingSet && Number.isFinite(spacing) && spacing > 0 ? spacing : undefined,
    ...style, lyricBox: lyricBox.get(), footageLook: projectFootageLook,
  };
}

function ensureFontOption(family) {
  const font = $("font");
  if (!Array.from(font.options).some(({ value }) => value === family)) {
    font.add(new Option(family + " · unavailable", family));
  }
}

function captionControlValue(name) {
  const control = $(name);
  if (control.type !== "number" && control.type !== "range") return control.value;
  const number = control.valueAsNumber;
  if (!validCaptionNumber(control)) {
    return styleDefaults[name] ?? defaultSettings[name];
  }
  return name === "textBlur" || name === "textGrain" ? Math.round(number) : number;
}

function validCaptionNumber(control, name = control.id) {
  const value = control.valueAsNumber;
  return Number.isFinite(value) && !control.validity.rangeUnderflow && !control.validity.rangeOverflow
    && (!positiveCaptionFields.has(name) || value > 0);
}

function projectWordStyle() {
  return wordStyleScope?.project ?? Object.fromEntries(wordStyleFields.map((name) =>
    [name, captionControlValue(name)]));
}

function showWordStyleControls(style) {
  ensureFontOption(style.font);
  const inheritedLayout = $("layout-project");
  inheritedLayout.hidden = !wordStyleScope;
  inheritedLayout.disabled = inheritedLayout.hidden;
  for (const name of wordStyleFields) {
    setCaptionControl($(name), style[name]);
  }
}

function finishWordStyleGesture() {
  if (!wordStyleGesture) return;
  const { before } = wordStyleGesture;
  wordStyleGesture = null;
  lyrics.recordWordStyles("Change word style", before);
}

function showProjectStyle() {
  if (!wordStyleScope) return;
  finishWordStyleGesture();
  const { project } = wordStyleScope;
  wordStyleScope = null;
  showWordStyleControls(project);
  $("inspector-style").removeAttribute("data-word-style");
  $("word-style-scope").hidden = true;
}

function showWordStyle(ids, open = false) {
  finishWordStyleGesture();
  const overrides = [...lyrics.readWordStyles(ids).values()];
  if (!ids.length || overrides.length !== ids.length || overrides.some((style) => !style)) {
    showProjectStyle();
    return;
  }
  const project = projectWordStyle();
  wordStyleScope = { ids: [...ids], project };
  showWordStyleControls({ ...project, ...overrides[0], layout: overrides[0].layout ?? "" });
  const panel = $("inspector-style");
  panel.dataset.wordStyle = "true";
  $("word-style-scope").hidden = false;
  const mixed = overrides.some((style) => wordAppearanceFields.some((name) =>
    (style[name] ?? project[name]) !== (overrides[0][name] ?? project[name]))
    || style.layout !== overrides[0].layout || style.lineSpacing !== overrides[0].lineSpacing);
  $("word-style-label").textContent = ids.length === 1 ? "Word style"
    : ids.length + " selected words" + (mixed ? " · mixed styles" : "");
  if (document.querySelector('.style-tabs [data-project-style][aria-selected="true"]')) selectStyleTab($("style-type-tab"));
  if (open) {
    panel.open = true;
    panel.closest(".inspector-scroll").scrollTop = 0;
  }
}

function copySeparateStyle(type, style) {
  copiedStyles.set(type, structuredClone(style));
  message(timelineNotice, "Style copied.");
}

function editWordStyle(action, ids) {
  if (state.busy || !ids.length) return;
  finishWordStyleGesture();
  const before = lyrics.readWordStyles(ids);
  if (before.size !== ids.length) return;
  if (action === "copy" || action === "paste") {
    const id = ids[0];
    const style = before.get(id);
    if (!style) return;
    if (action === "copy") {
      copySeparateStyle("lyrics", style);
      return;
    }
    const copied = copiedStyles.get("lyrics");
    if (!copied || !lyrics.setWordStyles(new Map([[id, structuredClone(copied)]]))) return;
    lyrics.recordWordStyles("Paste word style", before);
    showWordStyle([id], true);
    return;
  }
  const project = projectWordStyle();
  const appearance = Object.fromEntries(wordAppearanceFields.map((name) => [name, project[name]]));
  const after = new Map(Array.from(before, ([id, style]) =>
    [id, action === "separate" ? style ?? appearance : undefined]));
  if (!lyrics.setWordStyles(after)) return;
  lyrics.recordWordStyles(action === "separate" ? "Separate word style" : "Return to project style", before);
  if (action === "separate") showWordStyle(ids, true);
  else showProjectStyle();
}

function applyWordStyleControl(name) {
  if (!wordStyleScope) return false;
  const control = $(name);
  if (control.type === "number" && !validCaptionNumber(control)) return true;
  if (wordStyleGesture?.name !== name) {
    finishWordStyleGesture();
    wordStyleGesture = { name, before: lyrics.readWordStyles(wordStyleScope.ids) };
  }
  const value = captionControlValue(name);
  const current = lyrics.readWordStyles(wordStyleScope.ids);
  lyrics.setWordStyles(new Map(Array.from(current, ([id, style]) => {
    const after = { ...style, [name]: value };
    if (name === "layout" && value === "") delete after.layout;
    return [id, Object.keys(after).length ? after : undefined];
  })));
  return true;
}

function showFontFamilies(families) {
  const select = $("font");
  const selected = select.value || "default";
  const names = Array.isArray(families) ? families : [];
  const common = new Set(["Arial", "Arial Narrow", "Bahnschrift", "Consolas", "Georgia", "Segoe UI"]);
  const featured = document.createElement("optgroup");
  featured.label = "Featured";
  const installed = document.createElement("optgroup");
  installed.label = "Installed fonts";
  for (const name of names) {
    (common.has(name) ? featured : installed).append(new Option(name, name));
  }
  select.replaceChildren(new Option("Default · Arial Bold", "default"), featured, installed);
  if (!Array.from(select.options).some(({ value }) => value === selected)) {
    select.add(new Option(selected + " · unavailable", selected));
  }
  select.value = selected;
}

function currentLyricWords(singleWord = false) {
  const rows = Array.from($("words").rows);
  const selected = rows.find((row) => row.dataset.timingId === selectedLyricId) || rows[0];
  if (selected) {
    const line = selected.dataset.line;
    const members = line && !singleWord ? rows.filter((row) => row.dataset.line === line) : [selected];
    const styles = lyrics.readWordStyles(members.map((row) => row.dataset.timingId));
    const words = members.map((row) => ({
      text: row.querySelector(".word-text").value.trim(), breakBefore: row.dataset.breakBefore === "true",
      styleOverride: styles.get(row.dataset.timingId),
    }))
      .filter(({ text }) => text);
    if (words.length) return words;
  }
  const text = $("lyrics-text").value.split(/\r?\n/).map((line) => line.trim()).find(Boolean) || "the words build here";
  return [{ text: singleWord ? text.split(/\s+/, 1)[0] : text }];
}

function updatePreviewFrame() {
  const aspect = $("aspect").value;
  const isVertical = aspect === "9:16";
  $("preview-frame").classList.toggle("vertical", isVertical);
  $("preview-frame").classList.toggle("square", aspect === "1:1");
  const guideSetting = $("guide-setting");
  const guideOverlay = $("guide-overlay");
  const platform = guideSetting.querySelector(":checked").value;
  guideSetting.hidden = !isVertical;
  guideOverlay.hidden = !isVertical || platform === "off";
  $("guide-instagram-note").hidden = !isVertical || platform !== "instagram";
  $("guide-tiktok-note").hidden = !isVertical || platform !== "tiktok";
  if (!guideOverlay.hidden && guideOverlay.dataset.platform !== platform) {
    paintPlatformGuide(guideOverlay, platform);
    guideOverlay.dataset.platform = platform;
  }
  lyricBox.refresh();
}

function sectionById(identifier) {
  return state.sections.find(({ id }) => id === identifier) ?? null;
}

function selectedSection() {
  return sectionById($("section-select").value);
}

function showSections(selected = "", { untitled = false } = {}) {
  const active = sectionById(selected)?.id ?? "";
  const options = state.sections.map(({ id, name }) => new Option(name, id));
  if (!active || state.hasParkedUnnamedEdit) {
    const unnamed = new Option(active || untitled ? "Untitled edit" : "No section", "");
    unnamed.disabled = !active;
    options.unshift(unnamed);
  }
  const select = $("section-select");
  select.replaceChildren(...options);
  select.value = workingSectionId = active;
}

function workingAudioPath() {
  return draftSource?.audio ?? state.recording ?? "";
}

function confirmEditorAction(text, label) {
  const dialog = $("editor-confirmation");
  if (dialog.open) return Promise.resolve(false);
  $("editor-confirmation-message").textContent = text;
  $("editor-confirmation-accept").textContent = label;
  dialog.returnValue = "cancel";
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "accept"), { once: true });
    dialog.showModal();
  });
}

function showProjectName(name) {
  projectName = name;
  document.title = name ? name + " · Auto Content" : "Auto Content";
  const label = $("project-name");
  label.textContent = name || "";
  label.title = name || "";
  label.hidden = !name;
}

function captureProject() {
  const draft = captureDraft();
  return {
    editor: editorProjectFingerprint(draft && { ...draft, sectionName: selectedSection()?.name }, retainedPlan),
    lyricGroups: JSON.stringify(state.savedLyrics.map(({ id }) => id)),
  };
}

function projectCloseState() {
  if (window.sessionStorage.getItem(versionsChangedKey)) return "dirty";
  const baseline = projectName ? projectBaseline : blankProject;
  if (!baseline) return "clean";
  const { editor, lyricGroups } = captureProject();
  return lyricGroups !== baseline.lyricGroups || projectHasChanges(editor ?? openingEditor, baseline)
    ? "dirty" : "clean";
}

async function connectProjectControls() {
  const desktop = window.pywebview?.api;
  if (!desktop?.project_name) return;
  $("project-controls").hidden = false;
  try {
    showProjectName(await desktop.project_name());
    void checkProjectRequests();
  } catch (error) {
    message($("status"), error.message, true);
  }
}

async function saveProjectFile(desktop, saveAs = false) {
  if (!await draftClient.flush()) {
    message($("status"), "Finish saving the edit before saving the project.", true);
    return false;
  }
  const snapshot = captureProject();
  const name = await desktop.save_project(draftClient.revision(), saveAs);
  if (!name) return false;
  projectBaseline = snapshot;
  window.sessionStorage.removeItem(versionsChangedKey);
  showProjectName(name);
  message($("status"), "Saved " + name + ".");
  return true;
}

async function saveProject(saveAs = false) {
  const desktop = window.pywebview?.api;
  if (state.busy || !desktop?.save_project) return false;
  setBusy(true);
  try {
    return await saveProjectFile(desktop, saveAs);
  } catch (error) {
    message($("status"), error.message, true);
    return false;
  } finally {
    setBusy(false);
  }
}

function checkProjectRequests() {
  if (checkingProjectRequest) return checkingProjectRequest;
  const desktop = window.pywebview?.api;
  if (!editorReady || state.busy || document.querySelector("dialog[open]") || !desktop?.project_request_waiting) {
    return Promise.resolve(false);
  }
  checkingProjectRequest = (async () => {
    try {
      const pending = await desktop.project_request_waiting();
      if (pending != null && projectRequestPoll === null) {
        projectRequestPoll = window.setInterval(checkProjectRequests, 750);
      }
      return pending ? await openProject(true) : false;
    } catch (error) {
      message($("status"), error.message, true);
      return false;
    }
  })().finally(() => {
    checkingProjectRequest = null;
  });
  return checkingProjectRequest;
}

async function openProject(requested = false) {
  const desktop = window.pywebview?.api;
  if (state.busy || !desktop?.choose_project || document.querySelector("dialog[open]")) return;
  setBusy(true);
  let opened = false;
  try {
    const name = await desktop.choose_project(requested);
    if (!name) return;
    if (projectCloseState() === "dirty" && !await confirmEditorAction(
      `Open “${name}”? Save your current project first to keep your latest edits.`, "Open project",
    )) return;
    pauseMedia();
    if (!await window.flushAutoContentDraft()) {
      message($("status"), "Finish saving the current drafts before opening another project.", true);
      return;
    }
    restoringDraft = true;
    opened = Boolean(await desktop.open_project(draftClient.revision()));
    if (opened) {
      window.sessionStorage.removeItem(versionsChangedKey);
      window.location.reload();
    }
  } catch (error) {
    message($("status"), error.message, true);
  } finally {
    if (!opened) {
      restoringDraft = false;
      setBusy(false);
    }
  }
  return opened;
}

async function newProject() {
  const desktop = window.pywebview?.api;
  if (state.busy || !desktop?.new_project || document.querySelector("dialog[open]")) return false;
  setBusy(true);
  let created = false;
  try {
    if (projectCloseState() === "dirty") {
      const choice = await desktop.confirm_new_project();
      if (choice === "save") {
        if (!await saveProjectFile(desktop)) return false;
      } else if (choice !== "discard") {
        return false;
      }
    }
    pauseMedia();
    // Settle any autosave already in flight without sending another snapshot of the outgoing project.
    restoringDraft = true;
    if (!await draftClient.flush()) {
      message($("status"), "The current draft could not finish saving. Try New project again.", true);
      return false;
    }
    created = await desktop.new_project(draftClient.revision());
    if (created) {
      window.sessionStorage.removeItem(versionsChangedKey);
      window.location.reload();
    }
  } catch (error) {
    message($("status"), error.message, true);
  } finally {
    if (!created) {
      restoringDraft = false;
      setBusy(false);
    }
  }
  return created;
}

async function activateVersion(endpoint, payload) {
  restoringDraft = true;
  let activated;
  try {
    activated = await api(endpoint, payload);
  } catch (error) {
    restoringDraft = false;
    throw error;
  }
  timelineClipboard = null;
  // The named file still contains the timeline snapshots from the last Save Project.
  window.sessionStorage.setItem(versionsChangedKey, "true");
  await restoreActivatedDraft(activated.revision);
}

async function restoreActivatedDraft(revision) {
  const songId = songSource.current()?.id;
  try {
    const query = songId ? "?songId=" + encodeURIComponent(songId) : "";
    const snapshot = await api("/api/draft" + query);
    if (snapshot.revision !== revision || !snapshot.draft) throw new Error("The active draft changed.");
    await restoreDraft(snapshot);
    return true;
  } catch (error) {
    // The switch is already committed. Recover the active editor before allowing another write.
    restoringDraft = true;
    message($("status"), error.message, true);
    window.location.reload();
    return false;
  }
}

function sectionView() {
  return JSON.stringify({ lyrics: lyrics.readDraft(), settings: getSettings() });
}

function rememberApprovedSection(section) {
  approvedSectionView = section ? { id: section.id, revision: section.revision, view: sectionView() } : null;
}

function hasWorkingEdits() {
  const section = sectionById(workingSectionId);
  if (state.edit?.cuts.length || retainedPlan) return true;
  const range = songSource.range() ?? draftSource?.range;
  if (section && range && !sectionMatchesRange(section, range)) return true;
  if (section && approvedSectionView?.id === section.id && approvedSectionView.revision === section.revision) {
    return approvedSectionView.view !== sectionView();
  }
  return lyrics.readDraft().length > 0 || (!section && Boolean(range?.inPlaced || range?.outPlaced));
}

async function requestWorkingSection(section) {
  const target = section?.id ?? "";
  // A native select changes its value before the change event. Flush with the old binding still in place.
  $("section-select").value = workingSectionId;
  if (state.busy || target === workingSectionId) return;
  setBusy(true);
  pauseMedia();
  let reloading = false;
  try {
    if (!await draftClient.flush()) {
      message($("status"), "Finish saving the current edit before switching sections.", true);
      return;
    }
    restoringDraft = true;
    const { restored, revision } = await api("/api/sections/activate", {
      id: section?.id ?? null, revision: draftClient.revision(),
      ...(section ? { sectionRevision: section.revision } : {}),
    });
    if (restored) {
      window.sessionStorage.setItem(versionsChangedKey, "true");
      reloading = !await restoreActivatedDraft(revision);
    }
  } catch (error) {
    message($("status"), error.message, true);
  } finally {
    if (!reloading) {
      restoringDraft = false;
      setBusy(false);
      void refreshClipCatalogue();
    }
  }
}

async function deleteWorkingSection() {
  const section = selectedSection();
  if (!section || state.busy || audioRecovery) return;
  if (!await confirmEditorAction(
    `Delete “${section.name}” from all drafts in this project?`, "Delete section",
  )) return;
  setBusy(true);
  pauseMedia();
  let reloading = false;
  try {
    if (!await window.flushAutoContentDraft()) {
      message($("status"), "Finish saving the current edit before deleting this song section.", true);
      return;
    }
    restoringDraft = true;
    const { draftRevision } = await api("/api/sections/delete", {
      id: section.id, revision: section.revision, draftRevision: draftClient.revision(),
    });
    window.sessionStorage.setItem(versionsChangedKey, "true");
    reloading = !await restoreActivatedDraft(draftRevision);
    if (!reloading) message($("status"), "Song section deleted.");
  } catch (error) {
    message($("status"), error.message, true);
  } finally {
    if (!reloading) {
      restoringDraft = false;
      setBusy(false);
      void refreshClipCatalogue();
    }
  }
}

function updateInputMode() {
  const section = selectedSection();
  const saved = Boolean(section);
  const ready = Boolean(songSource.current());
  const range = songSource.range();
  const placed = ready && Boolean(range?.placed);
  clipsBin.setCanPlace(placed && !audioRecovery && !retainedPlan);
  $("section-select").disabled = state.busy || audioRecovery;
  $("section-new").disabled = state.busy;
  $("section-rename").disabled = state.busy || (saved && audioRecovery);
  $("section-delete").disabled = state.busy || audioRecovery || !saved;
  $("video-look-select").disabled = state.busy || !state.videoLooks.length;
  $("save-video-look").disabled = state.busy;
  $("lyrics-source").hidden = false;
  const pasted = $("lyrics-mode").value === "paste";
  $("lyrics-paste").hidden = !pasted;
  manualLyricPlacement.setContext(pasted && placed && !state.busy);
  if (pasted) {
    const excerpt = lyricsScope() === "excerpt";
    $("lyrics-paste-label").textContent = excerpt ? "Excerpt lyrics" : "Song lyrics";
    $("lyrics-paste-help").textContent = excerpt
      ? "For automatic timing, include the lyrics inside In and Out."
      : "For automatic timing, include the full song.";
  }
  for (const id of ["start", "end"]) $(id).disabled = state.busy || !ready;
  $("cut-rhythm").disabled = state.busy;
  $("analyze").disabled = state.busy || !placed;
  $("time-lyrics").disabled = state.busy || !placed;
  $("lyric-timeline-fit").disabled = state.busy || !placed;
  $("audition-look").disabled = state.busy || manualLyricPlacement.isRecording() || $("captions").value === "off";
  $("add-word").disabled = state.busy || !ready;
  $("new-lyric-text").disabled = state.busy || !ready;
  $("time-lyrics").textContent = state.lyricsCoverage ? "Regenerate lyrics" : "Generate lyrics";
  updateSavedLyricsControls();
  lyrics.refreshLineControls();
  $("analyze").textContent = state.edit?.cuts.some(({ file }) => file !== null) ? "Regenerate video" : "Generate video";
  $("lyric-timeline-help").textContent = ready && !placed
    ? "Place In and Out to generate lyrics or video cuts. Drag the handles or use I and O at the playhead."
    : "Click to seek and scroll over the timeline to zoom. Enter returns to In. Drag clips or lyrics to edit.";
  $("lyric-timeline-help").classList.toggle("visually-hidden", !ready || placed);
  const hasCuts = placed && hasCurrentCuts();
  $("review-info").hidden = $("save-timing").hidden = !placed;
  $("render").hidden = !hasCuts;
  $("render").disabled = state.busy || !hasCuts;
  $("save-timing").disabled = state.busy || !placed || (saved && state.lyricsKey !== currentLyricsKey());
  updateHistoryControls();
  updateTimelineTransport();
}

async function loadEditorSong(path, section = selectedSection(), options) {
  if (audioRecovery) {
    if (path.trim()) await retryDraft({ audio: path.trim(), footage: replacementFootage() });
    return songSource.current();
  }
  const loaded = await songSource.load(path, section, null, options);
  if (loaded && section && selectedSection()?.id === section.id) section.audioPath = loaded.path;
  draftClient.queue();
  return loaded;
}

async function requestWorkingSong(value, { newSection = false } = {}) {
  const path = value.trim();
  const previous = workingAudioPath();
  const section = selectedSection();
  if ($("editor-confirmation").open) {
    $("audio").value = previous;
    return;
  }
  if (audioRecovery) return loadEditorSong(path, section);
  if (state.busy) {
    $("audio").value = previous;
    return;
  }
  if (path === previous && songSource.current()) return;
  if (path !== previous && hasWorkingEdits() && !await confirmEditorAction(
    "Change the soundtrack? Save your current project first to keep this working timeline.", "Change soundtrack",
  )) {
    $("audio").value = previous;
    return;
  }
  if (section && newSection) {
    setBusy(true);
    try {
      if (!await window.flushAutoContentDraft()) {
        message($("status"), "Finish saving the current edit before opening another song.", true);
        return null;
      }
      showSections();
      $("audio").value = path;
      const loaded = await loadEditorSong(path, null, { preserveCurrent: true });
      if (!loaded) {
        showSections(section.id);
        return null;
      }
      rememberApprovedSection(null);
      lyricBox.load(null);
      flagChanged();
      return loaded;
    } finally {
      setBusy(false);
    }
  }
  $("audio").value = path;
  return loadEditorSong(path, section, { preserveCurrent: true });
}

function parseFootage(value) {
  return value.split("|").map((path) => path.trim()).filter(Boolean);
}

function showClipCatalogue(plan) {
  if (!clipsPanel.open) return;
  const key = JSON.stringify(parseFootage($("footage").value));
  const hasEdit = hasCurrentCuts();
  if (catalogueRequest && (hasEdit || catalogueRequest.key !== key)) {
    catalogueRequest = null;
    clipsBin.setStatus("");
  }
  const clips = hasEdit ? state.edit.footage : clipCatalogue?.key === key ? clipCatalogue.footage : undefined;
  clipsBin.setClips(clips);
  clipsBin.setCuts(plan?.cuts ?? []);
}

function showClipImportWarnings(warnings = []) {
  const text = warnings[0] || "";
  clipsBin.setStatus(warnings.length > 1 ? text + " +" + (warnings.length - 1) + " more." : text, Boolean(text));
}

async function refreshClipCatalogue() {
  if (!clipsPanel.open) return;
  showClipCatalogue(orderedPicture());
  if (state.busy || hasCurrentCuts()) return;
  const paths = parseFootage($("footage").value);
  const key = JSON.stringify(paths);
  if (!paths.length || clipCatalogue?.key === key || catalogueRequest?.key === key) return;

  const request = { key };
  catalogueRequest = request;
  const current = () => catalogueRequest === request && !hasCurrentCuts()
    && JSON.stringify(parseFootage($("footage").value)) === key;
  clipsBin.setStatus("Reading footage…");
  try {
    const job = await runJob("/api/footage-bin", { footage: paths }, null, current);
    if (job && current()) {
      clipCatalogue = { key, footage: job.result.footage };
      showClipCatalogue();
      showClipImportWarnings(job.result.warnings);
    }
  } catch (error) {
    if (current()) clipsBin.setStatus(error.message, true);
  } finally {
    if (catalogueRequest === request) catalogueRequest = null;
  }
}

async function pickBinClips() {
  if (state.busy) return;
  const pick = window.pywebview?.api?.pick;
  if (!pick) {
    clipsBin.setStatus("Open the desktop app to browse for local clips.", true);
    return;
  }
  try {
    const paths = await pick("footage");
    if (paths?.length) await addBinClips(paths);
  } catch (error) {
    clipsBin.setStatus(error.message, true);
  }
}

async function addBinClips(paths) {
  if (state.busy || !Array.isArray(paths)) return;
  const added = paths.filter((path) => typeof path === "string" && path.trim()).map((path) => path.trim());
  if (!added.length) {
    clipsBin.setStatus("Choose one or more local video files.", true);
    return;
  }
  const current = parseFootage($("footage").value);
  const footage = [...new Set([...current, ...added])];
  if (footage.length === current.length) return;

  const edit = hasCurrentCuts() ? state.edit : null;
  catalogueRequest = null;
  setBusy(true);
  clipsBin.setStatus("Adding clips…");
  try {
    const { result } = await runJob("/api/footage-bin", {
      footage, ...(edit ? { analysisId: edit.id } : {}),
    }, (stage) => clipsBin.setStatus(stage));
    if (result.footage.length) {
      const pathsToKeep = [...new Set([...current, ...result.acceptedPaths])];
      $("footage").value = pathsToKeep.join(" | ");
      clipCatalogue = { key: JSON.stringify(pathsToKeep), footage: result.footage };
      if (retainedPlan) retainedFootage = pathsToKeep;
      if (edit && state.edit === edit) {
        edit.footage = result.footage;
        edit.sourceFootage = pathsToKeep;
        edit.cutSource = currentCutSource();
        cutLanePlan = null;
      }
      flagChanged();
    }
    showClipImportWarnings(result.warnings);
  } catch (error) {
    clipsBin.setStatus(error.message, true);
  } finally {
    setBusy(false);
  }
}

async function placeClip(id, dropTime) {
  if (state.busy || audioRecovery || retainedPlan) return;
  const song = songSource.current();
  const range = songSource.range();
  if (!song || !range?.placed) return;
  const plan = orderedPicture();
  const clips = plan ? state.edit.footage : clipCatalogue?.footage;
  const selected = clips?.find((clip) => clip.id === id);
  if (!selected) return;
  const playhead = sourceTime();
  const time = dropTime ?? (Number.isFinite(playhead) && playhead >= range.start && playhead < range.end
    ? playhead : range.start);
  const previousSelection = lyricTimeline.selectedClip();
  const insert = (current, footage, clip) => {
    const fillGap = Number.isFinite(dropTime) && time >= range.start && time < range.end;
    const cuts = fillGap ? splitClipGaps(current.cuts, [range.start - current.start, range.end - current.start]) : current.cuts;
    const placed = insertClipAt(cuts, new Map(footage.map((item) => [item.id, item])), time - current.start, clip, { fillGap });
    if (!placed) message(timelineNotice, "Place the clip inside the song.", true);
    return placed;
  };
  if (plan) {
    const placed = insert(plan, clips, selected);
    if (placed && commitCutTrack(placed.plan, placed.index, { action: "add", previousSelection })) {
      seekSong(plan.start + placed.time);
    }
    return;
  }
  if (time < range.start || time >= range.end) {
    message(timelineNotice, "Place the clip inside In and Out.", true);
    return;
  }
  const media = mediaInputs();
  const cutSource = currentCutSource();
  pauseMedia();
  setBusy(true);
  message(timelineNotice, "Preparing the clip…");
  try {
    const { id: analysisId, result } = await runJob("/api/analyze", {
      ...media, songId: song.id, manualVideo: true, settings: { ...getSettings(), captions: "off" },
    }, (stage) => message(timelineNotice, stage));
    const clip = result.footage.find((item) => item.thumbnailUrl === selected.thumbnailUrl);
    if (!clip) throw new Error("The selected clip changed or could not be opened. Add it to Clips again.");
    const picture = padClipPlan(result.cuts, result.start, song.duration);
    const placed = insert(picture, result.footage, clip);
    if (!placed) return;
    editHistory.discard("cuts");
    state.edit = { id: analysisId, ...result, cutSource, sourceFootage: media.footage,
      cutStart: result.start, sectionId: result.sectionId || selectedSection()?.id };
    commitCutTrack(placed.plan, placed.index, { action: "add", previousSelection: null });
    seekSong(picture.start + placed.time);
  } catch (error) {
    message(timelineNotice, error.message, true);
  } finally {
    setBusy(false);
  }
}

function lyricsScope() {
  return $("lyrics-scope-excerpt").checked ? "excerpt" : "song";
}

function sectionMatchesRange(section, range) {
  return Boolean(section && range && Math.abs(range.start - section.start) < 1e-6
    && Math.abs(range.end - (section.start + section.duration)) < 1e-6);
}

function mediaInputs() {
  const audio = $("audio").value.trim();
  const footage = parseFootage($("footage").value);
  const range = songSource.range();
  const lyricsMode = $("lyrics-mode").value;
  return {
    audio, footage, start: range?.start, duration: range ? range.end - range.start : null, lyricsMode,
    ...(lyricsMode === "paste" ? { lyricsScope: lyricsScope(), lyricsText: $("lyrics-text").value } : {}),
  };
}

function currentCutSource(audio = $("audio").value.trim(), footage = parseFootage($("footage").value)) {
  return JSON.stringify([audio, footage]);
}

function currentLyricsKey() {
  const section = selectedSection();
  if (section) return JSON.stringify([$("audio").value.trim(), section.id, section.revision]);
  const { audio, lyricsMode, lyricsScope, lyricsText } = mediaInputs();
  return JSON.stringify([audio, lyricsMode, lyricsScope, lyricsText, $("vocal-audio").value.trim()]);
}

function sourceTime() {
  if (!songSource.current()) return null;
  return songSource.audio.readyState ? songSource.audio.currentTime : null;
}

function seekSong(seconds, duringRecording = false) {
  const source = songSource.current();
  const audio = songSource.audio;
  if (!source || !audio.readyState || (manualLyricPlacement.isRecording() && !duringRecording)) return false;
  if (lookAudition !== null) setLookAudition(false);
  audio.currentTime = Math.max(0, Math.min(seconds, source.duration));
  paintPreview();
  if (!restoringDraft) rememberDraftSource();
  draftClient.queue();
  return true;
}

function updateTimelineTransport() {
  timelinePlay.disabled = state.busy || sourceTime() === null;
  timelinePlay.textContent = songSource.audio.paused ? "Play" : "Pause";
  timingReview.update();
  paintPreview();
  manualLyricPlacement.transportChanged({ reachedOut: songSource.audio.ended });
}

function pauseMedia() {
  if (lookAudition !== null) setLookAudition(false);
  songSource.audio.pause();
}

async function togglePlayback() {
  if (timelinePlay.disabled) return;
  const audio = songSource.audio;
  if (!audio.paused) {
    pauseMedia();
    return;
  }
  if (lookAudition !== null) setLookAudition(false);
  try {
    const range = songSource.range();
    const recording = manualLyricPlacement.isRecording();
    const outsideRange = range?.placed && (audio.currentTime < range.start || audio.currentTime >= range.end - mediaClockTolerance);
    if (!recording && (audio.ended || outsideRange)) {
      seekSong(range?.start ?? 0);
    }
    timingReview.beforePlay();
    await audio.play();
    message(timelineNotice, "");
  } catch (error) {
    message(timelineNotice, error.message, true);
  }
}

function syncSong(song) {
  if (song !== state.timelineSong) manualLyricPlacement.cancel();
  pauseMedia();
  if (song && !restoringDraft && state.recording !== song.path) {
    timingReview.reset();
    if (state.recording !== null) $("vocal-audio").value = "";
    state.recording = song.path;
    state.lyricsKey = null;
    state.lyricsCoverage = null;
    state.edit = state.output = null;
    retainedPlan = retainedFootage = null;
    recoveryNote = "";
    $("output-actions").hidden = true;
    lyrics.reset([], song.duration);
    updateReviewInfo(0);
    updatePreviewFrame();
  }
  if (song !== state.timelineSong) {
    editHistory.clear();
    lyricTimeline.reset({
      duration: song?.duration ?? 0, waveform: song?.waveform ?? [], beats: song?.beats ?? [],
      words: song ? lyrics.readTimedWords() : [], range: song ? songSource.range() : null,
    });
    state.timelineSong = song;
  }
  if (song) message(timelineNotice, "");
  if (song && !restoringDraft) rememberDraftSource();
  syncCutPlan();
  syncLiveLyrics();
  updateInputMode();
  updateDraftRecovery();
  draftClient.queue();
}

function prepareExcerptMove(current, next) {
  if (retainedPlan) throw new Error("Relink the original clips before moving the whole excerpt.");
  const edit = state.edit;
  const coverage = state.lyricsCoverage;
  const moved = planExcerptRelocation({
    current, next, duration: songSource.current().duration, picture: orderedPicture(),
    words: lyrics.readTimedWords(), coverage,
  });
  const previousPicture = moved.picture ? { cutStart: edit.cutStart, cuts: edit.cuts } : null;
  const apply = (picture, timedWords, lyricCoverage) => {
    if (picture && state.edit === edit) Object.assign(edit, picture);
    if (!timedWords.length) return;
    const available = new Set(lyrics.readTimedWords().map(({ id }) => id));
    if (!timedWords.every(({ id }) => available.has(id))) return;
    state.lyricsCoverage = lyricCoverage;
    lyrics.commitTiming(timedWords, { record: false, preserveReview: true });
  };
  return {
    undo: () => apply(previousPicture, moved.before, coverage),
    redo: () => apply(moved.picture, moved.after, moved.coverage),
  };
}

function syncRange(range, boundsChanged = true) {
  if (boundsChanged) manualLyricPlacement.cancel();
  lyricTimeline.setRange(range);
  message(timelineNotice, "");
  if (boundsChanged) {
    flagChanged();
    message($("status"), "");
  } else syncCutPlan();
  updateInputMode();
  if (!restoringDraft) rememberDraftSource();
  draftClient.queue();
}

function lyricsChanged() {
  const words = lyrics.readTimedWords();
  lyricTimeline.setWords(words);
  if (wordStyleScope && !wordStyleGesture) showWordStyle(wordStyleScope.ids);
  if (songSource.current() && state.lyricsKey === null && (words.length || lyrics.hasUntimedWords())) {
    state.lyricsKey = currentLyricsKey();
  }
  updateReviewInfo(words.length);
  flagChanged();
}

function flagChanged() {
  lyricBox.refresh();
  $("output-actions").hidden = true;
  if (lookAudition !== null && $("captions").value === "off") setLookAudition(false);
  lyrics.refreshLineControls();
  syncCutPlan();
  syncLiveLyrics();
  draftClient.queue();
}

function updateCaptionStyle() {
  $("output-actions").hidden = true;
  syncLiveLyrics();
  draftClient.queue();
}

const auditionDuration = 2.4;
const auditionWords = ["the", "words", "build", "here"].map((text, index) => ({
  text, start: .12 + index * .32, end: .44 + index * .32, line: 0,
}));

function lookPhraseRange(words, range, settings, wordId) {
  if (wordId === null) return null;
  const duration = range.end - range.start;
  const phrases = groupLyricPhrases(words, duration, settings.aspect,
    (text) => captionWordText(text, settings.letterCase));
  const index = phrases.findIndex((phrase) => phrase.some(({ source }) => source.id === wordId));
  if (index < 0) return null;
  const phrase = phrases[index];
  const start = phrase[0].start;
  const lastWord = Math.max(...phrase.map((word) => word.end));
  const end = Math.min(duration, phrases[index + 1]?.[0].start ?? duration, lastWord + .10);
  if (captionOnsetFrame(end) <= captionOnsetFrame(start)) return null;
  return { start: range.start + start, end: range.start + end };
}

function setLookAudition(active) {
  if (active && manualLyricPlacement.isRecording()) return;
  const button = $("audition-look");
  const audio = songSource.audio;
  const previous = lookAudition;
  const song = songSource.current();
  let phrase = null;
  if (active) {
    const returnTime = sourceTime();
    const range = songSource.range();
    if (returnTime !== null && range) {
      const words = clipWords(lyrics.readTimedWords(), range.start, range.end - range.start);
      phrase = lookPhraseRange(words, range, getSettings(), selectedLyricId);
    }
    audio.pause();
    lookAudition = phrase ? { song, returnTime, wordId: selectedLyricId } : { sampleStarted: performance.now() };
    timingReview.setAuditionRange(phrase);
    if (phrase) audio.currentTime = phrase.start;
  } else {
    lookAudition = null;
    timingReview.setAuditionRange(null);
    if (previous?.song === song && audio.readyState) {
      audio.pause();
      audio.currentTime = previous.returnTime;
    }
  }
  button.setAttribute("aria-pressed", String(active));
  button.textContent = active ? "Stop preview" : "Preview look";
  syncLiveLyrics();
  if (phrase) {
    const audition = lookAudition;
    void audio.play().catch((error) => {
      if (lookAudition !== audition) return;
      setLookAudition(false);
      message(timelineNotice, error.message, true);
    });
  }
}

function paintPreview() {
  const looping = timingReview.keepInLoop();
  const audio = songSource.audio;
  const range = songSource.range();
  let time = sourceTime();
  let pictureTime = time;
  if (range?.placed && time !== null) {
    const pastEnd = time >= range.end;
    const beforeIn = time < range.start && !manualLyricPlacement.isRecording();
    if (!looping && !audio.paused && !audio.seeking && (beforeIn || pastEnd)) {
      if (pastEnd) audio.pause();
      time = pastEnd ? range.end : range.start;
      audio.currentTime = time;
      // The media clock can round the seek below Out even though we reached it.
      if (pastEnd) manualLyricPlacement.transportChanged({ reachedOut: true });
    }
    pictureTime = time;
    if (time >= range.start && time <= range.end + mediaClockTolerance) {
      // Out is exclusive in the render plan, even when the playhead rests on it.
      const lastFrame = Math.max(0, clipFrame(range.end - range.start) - 1);
      pictureTime = Math.min(time, range.start + lastFrame / clipFPS);
    }
  }
  const playing = !audio.paused;
  lyricTimeline.updatePlayback(time);
  const sampleStarted = lookAudition?.sampleStarted;
  if ((playing || sampleStarted !== undefined) && !previewAnimation) {
    previewAnimation = requestAnimationFrame(() => {
      previewAnimation = 0;
      paintPreview();
    });
  }
  // Keep the audio clock and timeline running without competing with WebKit's footage decoders.
  if (isMac && manualLyricPlacement.isRecording()) return;
  const parkedAtOut = range?.placed && !playing && time !== null && Math.abs(time - range.end) <= mediaClockTolerance;
  const lyricTime = parkedAtOut ? pictureTime : time;
  // The browser can truncate a seek to microseconds. Keep the held export frame exact at Out.
  const seekTolerance = parkedAtOut ? 0 : mediaClockTolerance;
  const captionTime = sampleStarted === undefined ? (lyricTime === null || !range ? null : lyricTime - range.start + seekTolerance)
    : (performance.now() - sampleStarted) / 1000 % auditionDuration;
  liveLyrics.render(captionTime);
  clipPreview.render(pictureTime === null || previewStart === null ? null : pictureTime - previewStart,
    playing && pictureTime === time, audio.playbackRate);
}

function syncBoxSample(settings) {
  if (!lyricBox.visible()) {
    if (!$("lyric-box-sample").hidden) boxSample.clear();
    return;
  }
  settings ??= getSettings();
  const captions = settings.captions === "off" ? "reveal" : settings.captions;
  const words = currentLyricWords(captions === "single").map((word) => ({ ...word, start: 0, end: 2, line: 0 }));
  boxSample.set({ words, settings: { ...settings, captions }, duration: 2 });
  boxSample.render(1);
}

function syncLiveLyrics() {
  const settings = getSettings();
  syncBoxSample(settings);
  $("audition-look").disabled = state.busy || manualLyricPlacement.isRecording() || settings.captions === "off";
  if (lookAudition?.sampleStarted !== undefined) {
    liveLyrics.set({ words: auditionWords, settings, duration: auditionDuration });
    paintPreview();
    return;
  }
  const range = songSource.current() && songSource.range();
  if (!range) {
    liveLyrics.clear();
    return;
  }
  const duration = range.end - range.start;
  const words = clipWords(lyrics.readTimedWords(), range.start, duration);
  if (lookAudition?.song) {
    const phrase = lookPhraseRange(words, range, settings, lookAudition.wordId);
    if (!phrase) {
      setLookAudition(false);
      return;
    }
    timingReview.setAuditionRange(phrase);
  }
  liveLyrics.set({ words, settings, duration });
  paintPreview();
}

function showWarnings(warnings) {
  $("warnings").replaceChildren(...warnings.map((warning) => {
    const item = document.createElement("li");
    item.textContent = warning;
    return item;
  }));
  $("warnings").hidden = warnings.length === 0;
}

function timeInput(seconds, description, { disabled = false, max = state.edit.duration } = {}) {
  const input = document.createElement("input");
  input.type = "number";
  input.min = 0;
  input.max = max;
  input.step = "any";
  input.required = true;
  if (Number.isFinite(seconds)) input.value = Math.min(max, Number(seconds.toFixed(6)));
  input.dataset.locked = String(disabled);
  input.disabled = disabled;
  input.setAttribute("aria-label", description);
  return input;
}

function tableRow(...elements) {
  const row = document.createElement("tr");
  for (const element of elements) row.insertCell().append(element);
  return row;
}

function updateReviewInfo(timed) {
  const count = orderedPicture()?.cuts.filter(({ file }) => file !== null).length ?? 0;
  $("review-info").textContent = `${count} ${count === 1 ? "shot" : "shots"} · ${timed} timed ${timed === 1 ? "word" : "words"}`;
}

function hasCurrentCuts() {
  const section = selectedSection();
  return Boolean(songSource.current() && state.edit?.cuts.length && state.edit.cutSource === currentCutSource() &&
    (!section || section.id === state.edit.sectionId));
}

function isAnalyzedRange({ start, end }) {
  return Math.abs(start - state.edit.start) < 1e-6 && Math.abs(end - start - state.edit.duration) < 1e-6;
}

function orderedPicture() {
  if (!hasCurrentCuts()) return null;
  const { cuts, cutStart } = state.edit;
  return padClipPlan(cuts, cutStart, songSource.current().duration);
}

function cutsInRange() {
  const range = songSource.range();
  const picture = orderedPicture();
  if (!range?.placed || !picture) return null;
  const { start, end } = range;
  const duration = end - start;
  return { start, duration, cuts: fitClipPlan(picture.cuts, state.edit.footage, start - picture.start, duration) };
}

function showVideoStyle(index, activate = false) {
  finishProjectFootageGesture();
  const cut = Number.isInteger(index) ? orderedPicture()?.cuts[index] : null;
  const separated = cut?.footageLook !== undefined;
  videoStyleClip = separated ? index : null;
  const name = separated ? state.edit.footage.find(({ id }) => id === cut.file)?.name : "";
  $("video-style-label").textContent = separated ? ["Clip style", name].filter(Boolean).join(" · ") : "Project video style";
  $("video-style-project").hidden = !separated;
  footageControls.load(separated ? cut.footageLook : projectFootageLook);
  syncVideoLookSelection();
  if (activate && cut?.file != null) {
    showProjectStyle();
    $("inspector-style").open = true;
    const tab = $("style-video-tab");
    if (tab.getAttribute("aria-selected") !== "true") selectStyleTab(tab);
  }
}

function syncVideoLookSelection() {
  const select = $("video-look-select");
  const active = footageControls.get() ?? {};
  const matches = state.videoLooks.filter(({ look }) =>
    Object.keys({ ...active, ...look }).every((key) => (active[key] ?? 0) === (look[key] ?? 0)));
  if (!matches.some(({ id }) => id === select.value)) select.value = matches[0]?.id ?? "";
}

function showVideoLooks(looks, preferredId) {
  state.videoLooks = looks;
  const select = $("video-look-select");
  const prompt = new Option(looks.length ? "Choose a look" : "No saved looks", "", true, true);
  prompt.disabled = true;
  select.replaceChildren(prompt, ...looks.map(({ id, name }) => new Option(name, id)));
  select.disabled = state.busy || !looks.length;
  if (preferredId) select.value = preferredId;
  syncVideoLookSelection();
}

function changeVideoStyle(commit) {
  if (state.busy) return;
  syncVideoLookSelection();
  const look = footageControls.get();
  if (videoStyleClip === null) {
    projectFootageGesture ??= { before: projectFootageLook };
    projectFootageLook = look;
    $("output-actions").hidden = true;
    clipPreview.setLook(projectFootageLook);
    draftClient.queue();
    if (commit) finishProjectFootageGesture();
    return;
  }
  const index = videoStyleClip;
  const plan = orderedPicture();
  if (plan?.cuts[index]?.footageLook === undefined) {
    showVideoStyle(null);
    return;
  }
  if (commit) commitClipLook(plan, index, look ?? {}, "clip-style");
  else syncCutPlan(plan.cuts.map((cut, position) => position === index ? { ...cut, footageLook: look ?? {} } : cut));
}

function finishProjectFootageGesture() {
  if (!projectFootageGesture) return;
  const { before } = projectFootageGesture;
  projectFootageGesture = null;
  const after = projectFootageLook;
  if (JSON.stringify(before) === JSON.stringify(after)) return;
  const restore = (look) => {
    projectFootageLook = look;
    if (videoStyleClip === null) {
      footageControls.load(look);
      syncVideoLookSelection();
    }
    $("output-actions").hidden = true;
    clipPreview.setLook(look);
    draftClient.queue();
  };
  editHistory.record("video-style", {
    label: "change project video style", undo: () => restore(before), redo: () => restore(after),
  });
}

function editClipStyle(action, index) {
  if (state.busy) return;
  const plan = orderedPicture();
  const current = plan?.cuts[index];
  if (current?.file == null) return;
  if (action === "copy") {
    if (current.footageLook !== undefined) copySeparateStyle("video", current.footageLook);
    return;
  }
  let look;
  if (action === "separate") {
    look = current.footageLook ?? { ...projectFootageLook };
  } else if (action === "paste") {
    const copied = copiedStyles.get("video");
    if (current.footageLook === undefined || !copied) return;
    look = structuredClone(copied);
  }
  if (!commitClipLook(plan, index, look, action)) return;
  showVideoStyle(index, true);
  const time = sourceTime();
  if (time !== null && (time < plan.start + current.start || time >= plan.start + current.end)) {
    seekSong(plan.start + current.start + .5 / clipFPS);
  }
}

function commitClipLook(plan, index, look, action) {
  const next = plan.cuts.slice();
  const target = next[index] = { ...next[index] };
  if (look === undefined) delete target.footageLook;
  else target.footageLook = look;
  return commitCutTrack(next, index, { action, previousSelection: index, clipStyle: true });
}

function syncCutPlan(draft = null) {
  const plan = orderedPicture();
  if (!draft) showClipCatalogue(plan);
  if (!plan) {
    if (cutLanePlan !== null) lyricTimeline.setCuts();
    if (previewPlan !== null) clipPreview.clear();
    cutLanePlan = previewPlan = previewStart = null;
    if (videoStyleClip !== null) showVideoStyle(null);
    updateReviewInfo(lyrics.readTimedWords().length);
    message($("preview-note"), "");
    paintPreview();
    return;
  }
  const { id, footage } = state.edit;
  const { start, cuts } = plan;
  const framing = $("framing").value;
  if (!draft) {
    const laneKey = JSON.stringify([id, start, cuts]);
    if (laneKey !== cutLanePlan) {
      lyricTimeline.setCuts(cuts, { start, footage });
      cutLanePlan = laneKey;
      if (videoStyleClip !== null) showVideoStyle(lyricTimeline.selectedClip());
      updateReviewInfo(lyrics.readTimedWords().length);
    }
  }
  const preview = draft || cuts;
  const key = JSON.stringify([id, framing, preview]);
  if (key !== previewPlan) {
    clipPreview.set({ analysisId: id, cuts: preview, framing });
    previewPlan = key;
  }
  previewStart = start;
  paintPreview();
}

const cutEditLabels = { move: "move clips", roll: "roll cut", slip: "slip shot", slide: "slide shot",
  split: "split shot", trim: "trim shot", replace: "replace shot", add: "add clip", delete: "delete clip",
  "clip-style": "change clip style", separate: "separate clip style", reset: "return to project style",
  paste: "paste clip style" };

function commitCutTrack(cuts, nextSelection, { action, previousSelection, selections, previousSelections,
  clipStyle = false }) {
  const plan = orderedPicture();
  if (!plan) return false;
  const edit = state.edit;
  if (JSON.stringify(cuts) === JSON.stringify(plan.cuts)) return true;
  const before = { start: edit.cutStart, cuts: edit.cuts, selected: previousSelection, indices: previousSelections };
  const after = { start: plan.start, cuts: cuts.map((cut) => ({ ...cut })), selected: nextSelection, indices: selections };
  const restore = ({ start, cuts: shots, selected, indices }) => {
    if (state.edit !== edit) return false;
    const editingClipStyle = clipStyle || videoStyleClip !== null;
    edit.cutStart = start;
    edit.cuts = shots;
    flagChanged();
    lyricTimeline.setSelectedCut(selected, indices);
    if (editingClipStyle) showVideoStyle(selected);
    return true;
  };
  restore(after);
  editHistory.record("cuts", {
    label: cutEditLabels[action] ?? "edit shots", undo: () => restore(before), redo: () => restore(after),
  });
  message(timelineNotice, "");
  return true;
}

function copyTimelineSelection(type) {
  if (state.busy || lyricTimeline.isEditing() || manualLyricPlacement.isActive()) return false;
  const picture = orderedPicture();
  const indices = lyricTimeline.selectedClips();
  if (type !== "lyrics" && picture && indices.length) {
    const selected = indices.map((index) => picture.cuts[index]).filter((cut) => cut?.file != null);
    if (!selected.length) return false;
    const first = clipFrame(selected[0].start);
    const cuts = selected.map((cut) => ({ ...cut, start: (clipFrame(cut.start) - first) / clipFPS,
      end: (clipFrame(cut.end) - first) / clipFPS }));
    timelineClipboard = { type: "video", analysisId: state.edit.id, cuts: structuredClone(cuts) };
    message(timelineNotice, cuts.length === 1 ? "Copied clip." : `Copied ${cuts.length} clips.`);
    return true;
  }
  if (type === "video") return false;
  const words = lyrics.copySelection(lyricTimeline.getStyleSelection(), { relative: true });
  if (!words.length) return false;
  timelineClipboard = { type: "lyrics", words };
  message(timelineNotice, "Copied lyrics.");
  return true;
}

async function prepareVideoInventory(fromAnalysisId, analysisId, cuts, indices, footage, song, range) {
  const { id, result } = await runJob("/api/clipboard/prepare-video", {
    fromAnalysisId, files: [...new Set(indices.map((index) => cuts[index].file))],
    ...(analysisId ? { analysisId } : {}), songId: song.id, start: range.start, duration: range.end - range.start,
    settings: getSettings(), footage,
  });
  const remapped = cuts.slice();
  for (const index of indices) {
    const cut = cuts[index];
    const file = result.fileMap[cut.file];
    if (!file) throw new Error("A clip could not be linked in this section.");
    remapped[index] = { ...cut, file };
  }
  return { id, result, cuts: remapped, sourceFootage: result.restoredFootage };
}

async function pasteVideoSelection(clipboard, time) {
  const song = songSource.current();
  const range = songSource.range();
  if (!song || !range?.placed || audioRecovery || retainedPlan) {
    throw new Error("Relink the media and place In and Out before pasting clips.");
  }
  const current = orderedPicture();
  const duration = range.end - range.start;
  const gap = { file: null, start: 0, end: Math.max(1, clipFrame(duration)) / clipFPS, source_start: 0 };
  const picture = current ?? padClipPlan([gap], range.start, song.duration);
  const placed = pasteClipGroup(picture.cuts, clipboard.cuts, Math.max(range.start, time) - picture.start,
    range.end - picture.start);
  if (!placed) throw new Error("No empty space after the playhead fits all the copied clips between In and Out.");

  const footageField = $("footage");
  const before = { edit: state.edit, footage: footageField.value, indices: lyricTimeline.selectedClips() };
  const section = selectedSection();
  pauseMedia();
  setBusy(true);
  try {
    const { id, result, cuts, sourceFootage } = await prepareVideoInventory(clipboard.analysisId,
      current ? before.edit.id : null, placed.plan, placed.indices, parseFootage(before.footage), song, range);
    const edit = { id, ...result, cuts, cutStart: picture.start, sourceFootage,
      cutSource: currentCutSource(song.path, sourceFootage), sectionId: section?.id ?? null,
      sectionRevision: section?.revision ?? null };
    const after = { edit, footage: sourceFootage.join(" | "), indices: placed.indices };
    const restore = ({ edit: snapshot, footage, indices }) => {
      state.edit = snapshot;
      footageField.value = footage;
      flagChanged();
      lyricTimeline.setSelectedCut(indices.at(-1) ?? null, indices);
      updateInputMode();
      return true;
    };
    restore(after);
    editHistory.record("cuts", { label: "Paste clips", undo: () => restore(before), redo: () => restore(after) });
    seekSong(picture.start + placed.time);
    lyricTimeline.revealPlayhead();
    message(timelineNotice, placed.indices.length === 1 ? "Pasted clip." : `Pasted ${placed.indices.length} clips.`);
  } finally {
    setBusy(false);
  }
}

async function pasteTimelineSelection(type) {
  const clipboard = timelineClipboard;
  if (!clipboard || (type && type !== clipboard.type) || state.busy || lyricTimeline.isEditing() ||
    manualLyricPlacement.isActive()) return;
  const time = sourceTime();
  try {
    if (!Number.isFinite(time)) throw new Error("Move the playhead to where you want to paste.");
    if (clipboard.type === "video") {
      await pasteVideoSelection(clipboard, time);
    } else {
      pauseMedia();
      lyrics.insertGroup(clipboard.words, time, { nextGap: true, label: "Paste lyrics" });
      lyricTimeline.revealPlayhead();
      message(timelineNotice, "Pasted lyrics.");
    }
  } catch (error) {
    message(timelineNotice, error.message, true);
  }
}

function loadTimedLyrics(result) {
  const span = songSource.current().duration;
  const parked = lyrics.readDraft().filter(({ start, end }) => Number.isFinite(start) && Number.isFinite(end) &&
    (end <= result.start || start >= result.start + result.duration));
  const firstLine = parked.reduce((next, word) => Math.max(next, (word.line ?? -1) + 1), 0);
  const words = result.words.map((word) => ({
    ...word,
    start: Number.isFinite(word.start) ? Math.min(span, result.start + word.start) : null,
    end: Number.isFinite(word.end) ? Math.min(span, result.start + word.end) : null,
    ...(Number.isInteger(word.line) ? { line: firstLine + word.line } : {}),
  }));
  lyrics.reset([...parked, ...words].sort((first, second) => (first.start ?? Infinity) - (second.start ?? Infinity)), span);
  $("lyrics-note").textContent = words.length
    ? "Word and line times are measured from the start of the song."
    : "Generate lyrics or add them at the playhead.";
  lyricsChanged();
}

function clipWords(words, start, duration) {
  return words
    .filter((word) => word.start < start + duration && word.end > start)
    .map((word) => ({
      ...word, start: Math.max(0, word.start - start), end: Math.min(duration, word.end - start),
    }));
}

function wordsInSpan(start, duration, requireComplete) {
  return clipWords(lyrics.read(requireComplete), start, duration);
}

function updateSavedLyricsControls() {
  const select = $("saved-lyrics-select");
  select.disabled = state.busy || !state.savedLyrics.length;
  $("save-selected-lyrics").disabled = state.busy || !songSource.current() || !lyricTimeline.getStyleSelection().length;
  const insert = $("insert-saved-lyrics");
  insert.disabled = state.busy || !songSource.range()?.placed || !select.value;
  insert.draggable = !insert.disabled;
  $("delete-saved-lyrics").disabled = state.busy || !select.value;
  const desktop = window.pywebview?.api;
  $("import-saved-lyrics").hidden = !desktop?.import_lyric_group;
  $("export-saved-lyrics").hidden = !desktop?.export_lyric_group;
  $("import-saved-lyrics").disabled = state.busy;
  $("export-saved-lyrics").disabled = state.busy || !select.value;
}

function showSavedLyrics(groups, selected = "") {
  state.savedLyrics = groups;
  const select = $("saved-lyrics-select");
  select.replaceChildren(new Option(groups.length ? "Choose a group" : "No saved lyrics", ""),
    ...groups.map(({ id, name }) => new Option(name, id)));
  select.value = selected;
  updateSavedLyricsControls();
}

function insertSavedLyrics(id, time = sourceTime()) {
  if (state.busy) return;
  const group = state.savedLyrics.find((entry) => entry.id === id);
  if (!group) return;
  try {
    pauseMedia();
    lyrics.insertGroup(group.words, time);
    message($("word-notice"), "Inserted " + group.name + ".");
    message(timelineNotice, "");
  } catch (error) {
    message($("word-notice"), error.message, true);
    message(timelineNotice, error.message, true);
  }
}

async function deleteSavedLyrics() {
  if ($("delete-saved-lyrics").disabled) return;
  const group = state.savedLyrics.find(({ id }) => id === $("saved-lyrics-select").value);
  if (!group || !await confirmEditorAction(
    `Delete “${group.name}” from Saved lyrics? Lyrics on the timeline will stay in place.`, "Delete saved lyrics",
  )) return;
  setBusy(true);
  try {
    const { groups } = await api("/api/lyric-groups/delete", { id: group.id });
    showSavedLyrics(groups);
    window.sessionStorage.setItem(versionsChangedKey, "true");
    message($("word-notice"), "Deleted " + group.name + ".");
  } catch (error) {
    message($("word-notice"), error.message, true);
  } finally {
    setBusy(false);
  }
}

async function transferSavedLyrics(action) {
  const button = $(action + "-saved-lyrics");
  if (button.disabled || button.hidden) return;
  const desktop = window.pywebview.api;
  setBusy(true);
  try {
    if (action === "export") {
      const name = await desktop.export_lyric_group($("saved-lyrics-select").value, projectWordStyle());
      if (name) message($("word-notice"), "Saved " + name + ".");
    } else {
      const result = await desktop.import_lyric_group();
      if (!result) return;
      showSavedLyrics(result.groups, result.id);
      window.sessionStorage.setItem(versionsChangedKey, "true");
      message($("word-notice"), "Saved lyrics imported.");
    }
  } catch (error) {
    message($("word-notice"), error.message, true);
  } finally {
    setBusy(false);
  }
}

async function exportEdit(plan, words, settings) {
  const desktop = window.pywebview?.api;
  let destination;
  if (desktop?.choose_export) {
    const songName = songSource.current().audio.name.replace(/\.[^.]+$/, "") || "Auto Content";
    destination = await desktop.choose_export(songName + ".mp4");
    if (!destination) return;
  }
  pauseMedia();
  message($("status"), "Exporting locally…");
  const { id } = await api("/api/render", {
    id: state.edit.id, words, cuts: plan.cuts, settings, settingsSnapshot: true, previewCaptions: true,
    ...(!isAnalyzedRange(songSource.range()) ? { start: plan.start, duration: plan.duration } : {}),
    ...(destination ? { destination } : {}),
  });
  await prepareCaptionLayer(id, (status) => message($("status"), status));
  const output = await waitForJob(id, 400);
  if (!output) throw new Error("The export was canceled.");
  const { result } = output;
  state.output = { id };
  $("download").href = result.downloadUrl || result.previewUrl;
  $("output-actions").hidden = false;
  $("reveal").hidden = !desktop?.reveal;
  message($("status"), destination ? "MP4 saved." : "MP4 saved in the output folder.");
}

async function analyzeEdit(lyricsOnly = false, regenerate = false) {
  const song = songSource.current();
  if (state.busy || !song || !songSource.range()?.placed) return;
  const media = mediaInputs();
  const settings = getSettings();
  if (!lyricsOnly && !media.footage.length) {
    message($("status"), "Choose at least one clip or footage folder for the cut.", true);
    return;
  }
  const key = currentLyricsKey();
  if (lyricsOnly && !state.modelReady) {
    if (await offerLyricModel()) await analyzeEdit(true);
    return;
  }
  if (lyricsOnly && media.lyricsMode === "paste" && !media.lyricsText.trim()) {
    message($("status"), "Paste the lyrics before starting alignment.", true);
    $("lyrics-text").focus();
    return;
  }
  const cutSource = currentCutSource();
  setBusy(true);
  pauseMedia();
  showWarnings([]);
  message($("status"), lyricsOnly ? "Preparing lyric timing…" : "Preparing video cuts…");
  try {
    const request = { ...media, settings: { ...settings, captions: lyricsOnly ? "reveal" : "off" } };
    if (lyricsOnly) {
      Object.assign(request, { lyricsOnly: true, footage: [] });
      const vocal = $("vocal-audio").value.trim();
      if (vocal) request.vocalAudio = vocal;
    } else {
      request.songId = song.id;
      if (regenerate && state.edit?.cuts.length) {
        const current = cutsInRange();
        request.regenerateFrom = { id: state.edit.id, ...(current ? { cuts: current.cuts } : {}) };
      }
      request.lyricsMode = "auto";
      delete request.lyricsScope;
      delete request.lyricsText;
    }
    const { id, result } = await runJob("/api/analyze", request);
    if (lyricsOnly) setEngineStatus("Local engine");
    const section = selectedSection();
    showWarnings(result.warnings || []);
    if (lyricsOnly && !result.words.length) {
      message($("status"), "No lyrics were timed. Try Paste lyrics, use a vocal stem, or adjust In and Out.");
      return;
    }
    if (!lyricsOnly) {
      const before = {
        edit: state.edit, plan: retainedPlan, footage: retainedFootage, note: recoveryNote,
        footageInput: $("footage").value,
        selected: lyricTimeline.selectedClip(), selections: lyricTimeline.selectedClips(), styleClip: videoStyleClip,
      };
      let edit = { id, ...result, cutSource, sourceFootage: media.footage, cutStart: result.start,
        sectionId: result.sectionId || section?.id };
      const picture = orderedPicture();
      if (picture) {
        const replaced = replaceClipSpan(picture, result, before.edit.footage);
        if (replaced.parkedIndices.length) {
          const combined = await prepareVideoInventory(before.edit.id, id, replaced.cuts, replaced.parkedIndices,
            media.footage, song, songSource.range());
          edit = { ...edit, ...combined.result, id: combined.id, cuts: combined.cuts, cutStart: replaced.start,
            sourceFootage: combined.sourceFootage, cutSource: currentCutSource(song.path, combined.sourceFootage),
            sectionId: section?.id ?? null };
        }
      }
      const after = {
        edit, footageInput: edit.sourceFootage.join(" | "),
        plan: null, footage: null, note: "", selected: null, selections: [], styleClip: null,
      };
      const restore = (snapshot) => {
        if (songSource.current() !== song) return false;
        state.edit = snapshot.edit;
        $("footage").value = snapshot.footageInput;
        retainedPlan = snapshot.plan;
        retainedFootage = snapshot.footage;
        recoveryNote = snapshot.note;
        flagChanged();
        lyricTimeline.setSelectedCut(snapshot.selected, snapshot.selections);
        showVideoStyle(snapshot.styleClip);
        updateDraftRecovery();
        updateInputMode();
        return true;
      };
      restore(after);
      editHistory.record("cuts", {
        label: before.edit?.cuts.length ? "regenerate video" : "generate video",
        undo: () => restore(before), redo: () => restore(after),
      });
    }
    if (lyricsOnly) {
      const snapshot = () => ({
        rows: lyrics.snapshot(), key: state.lyricsKey, coverage: state.lyricsCoverage,
        note: $("lyrics-note").textContent,
      });
      const before = snapshot();
      state.lyricsKey = key;
      state.lyricsCoverage = { start: result.start, end: result.start + result.duration };
      loadTimedLyrics(result);
      const after = snapshot();
      const restore = (saved) => {
        if (songSource.current() !== song) return false;
        state.lyricsCoverage = saved.coverage;
        state.lyricsKey = saved.key;
        lyrics.restoreSnapshot(saved.rows);
        state.lyricsKey = saved.key;
        $("lyrics-note").textContent = saved.note;
        updateInputMode();
        draftClient.queue();
        return true;
      };
      editHistory.record("lyrics", {
        label: before.coverage ? "regenerate lyrics" : "generate lyrics",
        undo: () => restore(before), redo: () => restore(after),
      });
    }
    updateReviewInfo(lyrics.readTimedWords().length);
    setBusy(true);
    flagChanged();
    if (lyricsOnly) {
      $("inspector-lyrics").open = true;
      const untimed = media.lyricsScope === "excerpt" && lyrics.hasUntimedWords();
      message($("status"), untimed ? "Check the words marked Set timing before exporting."
        : result.words.some((word) => word.review) ? "Check the words marked Review before exporting."
        : "Lyric timing is ready.");
      return;
    }
    const time = sourceTime();
    if (time === null || time < result.start || time >= result.start + result.duration) seekSong(result.start);
    if (state.lyricsCoverage &&
        (result.start < state.lyricsCoverage.start - .01 ||
          result.start + result.duration > state.lyricsCoverage.end + .01)) {
      message($("status"), "Cuts are ready. Regenerate lyrics to cover the expanded range.");
    } else {
      message($("status"), "Cuts are ready.");
    }
  } catch (error) {
    message($("status"), error.message, true);
  } finally {
    setBusy(false);
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  void analyzeEdit(false, event.submitter === $("analyze"));
});
$("time-lyrics").addEventListener("click", () => void analyzeEdit(true));
$("saved-lyrics-select").addEventListener("change", updateSavedLyricsControls);
$("save-selected-lyrics").addEventListener("click", () => {
  if ($("save-selected-lyrics").disabled) return;
  lyricGroupToSave = lyrics.copySelection(lyricTimeline.getStyleSelection());
  if (lyricGroupToSave.length) showSectionDialog("lyrics");
});
$("insert-saved-lyrics").addEventListener("click", () => insertSavedLyrics($("saved-lyrics-select").value));
$("delete-saved-lyrics").addEventListener("click", deleteSavedLyrics);
$("import-saved-lyrics").addEventListener("click", () => void transferSavedLyrics("import"));
$("export-saved-lyrics").addEventListener("click", () => void transferSavedLyrics("export"));
$("insert-saved-lyrics").addEventListener("dragstart", (event) => {
  if ($("insert-saved-lyrics").disabled) {
    event.preventDefault();
    return;
  }
  event.dataTransfer.effectAllowed = "copy";
  event.dataTransfer.setData(savedLyricsDragType, $("saved-lyrics-select").value);
});
$("undo-edit").addEventListener("click", () => applyHistory("undo"));
$("redo-edit").addEventListener("click", () => applyHistory("redo"));
document.addEventListener("keydown", (event) => {
  if (manualLyricPlacement.isActive() || lyricTimeline.isEditing() || document.querySelector("dialog[open]")) return;
  lyrics.handleLineShortcut(event);
});
document.addEventListener("keydown", (event) => {
  if (event.defaultPrevented || event.repeat || event.altKey || event.isComposing || event.ctrlKey === event.metaKey) return;
  const key = event.key.toLowerCase();
  if (key !== "z" && key !== "y") return;
  if (event.target.isContentEditable || event.target.closest?.(
    "textarea:read-write, input:read-write:is(:not([type]), [type=text], [type=search], [type=number], [type=email], [type=url], [type=tel], [type=password])",
  )) return;
  if (applyHistory(key === "y" || event.shiftKey ? "redo" : "undo")) {
    event.preventDefault();
  }
});
document.addEventListener("keydown", (event) => {
  if (event.defaultPrevented || event.repeat || event.altKey || event.shiftKey || event.isComposing ||
    event.ctrlKey === event.metaKey || event.target.isContentEditable || document.querySelector("dialog[open]")) return;
  const key = event.key.toLowerCase();
  const field = event.target.closest?.("input, textarea, select");
  if (field && !(key === "v" && field.id === "section-select")) return;
  if (key === "c" && window.getSelection()?.type !== "Range" && copyTimelineSelection()) {
    event.preventDefault();
  } else if (key === "v" && timelineClipboard && !state.busy) {
    event.preventDefault();
    void pasteTimelineSelection();
  }
});

$("render").addEventListener("click", async () => {
  if (state.busy || !state.edit) return;
  const settings = getSettings();
  const plan = cutsInRange();
  if (!plan) {
    message($("status"), "Generate video cuts for the current footage before exporting.", true);
    $("status").scrollIntoView({ block: "nearest" });
    return;
  }
  setBusy(true);
  try {
    const words = settings.captions === "off" ? [] : wordsInSpan(plan.start, plan.duration, true);
    await exportEdit(plan, words, settings);
  } catch (error) {
    message($("status"), error.message, true);
    $("status").scrollIntoView({ block: "nearest" });
  } finally {
    setBusy(false);
  }
});

for (const event of ["loadedmetadata", "emptied", "play", "pause", "ended", "seeking", "seeked", "timeupdate"]) {
  songSource.audio.addEventListener(event, updateTimelineTransport);
}
songSource.audio.addEventListener("pause", draftClient.queue);
timelinePlay.addEventListener("click", togglePlayback);
function handlePlaybackKey(event) {
  if (event.key !== " " || event.altKey || event.ctrlKey || event.metaKey || event.isComposing) return;
  const target = event.target;
  if (target.isContentEditable
    || target.matches?.(':is(textarea, input:not([type]), input[type="text"], input[type="search"]):read-write')) return;
  if ($("batch-panel").open) {
    event.preventDefault();
    if (event.type === "keydown" && !event.repeat) void batch.togglePlayback();
    return;
  }
  event.preventDefault();
  if (event.type === "keydown" && !event.repeat) void togglePlayback();
}
for (const keyEvent of ["keydown", "keyup"]) {
  document.addEventListener(keyEvent, handlePlaybackKey, { capture: true });
}
$("lyric-timeline-fit").addEventListener("click", lyricTimeline.fitRange);
$("review").addEventListener("input", ({ target }) => {
  if (target.closest("#words") && !target.classList.contains("word-line")) lyricsChanged();
});
$("lyrics-text").addEventListener("input", flagChanged);

function applyCaptionControl(field) {
  const control = $(field);
  if (control.disabled || (control.type === "number" && !validCaptionNumber(control))) return;
  if (applyWordStyleControl(field)) return;
  if (field === "lineSpacing") state.lineSpacingSet = true;
  if (Object.hasOwn(styleDefaults, field)) state.styleOverrides.add(field);
  updateCaptionStyle();
}

function finishCaptionControl() {
  if (wordStyleScope) showWordStyle(wordStyleScope.ids);
}

for (const field of wordStyleFields) {
  const control = $(field);
  if (field === "font" || field === "letterCase" || field === "layout") {
    control.addEventListener("change", () => {
      if (field === "layout") showParagraphAlignment();
      if (!wordStyleScope) return;
      applyCaptionControl(field);
      finishCaptionControl();
    });
    continue;
  }
  if (control.type === "range") {
    const editor = document.createElement("input");
    editor.type = "number";
    editor.step = control.step;
    if (field !== "textShadowAngle" && field !== "textTracking") editor.min = "0";
    const unit = control.dataset.effectUnit;
    const fieldset = control.closest("fieldset");
    const name = control.parentElement.querySelector("label").textContent;
    const group = control.closest(".caption-effect-slider") ? fieldset.querySelector("legend").textContent + " " : "";
    editor.setAttribute("aria-label", group + name + " value");
    control.parentElement.querySelector("output").replaceWith(editor);
    captionSliders.set(field, { minimum: Number(control.min), maximum: Number(control.max), editor });
    editor.addEventListener("input", () => {
      if (editor.disabled || !validCaptionNumber(editor, field)) return;
      setCaptionControl(control, editor.valueAsNumber);
      applyCaptionControl(field);
    });
    editor.addEventListener("change", finishCaptionControl);
    editor.addEventListener("blur", () => { editor.value = control.value; });
    showCaptionControl(control);
  }
  control.addEventListener("input", () => {
    showCaptionControl(control);
    applyCaptionControl(field);
  });
  control.addEventListener("change", finishCaptionControl);
}
for (const option of paragraphOptions) {
  option.addEventListener("click", () => {
    const layout = $("layout");
    if (layout.value === option.dataset.layout) return;
    layout.value = option.dataset.layout;
    layout.dispatchEvent(new Event("change", { bubbles: true }));
  });
}
$("word-style-project").addEventListener("click", showProjectStyle);
$("video-style-project").addEventListener("click", () => showVideoStyle(null));
$("video-look-select").addEventListener("change", ({ target }) => {
  const saved = state.videoLooks.find(({ id }) => id === target.value);
  if (state.busy || !saved) return;
  footageControls.load(saved.look);
  changeVideoStyle(true);
});
$("audition-look").addEventListener("click", () => setLookAudition(lookAudition === null));

const fontBrowser = $("font-browser");
const fontSearch = $("font-search");
const fontMatches = $("font-matches");
function paintFontMatches() {
  const selected = $("font").value;
  const terms = fontSearch.value.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
  const matching = Array.from($("font").options).filter(({ text }) => {
    const name = text.toLocaleLowerCase();
    return terms.every((term) => name.includes(term));
  });
  const visible = matching.slice(0, 24);
  const line = currentLyricWords().map(({ text }) => text).join(" ").slice(0, 54);
  const entries = visible.map(({ text, value }) => {
    const button = document.createElement("button");
    button.type = "button";
    button.value = value;
    button.setAttribute("aria-pressed", String(selected === value));
    const name = document.createElement("span");
    name.textContent = text;
    const sample = document.createElement("span");
    sample.setAttribute("aria-hidden", "true");
    sample.textContent = line;
    const face = localCaptionFace(value);
    sample.style.fontFamily = face.family;
    sample.style.fontWeight = String(face.weight);
    void face.pending?.then((loaded) => {
      if (loaded) sample.style.fontFamily = face.family;
    });
    button.append(name, sample);
    return button;
  });
  fontMatches.replaceChildren(...entries);
  $("font-search-status").textContent = !entries.length ? "No installed families match."
    : matching.length > visible.length ? `Showing ${visible.length} of ${matching.length}. Type a name to narrow the list.`
      : `${entries.length} ${entries.length === 1 ? "matching family" : "matching families"}`;
}

$("font-browser-open").addEventListener("click", () => {
  fontSearch.value = "";
  paintFontMatches();
  fontBrowser.showModal();
  fontSearch.focus();
});
$("font-browser-close").addEventListener("click", () => fontBrowser.close());
fontSearch.addEventListener("input", paintFontMatches);
fontSearch.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    event.preventDefault();
    fontBrowser.close();
  } else if (event.key === "ArrowDown" && fontMatches.firstElementChild) {
    event.preventDefault();
    fontMatches.firstElementChild.focus();
  }
});
fontMatches.addEventListener("click", (event) => {
  const chosen = event.target.closest("button");
  if (!chosen) return;
  const font = $("font");
  font.value = chosen.value;
  font.dispatchEvent(new Event("change", { bubbles: true }));
  fontBrowser.close();
});

const styleTabs = Array.from(document.querySelectorAll(".style-tabs [role=tab]"));
function selectStyleTab(next, focus = false) {
  for (const tab of styleTabs) {
    const current = tab === next;
    tab.setAttribute("aria-selected", String(current));
    tab.tabIndex = current ? 0 : -1;
    $(tab.getAttribute("aria-controls")).hidden = !current;
  }
  next.closest(".inspector-scroll").scrollTop = 0;
  if (focus) next.focus();
}
for (const tab of styleTabs) {
  tab.addEventListener("click", () => selectStyleTab(tab));
  tab.addEventListener("keydown", (event) => {
    const available = wordStyleScope ? styleTabs.filter((item) => !item.hasAttribute("data-project-style")) : styleTabs;
    const index = available.indexOf(tab);
    const next = {
      ArrowLeft: (index + available.length - 1) % available.length,
      ArrowRight: (index + 1) % available.length,
      Home: 0,
      End: available.length - 1,
    }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    selectStyleTab(available[next], true);
  });
}
$("guide-setting").addEventListener("change", updatePreviewFrame);
const previewTools = document.querySelector(".preview-tools");
previewTools.addEventListener("focusin", ({ target }) => {
  if (previewTools.scrollWidth <= previewTools.clientWidth) return;
  const control = target.type === "radio" ? target.nextElementSibling : target;
  const viewport = previewTools.getBoundingClientRect();
  const bounds = control.getBoundingClientRect();
  if (bounds.left < viewport.left) previewTools.scrollLeft += bounds.left - viewport.left;
  if (bounds.right > viewport.right) previewTools.scrollLeft += bounds.right - viewport.right;
});
const previewFrame = $("preview-frame");
const previewHome = previewFrame.parentElement;
const previewEnlarged = $("preview-enlarged");
const previewEnlarge = $("preview-enlarge");
const enlargedPreviewStage = $("enlarged-preview-stage");
function openEnlargedPreview() {
  if (previewEnlarge.disabled || lyricBox.visible() || document.querySelector("dialog[open]")) return;
  previewEnlarged.showModal();
  enlargedPreviewStage.append(previewFrame);
}
previewEnlarge.addEventListener("click", openEnlargedPreview);
previewFrame.addEventListener("click", openEnlargedPreview);
$("preview-close").addEventListener("click", () => previewEnlarged.close());
previewEnlarged.addEventListener("click", (event) => {
  if (event.target === previewEnlarged || event.target === enlargedPreviewStage) previewEnlarged.close();
});
previewEnlarged.addEventListener("close", () => {
  previewHome.prepend(previewFrame);
  previewEnlarge.focus({ preventScroll: true });
});
const skinDialog = $("skin-dialog");
const skinOptions = [...skinDialog.querySelectorAll("[data-choose-skin]")];
function setSkin(skin) {
  if (!skinOptions.some((option) => option.dataset.chooseSkin === skin)) return;
  document.documentElement.dataset.skin = skin;
  for (const option of skinOptions) {
    option.setAttribute("aria-pressed", String(option.dataset.chooseSkin === skin));
  }
}
$("skin-open").addEventListener("click", () => {
  message($("skin-notice"), "");
  skinDialog.showModal();
  skinDialog.querySelector('[aria-pressed="true"]').focus();
});
$("skin-close").addEventListener("click", () => skinDialog.close());
for (const option of skinOptions) {
  option.addEventListener("click", async () => {
    if (option.getAttribute("aria-pressed") === "true") {
      skinDialog.close();
      return;
    }
    for (const choice of skinOptions) choice.disabled = true;
    try {
      const { skin } = await api("/api/preferences/skin", { skin: option.dataset.chooseSkin });
      setSkin(skin);
      skinDialog.close();
    } catch (error) {
      message($("skin-notice"), error.message, true);
    } finally {
      for (const choice of skinOptions) choice.disabled = false;
      if (skinDialog.open) option.focus();
    }
  });
}
$("project-new").addEventListener("click", () => void newProject());
$("project-open").addEventListener("click", () => void openProject());
$("project-save").addEventListener("click", () => void saveProject());
window.addEventListener("pywebviewready", () => {
  updateSavedLyricsControls();
  void connectProjectControls();
});
void connectProjectControls();
document.addEventListener("keydown", (event) => {
  if (event.ctrlKey === event.metaKey || event.altKey || event.defaultPrevented || event.isComposing
    || $("project-controls").hidden || $("editor-confirmation").open) return;
  const key = event.key.toLowerCase();
  if (key === "s" || (key === "o" && !event.shiftKey)) {
    event.preventDefault();
    if (event.repeat) return;
    if (key === "s") void saveProject(event.shiftKey);
    else void openProject();
  }
});
$("draft-new").addEventListener("click", () => void startNewDraft());
document.addEventListener("change", ({ target }) => {
  if (target.form !== form) return;
  if (wordStyleScope && wordStyleFields.includes(target.id)) return;
  if (target.id === "accent" || target.id === "lineSpacing" || Object.hasOwn(styleDefaults, target.id)) return;
  if (target.id === "section-select") {
    void requestWorkingSection(selectedSection());
  } else if (target.id === "audio") {
    void requestWorkingSong(target.value);
  } else if (target.id === "footage" && retainedPlan && !audioRecovery) {
    void retryDraft({ footage: replacementFootage() });
  } else if (target.id && !target.hasAttribute("data-footage-value") && !["start", "end"].includes(target.id)) {
    flagChanged();
    updateInputMode();
    updatePreviewFrame();
  }
});

$("reveal").addEventListener("click", async () => {
  try {
    await window.pywebview.api.reveal(state.output.id);
  } catch (error) {
    message($("status"), error.message, true);
  }
});

async function choosePath(target, kind) {
  const picker = window.pywebview?.api?.pick;
  if (!picker) {
    target.focus();
    message($("status"), "Paste a local path here. Separate multiple footage paths with |.");
    return false;
  }
  try {
    const picked = await picker(kind);
    if (!Array.isArray(picked) || !picked.length) return false;
    target.value = picked.join(" | ");
    return true;
  } catch (error) {
    message($("status"), error.message, true);
    return false;
  }
}

for (const button of document.querySelectorAll("[data-pick]")) {
  button.addEventListener("click", async () => {
    const target = $(button.dataset.target || (button.dataset.pick === "audio" ? "audio" : "footage"));
    if (await choosePath(target, button.dataset.pick)) {
      if (target.id === "audio") {
        await requestWorkingSong(target.value);
        return;
      }
      if (target.id === "footage" && retainedPlan && !audioRecovery) {
        void retryDraft({ footage: parseFootage(target.value) });
      }
      flagChanged();
      message($("status"), "");
      if (target.id === "footage") void refreshClipCatalogue();
    }
  });
}

$("audio").addEventListener("keydown", (event) => {
  if (event.key !== "Enter") return;
  event.preventDefault();
  void requestWorkingSong(event.currentTarget.value);
});
$("footage").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || !retainedPlan) return;
  event.preventDefault();
  if (!audioRecovery) void retryDraft({ footage: replacementFootage() });
});
$("footage").addEventListener("change", () => void refreshClipCatalogue());
clipsPanel.addEventListener("toggle", () => void refreshClipCatalogue());
window.addEventListener("auto-content-clips-drop", ({ detail }) => void addBinClips(detail));

const songDrop = $("song-drop");
for (const event of ["dragenter", "dragover"]) {
  songDrop.addEventListener(event, (change) => {
    if (!change.dataTransfer.types.includes("Files")) return;
    change.preventDefault();
    change.dataTransfer.dropEffect = state.busy ? "none" : "copy";
    songDrop.classList.toggle("dragging", !state.busy);
  });
}
songDrop.addEventListener("dragleave", (event) => {
  if (!songDrop.contains(event.relatedTarget)) songDrop.classList.remove("dragging");
});
songDrop.addEventListener("drop", (event) => {
  event.preventDefault();
  songDrop.classList.remove("dragging");
  if (!state.busy && !window.pywebview?.api?.pick) {
    message(timelineNotice, "Use the desktop window to drop a song, or paste its local path here.", true);
  }
});
window.addEventListener("auto-content-song-drop", ({ detail: paths }) => {
  if (state.busy) return;
  if (!Array.isArray(paths) || paths.length !== 1 || typeof paths[0] !== "string") {
    message(timelineNotice, "Drop one song file, or use Browse to open it.", true);
    return;
  }
  if (audioRecovery) $("audio").value = paths[0];
  void requestWorkingSong(paths[0], { newSection: true });
});

$("section-new").addEventListener("click", () => showSectionDialog("create"));
$("section-delete").addEventListener("click", deleteWorkingSection);
let sectionDialogMode = null;
let sectionToRename = null;
let lyricGroupToSave = [];
const createSectionPrerequisite = "Load a song and place In and Out before creating a section.";
function showSectionDialog(mode, section = null) {
  sectionDialogMode = mode;
  sectionToRename = mode === "rename" ? section : null;
  const saveLyrics = mode === "lyrics";
  const action = saveLyrics ? "Save lyrics"
    : mode === "create" ? "Create section" : mode === "rename" ? "Rename section" : "Save section";
  $("section-dialog-title").textContent = saveLyrics ? "Save selected lyrics" : mode === "create" ? "New section" : action;
  $("section-name-label").textContent = saveLyrics ? "Name" : "Section name";
  $("confirm-section").textContent = action;
  $("section-name").value = section?.name || "";
  const needsRange = mode === "create" && !songSource.range()?.placed;
  message($("section-notice"), needsRange ? createSectionPrerequisite : "");
  $("section-dialog").showModal();
  $("section-name").focus();
  $("section-name").select();
}
$("section-rename").addEventListener("click", () => {
  if ($("section-rename").disabled) return;
  const section = selectedSection();
  showSectionDialog(section ? "rename" : "create", section);
});
$("save-timing").addEventListener("click", () => {
  if (!$("save-timing").disabled) showSectionDialog("save", selectedSection());
});
$("cancel-section").addEventListener("click", () => $("section-dialog").close());
$("section-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if ($("confirm-section").disabled || state.busy) return;
  const name = $("section-name").value.trim();
  if (sectionDialogMode === "lyrics") {
    if (!name) {
      message($("section-notice"), "Name the selected lyrics.", true);
      return;
    }
    $("confirm-section").disabled = true;
    setBusy(true);
    try {
      const { id, groups } = await api("/api/lyric-groups", {
        name, words: lyricGroupToSave, baseStyle: projectWordStyle(),
      });
      showSavedLyrics(groups, id);
      window.sessionStorage.setItem(versionsChangedKey, "true");
      $("section-dialog").close();
      message($("word-notice"), "Saved " + name + ".");
    } catch (error) {
      message($("section-notice"), error.message, true);
    } finally {
      setBusy(false);
      $("confirm-section").disabled = false;
    }
    return;
  }
  const song = songSource.current();
  const range = songSource.range();
  const creating = sectionDialogMode === "create";
  const rename = sectionToRename;
  if (creating && (!song || !range?.placed)) {
    message($("section-notice"), createSectionPrerequisite, true);
    return;
  }
  if (!creating && (rename ? $("section-rename").disabled : $("save-timing").disabled || !song || !range?.placed)) return;
  if (!name) {
    message($("section-notice"), "Name this song section.", true);
    return;
  }
  $("confirm-section").disabled = true;
  setBusy(true);
  try {
    if (rename) {
      if (name !== rename.name) {
        if (!await draftClient.flush()) {
          message($("section-notice"), "Finish saving the current edit before renaming this section.", true);
          return;
        }
        const { sections } = await api("/api/sections/rename", {
          id: rename.id, revision: rename.revision, previousName: rename.name, name,
          draftRevision: draftClient.revision(),
        });
        state.sections = sections;
        showSections(rename.id);
        message($("status"), "Song section renamed.");
      }
      $("section-dialog").close();
      return;
    }
    const original = selectedSection();
    const section = creating ? null : original;
    const start = range.start;
    const duration = range.end - range.start;
    const plan = cutsInRange();
    const words = wordsInSpan(start, duration, true);
    if (!await draftClient.flush()) {
      message($("section-notice"), "Finish saving the current edit before saving this section.", true);
      return;
    }
    const { id, sections, draftRevision } = await api("/api/sections", {
      ...(section ? { id: section.id, revision: section.revision } : {}),
      ...(plan ? { analysisId: state.edit.id, cuts: plan.cuts } : {}),
      name, songId: song.id, start, duration, words, draftRevision: draftClient.revision(),
      settings: getSettings(), settingsSnapshot: true,
    });
    state.sections = sections;
    editHistory.clear();
    showSections(id);
    const selected = selectedSection();
    if (plan) {
      state.edit.sectionId = id;
      state.edit.sectionRevision = selected?.revision;
    }
    state.lyricsKey = currentLyricsKey();
    songSource.applySelection(selected);
    rememberApprovedSection(selected);
    updateInputMode();
    draftClient.start(draftRevision);
    $("section-dialog").close();
    message($("status"), creating ? "Song section created." : "Song section saved.");
  } catch (error) {
    message($("section-notice"), error.message, true);
  } finally {
    setBusy(false);
    $("confirm-section").disabled = false;
  }
});

function openSaveLook(type) {
  if (state.busy || $("save-dialog").open || $("save-template").disabled) return;
  saveLookType = type;
  const video = type === "video";
  const chosen = video ? $("video-look-select").value : lookPicker.current()?.id;
  const existing = (video ? state.videoLooks : state.templates).find(({ id }) => id === chosen);
  $("save-look-title").textContent = video ? "Save video look" : "Save look";
  $("template-name").value = existing?.name ?? "";
  message($("template-notice"), "");
  $("save-dialog").showModal();
  $("template-name").focus();
  $("template-name").select();
}

$("open-save").addEventListener("click", () => openSaveLook("full"));
$("save-video-look").addEventListener("click", () => openSaveLook("video"));
$("cancel-save").addEventListener("click", () => $("save-dialog").close());
$("template-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if ($("save-template").disabled) return;
  const name = $("template-name").value.trim();
  if (!name) {
    message($("template-notice"), "Enter a name for this look.", true);
    return;
  }
  $("save-template").disabled = true;
  try {
    if (saveLookType === "video") {
      const { videoLooks } = await api("/api/video-looks", { name, look: footageControls.get() ?? {} });
      showVideoLooks(videoLooks, videoLooks.find((look) => look.name === name)?.id);
    } else {
      const existing = state.templates.find((template) => template.name.toLowerCase() === name.toLowerCase());
      const { templates } = await api("/api/templates", {
        name, settings: getSettings(), settingsSnapshot: true, ...(existing ? { id: existing.id } : {}),
      });
      state.templates = templates;
      lookPicker.setLooks(builtIns, templates, templates.find((template) => template.name === name)?.id);
    }
    $("save-dialog").close();
    message($("status"), "Look saved.");
  } catch (error) {
    message($("template-notice"), error.message, true);
  } finally {
    $("save-template").disabled = false;
  }
});

lookPicker.setLooks(builtIns, state.templates);
updatePreviewFrame();
blankProject = captureProject();
setBusy(true);
let offerModelAtStartup = false;
try {
  const [result, draft, savedLyrics] = await Promise.all([api("/api/state"), api("/api/draft"), api("/api/lyric-groups")]);
  setSkin(result.skin);
  state.templates = result.templates;
  showVideoLooks(result.videoLooks);
  showFontFamilies(result.fonts);
  lookPicker.setLooks(builtIns, state.templates);
  showSections();
  blankProject = captureProject();
  showSavedLyrics(savedLyrics.groups);
  state.modelReady = result.modelReady;
  if (!state.modelReady) setEngineStatus("Lyrics model missing", true);
  openingEditor = editorProjectFingerprint(draft.draft);
  await restoreDraft(draft);
  editorReady = true;
  offerModelAtStartup = result.modelSetupPrompt;
} catch (error) {
  setEngineStatus("Engine unavailable", true);
  message($("status"), error.message, true);
} finally {
  projectBaseline = captureProject();
  openingEditor = null;
  setBusy(false);
  void refreshClipCatalogue();
}
if (!await checkProjectRequests() && offerModelAtStartup) void offerLyricModel();
