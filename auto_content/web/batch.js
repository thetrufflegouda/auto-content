import { clipWithSource } from "./clip-edits.js";
import { createClipPreview } from "./clip-preview.js";
import { createDraftClient } from "./draft-client.js";
import { batchProjectFingerprint } from "./project-changes.js";
import { createLiveLyrics } from "./live-lyrics.js";

const $ = (id) => document.getElementById(id);
const formatTime = (seconds) => {
  const centiseconds = Math.floor(Math.max(0, seconds) * 100);
  const minutes = Math.floor(centiseconds / 6000);
  const remainder = (centiseconds % 6000) / 100;
  return minutes + ":" + remainder.toFixed(2).padStart(5, "0");
};

export function reassignBatchShots(cuts, footage, locked, preserveOrder = false, random = Math.random) {
  let previous = null;
  const longest = Math.max(...footage.map((clip) => clip.duration));
  return cuts.map((cut, index) => {
    if (locked.has(index)) {
      previous = cut.file;
      return cut;
    }
    if (preserveOrder) {
      const clip = footage[index % footage.length];
      previous = clip.id;
      return clipWithSource(cut, clip);
    }
    const duration = cut.end - cut.start;
    const candidates = footage.filter((clip) => clip.duration >= Math.min(duration, longest));
    const different = candidates.filter((clip) => clip.id !== cut.file);
    const varied = different.filter((clip) => clip.id !== previous);
    const pool = varied.length ? varied : different.length ? different : candidates;
    const clip = pool[Math.floor(random() * pool.length)];
    previous = clip.id;
    return clipWithSource(cut, clip, random());
  });
}

export function createBatchEditor({
  api, runJob, setBusy, getTemplates, audioPath, currentFootage, choosePath, parseFootage, message,
  songSource = () => null, pausePlayback = () => {},
}) {
  let section = null;
  let busy = false;
  let nextVariant = 1;
  let position = 0;
  let animation = 0;
  let board = null;
  let audition = null;
  let audioClockReady = false;
  let closing = false;
  const panel = $("batch-panel");
  const openBatch = $("batch-open");
  const variants = $("batch-variants");
  const notice = $("batch-notice");
  let rows = new Map();
  let pools = new Map();
  const boards = new Map();
  const saveNotice = document.createElement("p");
  saveNotice.className = "help batch-save-status";
  saveNotice.setAttribute("role", "status");
  saveNotice.hidden = true;
  const retry = document.createElement("button");
  retry.type = "button";
  retry.textContent = "Retry batch save";
  retry.className = "small";
  retry.hidden = true;
  notice.after(saveNotice, retry);

  const controls = document.createElement("div");
  controls.className = "batch-transport";
  controls.innerHTML = `
    <button type="button" id="batch-draft" class="primary">Prepare previews</button>
    <div class="batch-playback">
      <button type="button" id="batch-play" aria-pressed="false">Play previews</button>
      <input type="range" id="batch-scrub" min="0" value="0" step="0.01" aria-label="Scrub all draft previews">
      <output id="batch-time" for="batch-scrub">0:00.00</output>
    </div>`;
  variants.before(controls);
  const draftButton = $("batch-draft");
  const play = $("batch-play");
  const scrub = $("batch-scrub");
  const timeLabel = $("batch-time");
  const audio = document.createElement("audio");
  audio.hidden = true;
  audio.preload = "metadata";
  panel.append(audio);
  const observer = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      const row = rows.get(entry.target.dataset.variant);
      if (!row) continue;
      row.visible = entry.isIntersecting;
      if (!row.visible) {
        row.clips.clear();
        row.previewDraft = null;
      }
    }
    paintPlayers();
  }, { root: panel, rootMargin: "64px" });

  function templateOptions(row) {
    row.select.replaceChildren(new Option("Saved section look", ""), ...getTemplates().map(
      ({ id, name }) => new Option(name, id),
    ));
    if (row.lookId && !Array.from(row.select.options).some(({ value }) => value === row.lookId)) {
      row.select.add(new Option("Saved draft look", row.lookId));
    }
    row.select.value = row.lookId;
  }

  const boardKey = ({ id, revision }) => id + ":" + revision;

  function batchSnapshot(saved) {
    return { position: saved.position, rows: [...saved.rows.values()].map((row) => {
      const hasPlan = row.recovery || row.draft;
      return {
        id: row.id, footage: row.footage, lookId: row.lookId,
        settings: row.settings, include: row.include.checked, selected: hasPlan ? row.selected : 0,
        locked: hasPlan ? [...(row.draft?.locked ?? row.savedLocks)].sort((a, b) => a - b) : [],
        ...(row.planWrite !== undefined ? { plan: row.planWrite } : {}),
      };
    }) };
  }

  function projectFingerprint(saved) {
    const snapshot = batchSnapshot(saved);
    for (const entry of snapshot.rows) {
      const row = saved.rows.get(entry.id);
      const draft = row.draft;
      entry.plan = draft ? { cuts: draft.cuts, footage: draft.paths } : row.recovery;
    }
    return batchProjectFingerprint(snapshot);
  }

  function saveStatus(saved, text, error = false) {
    saved.saveStatus = { text, error };
    if (saved !== board) return;
    message(saveNotice, text, error);
    retry.hidden = !error;
    retry.textContent = saved.loaded ? "Retry batch save" : "Retry opening drafts";
  }

  function newBoard(source) {
    const scope = { sectionId: source.id, sectionRevision: source.revision };
    const saved = {
      scope, rows: new Map(), pools: new Map(), nextVariant: 1, position: 0,
      loaded: false, opening: null, saveStatus: { text: "", error: false },
    };
    saved.client = createDraftClient({
      api: (_, request) => api("/api/batch-draft", { ...scope, ...request }),
      snapshot: () => batchSnapshot(saved),
      onStatus: (text, error) => saveStatus(saved, text ? text.replace("Draft saved", "Batch drafts saved") : "", error),
      acknowledge(snapshot) {
        // An analysis ID binds a plan for this write only. Once acknowledged, omit it on later edits.
        return { ...snapshot, rows: snapshot.rows.map(({ plan, ...value }) => {
          const row = saved.rows.get(value.id);
          if (row && plan !== undefined && JSON.stringify(row.planWrite) === JSON.stringify(plan)) {
            row.planWrite = undefined;
          }
          return value;
        }) };
      },
    });
    return saved;
  }

  function rememberFootage(row) {
    const previous = row.key;
    row.footage = parseFootage(row.path.value);
    row.key = JSON.stringify(row.footage);
    return previous !== row.key;
  }

  function writePlan(row) {
    const { id, cuts, paths } = row.draft;
    row.planWrite = { id, cuts, footage: paths };
    board.client.queue();
  }

  function reviewed(row) {
    return Boolean(row.draft && row.draft.key === row.key);
  }

  function pendingFootage(row) {
    return row.key !== JSON.stringify(row.recovery.footage);
  }

  function resolveSettings(lookId) {
    const template = getTemplates().find(({ id }) => id === lookId);
    return {
      ...(template?.settings ?? section.settings),
      every: section.settings.every, cutRhythm: section.settings.cutRhythm ?? "fixed", position: section.settings.position,
      lyricBox: section.settings.lyricBox ?? null,
    };
  }

  function currentExportKey(row) {
    return JSON.stringify([row.draft.id, row.draft.cuts, row.settings]);
  }

  function canPrepare(row) {
    return !reviewed(row) && (row.recovery && !row.replaceRecovery || row.footage.length > 0);
  }

  function renderState() {
    const editingBlocked = busy || !board?.loaded || Boolean(board?.opening);
    const current = [...rows.values()].filter(reviewed);
    const ready = current.length > 0;
    for (const field of panel.querySelectorAll("input, select, button")) field.disabled = editingBlocked;
    for (const row of current) {
      const locked = row.draft.locked.has(row.selected);
      row.replace.disabled = editingBlocked || locked || row.draft.footage.length < 2;
      row.shuffle.disabled = row.order.disabled = editingBlocked || row.draft.locked.size === row.draft.cuts.length;
    }
    draftButton.disabled = editingBlocked || !section || ![...rows.values()].some(canPrepare);
    play.disabled = !ready || !panel.open || (audio.readyState === 0 && !audio.error);
    scrub.disabled = !ready;
    $("render-batch").disabled = editingBlocked || !current.some((row) => row.include.checked);
    $("batch-close").disabled = closing;
    retry.disabled = Boolean(board?.opening);
    openBatch.hidden = !section;
    openBatch.disabled = busy;
  }

  function stopComparison() {
    audio.pause();
    cancelAnimationFrame(animation);
    animation = 0;
    for (const row of rows.values()) {
      row.clips.clear();
      row.previewDraft = null;
    }
  }

  function paintPlayers() {
    if (!panel.open || !section) return;
    const actualPosition = !audioClockReady || audio.seeking ? position : audio.currentTime - section.start;
    if (!audio.paused && (actualPosition < -.05 || actualPosition >= section.duration)) {
      seek(0);
      return;
    }
    position = Math.max(0, Math.min(section.duration, actualPosition));
    board.position = position;
    scrub.value = position;
    timeLabel.value = formatTime(position);
    const playing = !audio.paused;
    play.textContent = playing ? "Pause previews" : "Play previews";
    play.setAttribute("aria-pressed", String(playing));
    for (const row of rows.values()) {
      if (!row.visible || !reviewed(row)) continue;
      if (row.previewDraft !== row.draft.cuts) {
        row.clips.set({ analysisId: row.draft.id, cuts: row.draft.cuts, framing: row.settings.framing });
        row.previewDraft = row.draft.cuts;
      }
      const presented = Math.min(position, Math.max(0, section.duration - .001));
      row.clips.render(presented, playing);
      row.lyrics.render(presented);
      const active = row.draft.cuts.findIndex((shot) => shot.start <= presented && presented < shot.end);
      if (row.active !== active) {
        row.slots.children[row.active]?.classList.remove("at-playhead");
        row.slots.children[active]?.classList.add("at-playhead");
        row.active = active;
      }
    }
    if (playing && !animation) animation = requestAnimationFrame(() => {
      animation = 0;
      paintPlayers();
    });
  }

  function seek(seconds) {
    if (!section || !Number.isFinite(seconds)) return;
    position = Math.max(0, Math.min(section.duration, seconds));
    board.position = position;
    if (audio.readyState >= 1) {
      audio.currentTime = section.start + position;
      audioClockReady = true;
    }
    paintPlayers();
  }

  async function ensureAudio(source) {
    const path = audioPath();
    const sourceKey = JSON.stringify([source.id, source.revision, path]);
    const currentSong = songSource();
    const existing = currentSong?.path === path ? currentSong : audition?.key === sourceKey ? audition : null;
    if (existing && audio.src && !audio.error && audio.dataset.sourceKey === sourceKey &&
        audio.getAttribute("src") === existing.audioUrl) {
      if (audio.readyState >= 1) seek(position);
      return existing;
    }
    let song = existing;
    audioClockReady = false;
    if (!song) {
      audio.removeAttribute("src");
      audio.load();
      const completed = await runJob("/api/song", {
        audio: path, sectionId: source.id, sectionRevision: source.revision,
      }, () => {}, () => panel.open && section === source && audioPath() === path);
      if (!completed || !panel.open || section !== source || audioPath() !== path) return null;
      song = { ...completed.result, id: completed.id, path };
    }
    audition = { ...song, key: sourceKey };
    audio.dataset.sourceKey = sourceKey;
    audio.src = song.audioUrl;
    audio.load();
    return song;
  }

  function showSettings(row) {
    row.stage.dataset.aspect = row.settings.aspect;
    row.lyrics.set({ words: row.draft.words, settings: row.settings, duration: section.duration });
    row.clips.setLook(row.settings.footageLook);
    row.previewDraft = null;
    paintPlayers();
  }

  function showSlot(row) {
    const selected = row.draft.cuts[row.selected];
    const locked = row.draft.locked.has(row.selected);
    for (const [index, button] of Array.from(row.slots.children).entries()) {
      button.setAttribute("aria-pressed", String(index === row.selected));
      button.dataset.locked = String(row.draft.locked.has(index));
      const clip = row.draft.footage.find(({ id }) => id === row.draft.cuts[index].file);
      button.title = clip.name;
    }
    row.replace.value = selected.file;
    row.replace.setAttribute("aria-label", "Footage for shot " + (row.selected + 1) + " in draft " + row.number);
    row.lock.setAttribute("aria-pressed", String(locked));
    row.lock.textContent = locked ? "Unlock shot" : "Lock shot";
    renderState();
  }

  function coverage(row) {
    const { cuts, footage } = row.draft;
    const sourceDurations = new Map(footage.map(({ id, duration }) => [id, duration]));
    const recycled = cuts.length - new Set(cuts.map(({ file }) => file)).size;
    const held = cuts.filter(({ file, start, end, source_start }) =>
      source_start + end - start > sourceDurations.get(file) + .02,
    ).length;
    row.coverage.textContent = [
      cuts.length + (cuts.length === 1 ? " shot" : " shots"),
      recycled && recycled + (recycled === 1 ? " reuse" : " reuses"),
      held && held + (held === 1 ? " frame hold" : " frame holds"),
    ].filter(Boolean).join(" · ");
    row.coverage.title = [recycled && "Some footage appears more than once.",
      held && "Short footage holds its last frame until the next cut."].filter(Boolean).join(" ");
  }

  function clearExport(row) {
    row.rendered = null;
    row.download.hidden = true;
    row.download.removeAttribute("href");
  }

  function showDraft(row) {
    const current = reviewed(row);
    row.workspace.hidden = !current;
    row.useNew.hidden = !row.recovery;
    row.useNew.textContent = row.replaceRecovery ? "Keep saved cuts" : "Use new footage";
    row.empty.hidden = current;
    row.item.dataset.ready = String(current);
    if (!current) {
      row.clips.clear();
      row.lyrics.clear();
      row.previewDraft = null;
      row.empty.textContent = row.recovery && !row.replaceRecovery
        ? pendingFootage(row)
          ? "The current paths differ from the saved cuts. Prepare to relink the originals, or choose Use new footage."
          : "Reopen the saved cuts with the original clips. If they moved, choose their new paths and prepare again."
        : row.draft || row.replaceRecovery ? "Prepare a new preview for this footage." : "Add footage and prepare a preview.";
      row.download.hidden = true;
      return;
    }
    if (row.rendered?.key === currentExportKey(row)) {
      row.download.href = row.rendered.url;
      row.download.hidden = false;
    }
    showSettings(row);
    coverage(row);
    showSlot(row);
  }

  function refreshDraft(row, cuts) {
    const changed = cuts.some((cut, index) => {
      const previous = row.draft.cuts[index];
      return cut.file !== previous.file || cut.source_start !== previous.source_start;
    });
    if (!changed) return;
    row.draft.cuts = cuts;
    writePlan(row);
    clearExport(row);
    coverage(row);
    showSlot(row);
    seek(cuts[row.selected].start);
  }

  function appendVariant(initial = {}) {
    const number = nextVariant++;
    board.nextVariant = nextVariant;
    const item = document.createElement("li");
    item.className = "batch-card";
    item.innerHTML = `
      <div class="batch-card-head">
        <h3 class="batch-card-title"></h3>
        <button type="button" class="batch-remove">Remove</button>
      </div>
      <div class="batch-card-fields">
        <div class="batch-card-media">
          <label>Footage<input type="text" class="batch-path" placeholder="Clip or folder paths" autocomplete="off" spellcheck="false"></label>
          <button type="button" data-batch-pick="footage">Clips</button>
          <button type="button" data-batch-pick="folder">Folder</button>
        </div>
        <label>Look<select class="batch-look"></select></label>
      </div>
      <p class="batch-card-empty"></p>
      <button type="button" class="small batch-use-new" hidden>Use new footage</button>
      <div class="batch-card-workspace" hidden>
        <div class="batch-stage">
          <div class="batch-picture"></div>
          <canvas aria-hidden="true" hidden></canvas>
          <p class="batch-player-status" role="status" hidden></p>
        </div>
        <div class="batch-shot-editor">
          <h4>Shots</h4>
          <p class="batch-coverage"></p>
          <div class="batch-slots" role="group"></div>
          <div class="batch-shot-selection">
            <label>Swap footage<select class="batch-shot-file"></select></label>
            <button type="button" class="batch-lock" aria-pressed="false">Lock shot</button>
          </div>
          <div class="batch-shot-actions">
            <button type="button" class="batch-shuffle">Shuffle unlocked</button>
            <button type="button" class="batch-order">Use input order</button>
          </div>
        </div>
      </div>
      <p class="batch-card-status status" role="status" hidden></p>
      <div class="batch-card-footer">
        <label><input type="checkbox" class="batch-include" checked>Include in export</label>
        <a class="button batch-download" download hidden>Save MP4</a>
      </div>`;
    const field = (name) => item.querySelector(name);
    const row = {
      id: initial.id ?? crypto.randomUUID(), number, item, path: field(".batch-path"), select: field(".batch-look"),
      status: field(".batch-card-status"), playerStatus: field(".batch-player-status"),
      download: field(".batch-download"), empty: field(".batch-card-empty"),
      include: field(".batch-include"),
      workspace: field(".batch-card-workspace"), stage: field(".batch-stage"),
      slots: field(".batch-slots"), replace: field(".batch-shot-file"), lock: field(".batch-lock"),
      coverage: field(".batch-coverage"), shuffle: field(".batch-shuffle"), order: field(".batch-order"),
      useNew: field(".batch-use-new"), lookId: initial.lookId ?? "", savedLocks: new Set(initial.locked ?? []),
      selected: initial.selected ?? 0, active: -1, visible: false, draft: null, previewDraft: null, rendered: null,
      settings: initial.settings ?? resolveSettings(initial.lookId ?? ""),
      recovery: initial.plan, replaceRecovery: false,
    };
    row.clips = createClipPreview({
      mount: field(".batch-picture"), runJob, onStatus: (text, error) => message(row.playerStatus, text, error),
    });
    row.lyrics = createLiveLyrics(field("canvas"));
    row.stage.dataset.variant = row.id;
    field(".batch-card-title").textContent = "Draft " + number;
    row.slots.setAttribute("aria-label", "Shots in draft " + number);
    row.slots.addEventListener("wheel", (event) => {
      if (event.shiftKey || Math.abs(event.deltaX) >= Math.abs(event.deltaY)) return;
      const { clientWidth, scrollWidth, scrollLeft } = row.slots;
      const units = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? clientWidth : 1;
      const next = Math.max(0, Math.min(scrollWidth - clientWidth, scrollLeft + event.deltaY * units));
      if (next === scrollLeft) return;
      event.preventDefault();
      row.slots.scrollLeft = next;
    }, { passive: false });
    row.path.setAttribute("aria-label", "Footage for draft " + number);
    row.select.setAttribute("aria-label", "Look for draft " + number);
    field(".batch-remove").setAttribute("aria-label", "Remove draft " + number);
    row.path.value = (initial.footage ?? []).join(" | ");
    row.include.checked = initial.include !== false;
    rememberFootage(row);
    templateOptions(row);

    function footageChanged() {
      if (!rememberFootage(row)) return;
      message(row.status, "");
      board.client.queue();
      showDraft(row);
      renderState();
    }
    row.path.addEventListener("input", footageChanged);
    row.path.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.isComposing) return;
      event.preventDefault();
      void prepareDrafts();
    });
    for (const button of item.querySelectorAll("[data-batch-pick]")) {
      button.addEventListener("click", async () => {
        if (await choosePath(row.path, button.dataset.batchPick)) footageChanged();
      });
    }
    row.select.addEventListener("change", () => {
      row.lookId = row.select.value;
      row.settings = resolveSettings(row.lookId);
      clearExport(row);
      message(row.status, "");
      if (reviewed(row)) showSettings(row);
      board.client.queue();
    });
    field(".batch-remove").addEventListener("click", () => {
      disposeRow(row);
      rows.delete(row.id);
      row.item.remove();
      $("add-variant").focus();
      renderState();
      board.client.queue();
    });
    row.include.addEventListener("change", () => {
      renderState();
      board.client.queue();
    });
    row.lock.addEventListener("click", () => {
      const { locked } = row.draft;
      if (!locked.delete(row.selected)) locked.add(row.selected);
      showSlot(row);
      board.client.queue();
    });
    row.useNew.addEventListener("click", () => {
      row.replaceRecovery = !row.replaceRecovery;
      message(row.status, "");
      showDraft(row);
      renderState();
      row.path.focus();
    });
    row.replace.addEventListener("change", () => {
      const { cuts, footage, locked } = row.draft;
      if (locked.has(row.selected)) return;
      const clip = footage.find(({ id }) => id === row.replace.value);
      if (!clip) return;
      const updated = cuts.map((cut, index) => index === row.selected
        ? clipWithSource(cut, clip) : cut);
      refreshDraft(row, updated);
    });
    row.shuffle.addEventListener("click", () => {
      const { cuts, footage, locked } = row.draft;
      refreshDraft(row, reassignBatchShots(cuts, footage, locked));
    });
    row.order.addEventListener("click", () => {
      const { cuts, footage, locked } = row.draft;
      refreshDraft(row, reassignBatchShots(cuts, footage, locked, true));
    });
    rows.set(row.id, row);
    variants.append(item);
    observer.observe(row.stage);
    showDraft(row);
    renderState();
  }

  function disposeRow(row) {
    observer.unobserve(row.stage);
    row.clips.clear();
    row.lyrics.clear();
  }

  function installDraft(row, analysis, { shared = false, resumed = false } = {}) {
    const { cuts, footage, words, restoredFootage } = analysis.result;
    const locked = resumed ? row.savedLocks : new Set();
    if (restoredFootage) row.path.value = restoredFootage.join(" | ");
    else if (resumed && row.recovery) row.path.value = row.recovery.footage.join(" | ");
    if (!resumed) row.selected = 0;
    row.recovery = null;
    row.replaceRecovery = false;
    rememberFootage(row);
    row.active = -1;
    const randomized = shared ? reassignBatchShots(cuts, footage, new Set()) : cuts;
    row.draft = { id: analysis.id, cuts: randomized, footage, words, key: row.key,
      paths: row.footage, locked, audio: audioPath() };
    row.slots.replaceChildren(...cuts.map((cut, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = index + 1;
      button.setAttribute("aria-label", "Shot " + (index + 1) + " at " + formatTime(cut.start));
      button.addEventListener("click", () => {
        row.selected = index;
        showSlot(row);
        seek(cut.start);
        board.client.queue();
      });
      return button;
    }));
    row.replace.replaceChildren(...footage.map(({ name, id }) => new Option(name, id)));
    clearExport(row);
    showDraft(row);
    if (!resumed || restoredFootage) writePlan(row);
  }

  async function resumeRow(row, saved, song, { relink = false, requireOpen = false } = {}) {
    const progress = (stage) => message(row.status, stage);
    const isCurrent = () => board === saved && (!requireOpen || panel.open);
    if (relink && !await saved.client.flush()) throw new Error("Save this batch before reopening its saved cuts.");
    if (!isCurrent()) return false;
    const replacement = relink && row.footage.length && pendingFootage(row);
    progress("Reopening saved cuts…");
    const analysis = await runJob("/api/batch-draft/resume", {
      ...saved.scope, revision: saved.client.revision(), rowId: row.id, songId: song.id,
      ...(replacement ? { footage: row.footage } : {}),
    }, progress, isCurrent);
    if (!analysis || !isCurrent()) return false;
    installDraft(row, analysis, { resumed: true });
    message(row.status, analysis.result.warnings?.join(" ") || "");
    return true;
  }

  function openBoard() {
    const saved = board;
    if (saved.opening) return saved.opening;
    const source = section;
    const isCurrent = () => board === saved && panel.open;
    saved.opening = Promise.resolve().then(async () => {
      if (!saved.loaded) {
        saveStatus(saved, "Opening batch drafts…");
        const query = new URLSearchParams(saved.scope);
        const { revision, draft } = await api("/api/batch-draft?" + query);
        if (!isCurrent()) return;
        if (draft) {
          position = saved.position = draft.position;
          for (const row of draft.rows) appendVariant(row);
        } else {
          appendVariant({ footage: parseFootage(currentFootage()) });
        }
        saved.initialProjectFingerprint = projectFingerprint(saved);
        saved.loaded = true;
        saveStatus(saved, "");
        saved.client.start(revision);
      }
      if (!isCurrent()) return;
      const song = await ensureAudio(source);
      if (!song || !isCurrent()) return;
      const rebound = [...rows.values()].filter((row) => reviewed(row) && row.draft.audio !== song.path);
      if (rebound.length) {
        if (!await saved.client.flush() || !isCurrent()) return;
        for (const row of rebound) {
          row.savedLocks = row.draft.locked;
          row.recovery = { footage: row.draft.paths, cuts: row.draft.cuts };
          row.draft = null;
          showDraft(row);
        }
      }
      let failed = 0;
      for (const row of rows.values()) {
        if (!isCurrent()) return;
        if (!row.recovery || row.replaceRecovery || pendingFootage(row)) continue;
        try {
          await resumeRow(row, saved, song, { requireOpen: true });
        } catch (error) {
          if (!isCurrent()) return;
          failed += 1;
          message(row.status, error.message, true);
        }
      }
      if (isCurrent() && failed) message(notice, failed + (failed === 1 ? " saved draft needs footage." : " saved drafts need footage."), true);
    }).catch((error) => {
      if (!isCurrent()) return;
      if (!saved.loaded) saveStatus(saved, error.message, true);
      else message(notice, error.message, true);
    }).finally(() => {
      saved.opening = null;
      if (board === saved) {
        renderState();
        paintPlayers();
      }
    });
    renderState();
    return saved.opening;
  }

  async function prepareDrafts() {
    if (!section || busy || board.opening) return;
    const unprepared = [...rows.values()].filter((row) => !reviewed(row));
    const pending = unprepared.filter(canPrepare);
    if (!pending.length) return;
    const missingFootage = unprepared.length - pending.length;
    const source = section;
    const saved = board;
    const path = audioPath();
    let failed = 0;
    setBusy(true);
    message(notice, "");
    try {
      let song;
      let resumeError;
      if (pending.some((row) => row.recovery && !row.replaceRecovery)) {
        try {
          song = await ensureAudio(source);
        } catch (error) {
          resumeError = error;
        }
      }
      for (const row of pending) {
        if (board !== saved) return;
        const key = JSON.stringify([path, row.footage]);
        const progress = (stage) => message(row.status, stage);
        try {
          if (row.recovery && !row.replaceRecovery) {
            if (!song) throw resumeError ?? new Error("Open the original recording before reopening these cuts.");
            if (!await resumeRow(row, saved, song, { relink: true })) return;
            continue;
          }
          const shared = pools.has(key);
          let analysis = pools.get(key);
          if (!analysis) {
            progress("Reading footage for the saved cut points…");
            analysis = await runJob("/api/analyze", {
              sectionId: source.id, sectionRevision: source.revision, audio: path,
              footage: row.footage, settings: row.settings,
            }, progress);
            pools.set(key, analysis);
          }
          if (board !== saved) return;
          installDraft(row, analysis, { shared });
          message(row.status, analysis.result.warnings?.join(" ") || "");
        } catch (error) {
          failed += 1;
          message(row.status, error.message, true);
        }
      }
      if (board !== saved) return;
      const prepared = pending.length - failed;
      const summary = [
        prepared + (prepared === 1 ? " draft ready" : " drafts ready"),
        failed && failed + (failed === 1 ? " needs attention" : " need attention"),
        missingFootage && missingFootage + (missingFootage === 1 ? " needs footage" : " need footage"),
      ];
      message(notice, summary.filter(Boolean).join(" · "), failed > 0 || missingFootage > 0);
      paintPlayers();
    } finally {
      setBusy(false);
    }
  }

  async function exportDrafts(event) {
    event.preventDefault();
    if (!section || busy) return;
    const selected = [...rows.values()].filter((row) => row.include.checked);
    const pending = selected.filter(reviewed);
    if (!pending.length) return;
    const waiting = selected.length - pending.length;
    audio.pause();
    let rendered = 0;
    let skipped = 0;
    let failed = 0;
    setBusy(true);
    try {
      for (const row of pending) {
        const key = currentExportKey(row);
        const progress = (stage) => message(row.status, stage);
        try {
          if (row.rendered?.key === key) {
            const previous = await fetch(row.rendered.url, { method: "HEAD" });
            if (previous.ok) {
              skipped += 1;
              continue;
            }
            if (previous.status !== 404) throw new Error("Could not check the earlier MP4. Try exporting again.");
            clearExport(row);
          }
          progress("Exporting this draft…");
          const { id, cuts, words } = row.draft;
          const { result } = await runJob("/api/render", {
            id, cuts, words, settings: row.settings, settingsSnapshot: true,
          }, progress);
          const url = result.downloadUrl || result.previewUrl;
          row.rendered = { key, url };
          row.download.href = url;
          row.download.hidden = false;
          message(row.status, "MP4 ready.");
          rendered += 1;
        } catch (error) {
          message(row.status, error.message, true);
          failed += 1;
        }
      }
      const summary = [
        rendered && rendered + " exported", skipped && skipped + " already ready",
        failed && failed + (failed === 1 ? " needs attention" : " need attention"),
        waiting && waiting + (waiting === 1 ? " draft waiting for preview" : " drafts waiting for preview"),
      ];
      message(notice, summary.filter(Boolean).join(" · "), failed > 0 || waiting > 0);
    } finally {
      setBusy(false);
    }
  }

  $("add-variant").addEventListener("click", () => {
    if (!section || busy || board.opening || !board.loaded) return;
    const previous = [...rows.values()].at(-1);
    appendVariant({ footage: previous?.footage ?? parseFootage(currentFootage()),
      lookId: previous?.lookId ?? "", settings: previous?.settings });
    [...rows.values()].at(-1).path.focus();
    board.client.queue();
  });

  async function closeBatch() {
    if (closing) return;
    closing = true;
    const active = board;
    stopComparison();
    renderState();
    try {
      if (await active.client.flush() && panel.open && board === active) panel.close();
    } finally {
      closing = false;
      renderState();
    }
  }

  openBatch.addEventListener("click", () => {
    if (!section || busy) return;
    pausePlayback();
    panel.hidden = false;
    panel.showModal();
    void openBoard();
  });
  $("batch-close").addEventListener("click", () => void closeBatch());
  panel.addEventListener("cancel", (event) => {
    event.preventDefault();
    void closeBatch();
  });
  panel.addEventListener("close", stopComparison);
  retry.addEventListener("click", () => {
    if (board.loaded) void board.client.flush();
    else void openBoard();
  });
  $("batch-form").addEventListener("submit", exportDrafts);
  draftButton.addEventListener("click", prepareDrafts);
  play.addEventListener("click", () => {
    if (!audio.paused) {
      audio.pause();
      return;
    }
    if (position >= section.duration - .02) seek(0);
    if (audio.error) {
      message(notice, "The song preview could not load. Reopen batch review to try again.", true);
      return;
    }
    void audio.play().catch((error) => message(notice, error.message, true));
  });
  scrub.addEventListener("input", () => {
    seek(scrub.valueAsNumber);
    board.client.queue();
  });
  audio.addEventListener("loadedmetadata", () => {
    seek(position);
    renderState();
  });
  audio.addEventListener("error", renderState);
  for (const event of ["play", "pause", "seeked", "ended"]) audio.addEventListener(event, paintPlayers);
  for (const event of ["pause", "ended"]) audio.addEventListener(event, () => board?.client.queue());

  return {
    setSection(next) {
      const changed = section?.id !== next?.id || section?.revision !== next?.revision;
      if (changed) {
        if (panel.open) panel.close();
        stopComparison();
        for (const row of rows.values()) {
          row.visible = false;
          observer.unobserve(row.stage);
        }
        if (board) void board.client.flush();
        board = next ? boards.get(boardKey(next)) ?? newBoard(next) : null;
        if (board) boards.set(boardKey(next), board);
        rows = board?.rows ?? new Map();
        pools = board?.pools ?? new Map();
        nextVariant = board?.nextVariant ?? 1;
        position = board?.position ?? 0;
        audition = null;
        audioClockReady = false;
        audio.removeAttribute("src");
        audio.load();
        scrub.max = next?.duration ?? 0;
        message(notice, "");
        variants.replaceChildren(...[...rows.values()].map((row) => row.item));
        for (const row of rows.values()) observer.observe(row.stage);
        if (board) saveStatus(board, board.saveStatus.text, board.saveStatus.error);
        else {
          message(saveNotice, "");
          retry.hidden = true;
        }
      }
      section = next;
      renderState();
    },
    setBusy(value) {
      busy = value;
      renderState();
    },
    refreshTemplates() {
      for (const saved of boards.values()) for (const row of saved.rows.values()) templateOptions(row);
    },
    projectSnapshot() {
      if (!board?.loaded) return null;
      return {
        key: boardKey(section), current: projectFingerprint(board), initial: board.initialProjectFingerprint,
      };
    },
    async flush(source = null) {
      if (source) return await boards.get(boardKey(source))?.client.flush() ?? true;
      return (await Promise.all([...boards.values()].map((saved) => saved.client.flush()))).every(Boolean);
    },
  };
}
