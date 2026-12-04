import { clipFPS, clipFrame } from "./clip-edits.js";
import { createClipPreview } from "./clip-preview.js";
import { createFootagePreview } from "./footage-preview.js";
import { createLiveLyrics } from "./live-lyrics.js";

const $ = (id) => document.getElementById(id);
const sectionKey = (version, sectionId) => JSON.stringify([version, sectionId]);

const formatTime = (seconds) => {
  const centiseconds = Math.round(Math.max(0, seconds) * 100);
  const minutes = Math.floor(centiseconds / 6000);
  const remainder = (centiseconds % 6000) / 100;
  return minutes + ":" + remainder.toFixed(2).padStart(5, "0");
};

const pollDelay = () => new Promise((resolve) => setTimeout(resolve, 400));
const localAudioUrl = (url) => typeof url === "string" && /^\/[a-z][a-z0-9/_-]*$/i.test(url);
const thumbnailUrl = /^\/thumbnail\/[a-z0-9_-]+$/i;
const stripSizes = { "9:16": [72, 128], "1:1": [120, 120], "16:9": [160, 90] };
const concurrentStrips = 2;

function layOutFilmstrip(row, strip) {
  const { frames, settings } = strip;
  const aspect = Object.hasOwn(stripSizes, settings.aspect) ? settings.aspect : "9:16";
  row.strip.dataset.aspect = aspect;
  row.stripData = strip;
  row.frames = frames.map((frame) => {
    const cell = document.createElement("div");
    cell.className = "batch-filmstrip-frame";
    cell.title = formatTime(frame.time);
    return { ...frame, cell, state: "waiting" };
  });
  row.representative = row.frames.find((frame) => frame.thumbnailUrl) ?? row.frames[0];
  row.strip.replaceChildren(...row.frames.map((frame) => frame.cell));
}

function createBatchPlayer(element, { runJob, message, recoverAudio }) {
  const audio = element.querySelector("audio");
  const frame = element.querySelector(".batch-preview-frame");
  const play = element.querySelector(".batch-play");
  const seek = element.querySelector(".batch-seek");
  const clock = element.querySelector(".batch-clock");
  const audioStatus = element.querySelector(".batch-audio-status");
  const lyrics = createLiveLyrics(element.querySelector(".batch-lyrics"));
  const footage = createClipPreview({
    mount: element.querySelector(".batch-footage"), runJob,
    onStatus: (text, error) => message(element.querySelector(".batch-picture-status"), text, error),
  });
  let timeline = null;
  let duration = 0;
  let position = 0;
  let animation = 0;
  let busy = false;
  let audioUrl = null;

  function render() {
    seek.value = String(position);
    const time = formatTime(position) + " / " + formatTime(duration);
    if (clock.textContent !== time) {
      clock.textContent = time;
      seek.setAttribute("aria-valuetext", time);
    }
    const playing = !audio.paused;
    play.textContent = playing ? "Pause" : "Play";
    play.disabled = busy || !audioUrl || audio.readyState < 1 || Boolean(audio.error);
    if (!timeline) return;
    // Display the last frame of the excerpt when the playhead rests at Out.
    const pictureTime = position < duration ? position : Math.max(0, clipFrame(duration) - 1) / clipFPS;
    lyrics.render(pictureTime);
    footage.render(pictureTime, playing && !audio.seeking && position < duration);
  }

  function stopAtOut() {
    audio.pause();
    position = duration;
    render();
  }

  function tick() {
    animation = 0;
    if (!timeline || audio.paused) return;
    if (!audio.seeking) {
      const elapsed = audio.currentTime - timeline.start;
      if (elapsed >= duration) {
        stopAtOut();
        return;
      }
      position = Math.max(0, elapsed);
    }
    render();
    animation = requestAnimationFrame(tick);
  }

  function setPosition(seconds) {
    position = Math.min(duration, Math.max(0, seconds));
    if (timeline && audioUrl && audio.readyState >= 1) audio.currentTime = timeline.start + position;
    if (position === duration && !audio.paused) stopAtOut();
    else render();
  }

  function setAudio(url) {
    audioUrl = url;
    audio.src = url;
    message(audioStatus, "Loading audio…");
    audio.load();
    render();
  }

  async function togglePlayback() {
    if (play.disabled) return;
    if (!audio.paused) {
      audio.pause();
      return;
    }
    if (position === duration) setPosition(0);
    const source = audioUrl;
    try {
      await audio.play();
    } catch (error) {
      if (audioUrl === source && !audio.error && error.name !== "AbortError") {
        message(audioStatus, "The section audio could not play. Try again.", true);
      }
    }
  }

  audio.addEventListener("loadedmetadata", () => {
    if (!timeline || !audioUrl) return;
    setPosition(position);
    message(audioStatus, "");
  });
  audio.addEventListener("play", () => {
    if (!animation && timeline) animation = requestAnimationFrame(tick);
    render();
  });
  audio.addEventListener("pause", () => {
    if (animation) cancelAnimationFrame(animation);
    animation = 0;
    render();
  });
  audio.addEventListener("ended", () => { if (timeline) stopAtOut(); });
  audio.addEventListener("timeupdate", () => {
    if (timeline && !audio.paused && !audio.seeking && audio.currentTime >= timeline.start + duration) stopAtOut();
  });
  audio.addEventListener("error", () => {
    if (!audioUrl || !audio.error) return;
    render();
    void recoverAudio();
  });
  seek.addEventListener("input", () => { if (Number.isFinite(seek.valueAsNumber)) setPosition(seek.valueAsNumber); });
  play.addEventListener("click", () => void togglePlayback());

  return {
    mount(row) {
      row.preview.append(element);
      element.setAttribute("aria-label", row.name + " preview");
      frame.dataset.aspect = "9:16";
      duration = row.duration;
      seek.max = String(duration);
      setPosition(row.position);
    },
    show(data) {
      timeline = data;
      frame.dataset.aspect = data.settings.aspect;
      duration = data.duration;
      seek.max = String(duration);
      footage.setLook(data.settings.footageLook);
      footage.set({ analysisId: data.analysisId, cuts: data.cuts, framing: data.settings.framing });
      void lyrics.set({ words: data.words, settings: data.settings, duration });
      setAudio(data.audioUrl);
      setPosition(position);
    },
    clear() {
      const saved = position;
      timeline = null;
      audio.pause();
      if (animation) cancelAnimationFrame(animation);
      animation = 0;
      if (audioUrl) {
        audioUrl = null;
        audio.removeAttribute("src");
        audio.load();
      }
      lyrics.clear();
      footage.clear();
      message(audioStatus, "");
      element.remove();
      return saved;
    },
    pause: () => audio.pause(),
    setBusy(value) { busy = value; render(); },
    audioStatus,
    setAudio,
    togglePlayback,
  };
}

export function createBatchEditor({
  api, runJob, pausePlayback, message, flush, chooseFolder, onExportStatus, prepareExportCaptions,
}) {
  const panel = $("batch-panel");
  const trigger = $("batch-open");
  const close = $("batch-close");
  const exportButton = $("render-batch");
  const exportSelected = $("render-batch-selected");
  const groups = $("batch-variants");
  const notice = $("batch-notice");
  const draftTemplate = $("batch-draft-template");
  const sectionTemplate = $("batch-section-template");
  let review = null;
  let activePreview = null;
  let player = null;
  let busy = false;
  let exporting = false;
  let lastExport = null;

  function updateActions() {
    trigger.disabled = busy;
    exportButton.disabled = busy || exporting || !review?.rows.size;
    exportSelected.disabled = busy || exporting || !review?.selected.size;
    for (const row of review?.rows.values() ?? []) row.checkbox.disabled = busy;
    player?.setBusy(busy);
  }

  function selectRow(current, row, mode) {
    if (review !== current || busy) return;
    const { selected } = current;
    if (mode === "single") {
      for (const entry of selected) {
        entry.checkbox.checked = false;
        entry.card.dataset.selected = "false";
      }
      selected.clear();
      selected.add(row);
    } else if (mode === "toggle" ? !selected.has(row) : row.checkbox.checked) {
      selected.add(row);
    } else {
      selected.delete(row);
    }
    row.checkbox.checked = selected.has(row);
    row.card.dataset.selected = String(row.checkbox.checked);
    updateActions();
  }

  const isOpen = (current) => panel.open && review === current;

  function cancelPreviewScope(id) {
    if (id) void api("/api/previews/cancel", { id }).catch(() => {});
  }

  function scopedRequest(current, row) {
    return { revision: current.revision, version: row.version, sectionId: row.sectionId,
      ...(current.previewScope && { previewScope: current.previewScope }) };
  }

  function startVisibleFilmstrips(current) {
    if (!isOpen(current) || activePreview) return;
    for (const row of current.visible) {
      if (current.loadingStrips === concurrentStrips) break;
      if (row.startedStrip) continue;
      row.startedStrip = true;
      current.loadingStrips += 1;
      void loadFilmstrip(current, row);
    }
    const visible = [...current.visible];
    const waitingForRepresentative = visible.some((row) => !row.frames || row.representative.state !== "done");
    for (const row of visible) {
      if (current.loadingFrames === concurrentStrips) break;
      const frame = waitingForRepresentative ? row.representative : row.frames?.find((entry) => entry.state === "waiting");
      if (frame?.state !== "waiting") continue;
      frame.state = "loading";
      current.loadingFrames += 1;
      void loadStripFrame(current, row, frame);
    }
    scheduleCaption(current);
  }

  async function loadFilmstrip(current, row) {
    try {
      const result = await api("/api/project-batch/filmstrip", scopedRequest(current, row), { signal: current.abort.signal });
      if (!isOpen(current)) return;
      if (!Array.isArray(result?.frames) || !Array.isArray(result.words) || !result.settings ||
          !Number.isFinite(result.duration) || result.duration <= 0 || !result.frames.length ||
          result.frames.some((frame) => !Number.isFinite(frame?.time) || frame.time < 0 || frame.time >= result.duration)) {
        throw new Error("Timeline frames are unavailable.");
      }
      layOutFilmstrip(row, result);
      message(row.stripStatus, "");
    } catch (error) {
      if (isOpen(current)) {
        row.finishedStrip = true;
        current.visible.delete(row);
        current.observer.unobserve(row.strip);
        message(row.stripStatus, error.message, true);
      }
    } finally {
      current.loadingStrips -= 1;
      startVisibleFilmstrips(current);
    }
  }

  async function loadStripFrame(current, row, frame) {
    const { thumbnailUrl: url, cell, time } = frame;
    const { settings, words } = row.stripData;
    let image = null;
    try {
      if (url && thumbnailUrl.test(url)) {
        image = document.createElement("img");
        image.alt = "";
        image.decoding = "async";
        image.style.objectFit = settings.framing === "fit" ? "contain" : "cover";
        row.stripImages.push(image);
        image.src = current.previewScope ? `${url}?previewScope=${encodeURIComponent(current.previewScope)}` : url;
        await image.decode();
      } else {
        await Promise.resolve();
      }
      if (!isOpen(current)) return;
      if (image) {
        const look = frame.footageLook ?? settings.footageLook;
        if (look && Object.values(look).some(Boolean)) {
          const footage = createFootagePreview(cell);
          footage.picture.append(image);
          footage.set(look);
          footage.render(time);
          row.resetLooks.push(footage.dispose);
        } else {
          cell.append(image);
        }
      }
    } catch {
      image?.removeAttribute("src");
    } finally {
      frame.state = "done";
      current.loadingFrames -= 1;
      if (isOpen(current)) {
        if (words.length && settings.captions !== "off") current.captions.push({ row, frame });
        if (row.frames.every((entry) => entry.state === "done")) {
          row.finishedStrip = true;
          current.visible.delete(row);
          current.observer.unobserve(row.strip);
        }
      }
      startVisibleFilmstrips(current);
    }
  }

  function scheduleCaption(current) {
    if (!isOpen(current) || current.captionAnimation || current.paintingCaption || !current.captions.length ||
        activePreview) return;
    current.captionAnimation = requestAnimationFrame(() => {
      current.captionAnimation = 0;
      if (!isOpen(current) || activePreview) return;
      void paintStripCaption(current);
    });
  }

  async function paintStripCaption(current) {
    const { row, frame } = current.captions.shift();
    current.paintingCaption = true;
    try {
      current.scratch ??= document.createElement("canvas");
      current.lyrics ??= createLiveLyrics(current.scratch);
      if (current.captionRow !== row) {
        current.lyrics.clear();
        await current.lyrics.set(row.stripData);
        current.captionRow = row;
      }
      if (!isOpen(current)) return;
      if (activePreview) {
        current.captions.unshift({ row, frame });
        return;
      }
      current.lyrics.render(frame.time);
      if (current.scratch.hidden) return;
      const caption = document.createElement("canvas");
      caption.className = "batch-filmstrip-lyrics";
      [caption.width, caption.height] = stripSizes[row.strip.dataset.aspect];
      caption.getContext("2d").drawImage(current.scratch, 0, 0, caption.width, caption.height);
      frame.cell.append(caption);
    } catch {
      if (isOpen(current)) message(row.stripStatus, "Some caption samples could not be drawn.", true);
    } finally {
      current.paintingCaption = false;
      scheduleCaption(current);
    }
  }

  function watchFilmstrips(current) {
    current.observer = new IntersectionObserver((entries) => {
      if (!panel.open || review !== current) return;
      for (const entry of entries) {
        const row = current.strips.get(entry.target);
        if (!row || row.finishedStrip) continue;
        if (entry.isIntersecting) current.visible.add(row);
        else current.visible.delete(row);
      }
      startVisibleFilmstrips(current);
    }, { root: panel });
    for (const target of current.strips.keys()) current.observer.observe(target);
  }

  function closePreview() {
    if (!activePreview) return;
    const { row } = activePreview;
    activePreview = null;
    row.position = player.clear();
    row.preview.hidden = true;
    row.toggle.textContent = "Preview";
    row.toggle.setAttribute("aria-expanded", "false");
  }

  async function recoverAudio() {
    const selection = activePreview;
    if (!selection || selection.recoveringAudio) return;
    const { row, request } = selection;
    if (selection.recoveredAudio) {
      message(player.audioStatus, "The soundtrack could not play. Reopen the preview to retry.", true);
      return;
    }
    selection.recoveringAudio = true;
    selection.recoveredAudio = true;
    const active = () => panel.open && activePreview === selection;
    try {
      message(player.audioStatus, "Preparing audio…");
      const result = await runJob("/api/project-batch/audio", request,
        (stage) => { if (active()) message(player.audioStatus, stage); }, active);
      if (!active()) return;
      const url = result?.result?.audioUrl;
      if (!localAudioUrl(url)) throw new Error("The soundtrack could not be prepared for playback.");
      row.timeline.audioUrl = url;
      player.setAudio(url);
    } catch (error) {
      if (active()) message(player.audioStatus, error.message, true);
    } finally {
      selection.recoveringAudio = false;
    }
  }

  async function togglePreview(current, row) {
    const retry = activePreview?.row === row && activePreview.failed;
    const same = activePreview?.row === row;
    closePreview();
    if (same && !retry) {
      startVisibleFilmstrips(current);
      return;
    }
    player ??= createBatchPlayer($("batch-player-template").content.firstElementChild.cloneNode(true), {
      runJob: (path, payload, ...callbacks) => runJob(path, {
        ...payload, ...(review?.previewScope && { previewScope: review.previewScope }),
      }, ...callbacks), message, recoverAudio,
    });
    const request = scopedRequest(current, row);
    const selection = { row, request, failed: false, recoveringAudio: false, recoveredAudio: false };
    activePreview = selection;
    row.preview.hidden = false;
    row.toggle.textContent = "Hide preview";
    row.toggle.setAttribute("aria-expanded", "true");
    player.mount(row);
    player.setBusy(busy);
    const active = () => panel.open && activePreview === selection;
    try {
      if (!row.timeline) {
        message(row.previewStatus, "Loading timeline…");
        row.pending ??= api("/api/project-batch/timeline", request, { signal: current.abort.signal })
          .finally(() => { row.pending = null; });
        const timeline = await row.pending;
        if (!active()) return;
        if (!localAudioUrl(timeline?.audioUrl) || !Number.isFinite(timeline.start) || timeline.start < 0 ||
            !Number.isFinite(timeline.duration) || timeline.duration <= 0 || !timeline.settings ||
            !Array.isArray(timeline.cuts) || !Array.isArray(timeline.words)) {
          throw new Error("The section timeline is unavailable.");
        }
        row.timeline = timeline;
      }
      message(row.previewStatus, "");
      player.show(row.timeline);
    } catch (error) {
      if (active()) {
        message(row.previewStatus, error.message, true);
        selection.failed = true;
        row.toggle.textContent = "Retry preview";
        row.timeline = null;
      }
    }
  }

  function sectionCard(current, draft, section) {
    const card = sectionTemplate.content.firstElementChild.cloneNode(true);
    const title = card.querySelector("h4");
    title.textContent = section.name;
    const span = formatTime(section.start) + " – " + formatTime(section.end);
    card.querySelector(".batch-range").textContent = section.hasFootage ? span : span + " · No video cuts";
    const row = {
      card, version: draft.number, sectionId: section.id, name: section.name, duration: section.end - section.start,
      checkbox: card.querySelector(".batch-section-select"),
      toggle: card.querySelector(".batch-preview-toggle"), strip: card.querySelector(".batch-filmstrip"),
      stripStatus: card.querySelector(".batch-filmstrip-status"), stripImages: [], resetLooks: [],
      preview: card.querySelector(".batch-preview"),
      previewStatus: card.querySelector(".batch-preview-status"),
      exportStatus: card.querySelector(".batch-file-status"),
      reveal: card.querySelector(".batch-file-reveal"),
      timeline: null, pending: null, outputId: null, position: 0,
    };
    const position = current.rows.size + 1;
    title.id = "batch-section-title-" + position;
    row.preview.id = "batch-section-preview-" + position;
    row.toggle.setAttribute("aria-describedby", title.id);
    row.toggle.setAttribute("aria-controls", row.preview.id);
    row.checkbox.setAttribute("aria-label", `Select ${section.name} in ${draft.name ?? "Draft " + draft.number}`);
    row.checkbox.setAttribute("aria-keyshortcuts", "Enter");
    current.rows.set(sectionKey(row.version, row.sectionId), row);
    current.strips.set(row.strip, row);
    row.toggle.addEventListener("click", () => void togglePreview(current, row));
    row.checkbox.addEventListener("change", () => selectRow(current, row, "checkbox"));
    row.checkbox.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.repeat || event.isComposing) return;
      event.preventDefault();
      selectRow(current, row, "toggle");
    });
    card.addEventListener("click", (event) => {
      if (event.target.closest?.("button, input, a, .batch-preview")) return;
      selectRow(current, row, event.shiftKey ? "toggle" : "single");
    });
    row.reveal.addEventListener("click", async () => {
      try {
        if (!await window.pywebview.api.reveal(row.outputId)) {
          throw new Error("The exported MP4 could not be shown in its folder.");
        }
      } catch (error) {
        message(row.exportStatus, error.message, true);
      }
    });
    return card;
  }

  async function openReview() {
    if (panel.open || busy) return;
    pausePlayback();
    const current = {
      revision: null, rows: new Map(), selected: new Set(), strips: new Map(), visible: new Set(),
      abort: new AbortController(), loadingStrips: 0, loadingFrames: 0, captions: [],
    };
    review = current;
    groups.replaceChildren();
    panel.showModal();
    message(notice, "Loading drafts and song sections…");
    updateActions();
    const active = () => panel.open && review === current;
    try {
      if (!await flush()) throw new Error("Save the current draft before opening Batch Export.");
      if (!active()) return;
      const { revision, drafts, previewScope } = await api("/api/project-batch?previewScope=1");
      if (!active()) {
        cancelPreviewScope(previewScope);
        return;
      }
      current.revision = revision;
      current.previewScope = previewScope;
      const cards = drafts.map((draft) => {
        const group = draftTemplate.content.firstElementChild.cloneNode(true);
        group.querySelector("h3").textContent = draft.name ?? "Draft " + draft.number;
        group.querySelector(".batch-sections").append(
          ...draft.sections.map((section) => sectionCard(current, draft, section)),
        );
        return group;
      });
      if (current.rows.size) {
        groups.replaceChildren(...cards);
        // An edited draft can reuse a version number and section ID from the submitted batch.
        if (lastExport?.revision === revision) {
          for (const [key, update] of lastExport.rows) {
            const row = current.rows.get(key);
            if (row) paintExportRow(row, update);
          }
        }
        watchFilmstrips(current);
      }
      paintExportNotice();
    } catch (error) {
      if (active()) message(notice, error.message, true);
    } finally {
      if (active()) updateActions();
    }
  }

  function paintExportRow(row, { text, error, outputId }) {
    row.outputId = outputId;
    row.reveal.hidden = !outputId || !window.pywebview?.api?.reveal;
    message(row.exportStatus, text, error);
  }

  function paintExportNotice() {
    if (review?.revision == null) return;
    const report = lastExport?.notice;
    if (!review.rows.size && !report?.inProgress) {
      message(notice, "Mark a song range or save a song section to preview and export it across your drafts.");
      return;
    }
    const prefix = lastExport?.revision === review.revision ? "" : "Previous edit · ";
    message(notice, report ? prefix + report.text : "", report?.error);
  }

  function reportExport(batch, text, error, inProgress) {
    lastExport = batch;
    batch.notice = { text, error, inProgress };
    paintExportNotice();
    onExportStatus("Batch export · " + text, error);
  }

  function reportFile(batch, key, text, error = false, outputId = null) {
    const update = { text, error, outputId };
    batch.rows.set(key, update);
    if (review?.revision !== batch.revision) return;
    const row = review.rows.get(key);
    if (row) paintExportRow(row, update);
  }

  async function waitForExport(job) {
    while (true) {
      const state = await api("/api/jobs/" + encodeURIComponent(job.id));
      if (state.status === "error") throw new Error(state.error || "The export failed.");
      if (state.status === "cancelled") throw new Error(state.error || "The export was canceled.");
      if (state.status === "done") return state.result;
      await pollDelay();
    }
  }

  async function exportBatch(event) {
    event.preventDefault();
    const selectedOnly = event.submitter === exportSelected;
    if ((selectedOnly ? exportSelected : exportButton).disabled) return;
    const { revision } = review;
    const requested = [...review.rows.values()]
      .filter((row) => !selectedOnly || review.selected.has(row))
      .map(({ version, sectionId }) => ({ version, sectionId }));
    const selection = selectedOnly ? { selected: requested } : {};
    const batch = lastExport?.revision === revision ? lastExport : { revision, rows: new Map() };
    exporting = true;
    player?.pause();
    updateActions();
    try {
      const destination = await chooseFolder();
      if (!destination) return;
      reportExport(batch, "Queueing videos…", false, true);
      const { jobs } = await api("/api/project-batch/export", {
        revision, destination, previewCaptions: true, ...selection,
      });
      const exports = new Map(jobs.map((job) => [sectionKey(job.version, job.sectionId), job]));
      let saved = 0;
      let failed = 0;
      const total = requested.length;
      function progress(stage) {
        const summary = saved + " of " + total + " saved" + (failed ? " · " + failed + " failed" : "");
        const finished = saved + failed === total;
        const status = stage ? stage + " · " + summary : finished ? summary + "." : summary;
        reportExport(batch, status, failed > 0, !finished);
      }
      const queued = [];
      for (const { version, sectionId } of requested) {
        const key = sectionKey(version, sectionId);
        const job = exports.get(key);
        if (job?.id) {
          queued.push({ key, job });
          reportFile(batch, key, "Queued…");
        } else {
          failed += 1;
          reportFile(batch, key, job?.error || "The export was not queued.", true);
        }
      }
      progress();
      for (const { key, job } of queued) {
        try {
          let preparing = false;
          await prepareExportCaptions(job.id, (stage) => {
            preparing = true;
            reportFile(batch, key, stage);
            progress(stage);
          });
          reportFile(batch, key, "Exporting…");
          if (preparing) progress();
          const output = await waitForExport(job);
          saved += 1;
          reportFile(batch, key, output?.fileName ? "Saved " + output.fileName : "MP4 saved.", false, job.id);
        } catch (error) {
          failed += 1;
          reportFile(batch, key, error.message, true);
        }
        progress();
      }
    } catch (error) {
      reportExport(batch, error.message, true, false);
    } finally {
      exporting = false;
      updateActions();
    }
  }

  function releaseReview() {
    const current = review;
    if (!current) return;
    review = null;
    current.abort.abort();
    cancelPreviewScope(current.previewScope);
    closePreview();
    current.observer?.disconnect();
    if (current.captionAnimation) cancelAnimationFrame(current.captionAnimation);
    current.captions.length = 0;
    groups.replaceChildren();
    for (const row of current.rows.values()) {
      for (const image of row.stripImages) image.removeAttribute("src");
      for (const reset of row.resetLooks) reset();
      row.stripImages.length = 0;
      row.resetLooks.length = 0;
    }
    updateActions();
    trigger.focus({ preventScroll: true });
  }

  function dismiss() {
    panel.close();
    releaseReview();
  }

  trigger.addEventListener("click", () => void openReview());
  close.addEventListener("click", dismiss);
  panel.addEventListener("cancel", (event) => {
    event.preventDefault();
    dismiss();
  });
  panel.addEventListener("close", () => { if (!panel.open) releaseReview(); });
  $("batch-form").addEventListener("submit", exportBatch);
  return {
    setBusy(value) { busy = value; updateActions(); },
    togglePlayback() { if (activePreview) return player.togglePlayback(); },
  };
}
