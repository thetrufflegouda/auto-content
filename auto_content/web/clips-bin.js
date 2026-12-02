import { clipDragType, clipFPS } from "./clip-edits.js";
import { createClipPreview } from "./clip-preview.js";

function element(tag, className) {
  const node = document.createElement(tag);
  node.className = className;
  return node;
}

function durationLabel(duration) {
  if (!Number.isFinite(duration) || duration <= 0) return "";
  const tenths = Math.round(duration * 10);
  return `${Math.floor(tenths / 600)}:${((tenths % 600) / 10).toFixed(1).padStart(4, "0")}`;
}

function makeTile() {
  const tile = element("li", "clips-tile");
  const thumbnail = element("div", "clips-thumbnail");
  const fallback = element("span", "clips-thumbnail-fallback");
  const playhead = element("span", "clips-scrub-playhead");
  playhead.hidden = true;
  fallback.textContent = "No preview";
  thumbnail.append(fallback, playhead);
  thumbnail.setAttribute("aria-hidden", "true");
  const info = element("div", "clips-tile-info");
  const name = element("span", "clips-name");
  const meta = element("div", "clips-meta");
  const duration = element("span", "clips-duration");
  const usage = element("span", "clips-usage");
  const place = element("button", "clips-place");
  place.type = "button";
  place.textContent = "Add";
  meta.append(duration, usage);
  info.append(name, meta, place);
  tile.append(thumbnail, info);
  return { tile, thumbnail, fallback, name, duration, usage, place, playhead };
}

function setThumbnail(entry, url) {
  if (entry.url === url) return;
  entry.url = url;
  entry.image?.remove();
  entry.image = null;
  entry.fallback.hidden = false;
  entry.fallback.textContent = url ? "Loading preview…" : "No preview";
  if (!url) return;
  const image = document.createElement("img");
  image.alt = "";
  image.draggable = false;
  image.loading = "lazy";
  image.decoding = "async";
  image.addEventListener("load", () => {
    if (entry.image !== image) return;
    image.dataset.loaded = "true";
    entry.fallback.hidden = true;
  });
  image.addEventListener("error", () => {
    if (entry.image !== image) return;
    entry.image = null;
    image.remove();
    entry.fallback.textContent = "No preview";
    entry.fallback.hidden = false;
  });
  entry.image = image;
  entry.thumbnail.append(image);
  image.src = url;
}

export function createClipsBin({ onPick, onPlace, runJob }) {
  const panel = document.getElementById("inspector-clips");
  const drop = document.getElementById("clips-drop");
  const add = document.getElementById("clips-add");
  const status = document.getElementById("clips-status");
  const list = document.getElementById("clips-list");
  const tiles = new Map();
  let counts = new Map();
  let shownClips = null;
  let busy = false;
  let canPlace = false;
  let scrubber = null;
  let hovered = null;
  let scrubFrame = null;
  let scrubTime = 0;

  function stopScrubbing() {
    if (scrubFrame !== null) {
      cancelAnimationFrame(scrubFrame);
      scrubFrame = null;
    }
    if (!hovered) return;
    hovered.playhead.hidden = true;
    hovered = null;
    scrubber.preview.render(null, false);
  }

  function scrub(entry, event) {
    if (!runJob || busy || event.buttons || event.pointerType === "touch") return;
    const id = /^\/thumbnail\/([0-9a-f]{32})$/.exec(entry.url || "")?.[1];
    const duration = entry.sourceDuration;
    if (!id || !Number.isFinite(duration) || duration <= 0) return;
    const bounds = entry.thumbnail.getBoundingClientRect();
    if (!bounds.width) return;
    if (hovered !== entry) {
      stopScrubbing();
      if (!scrubber) {
        const mount = element("div", "clips-scrub-preview");
        const preview = createClipPreview({
          mount,
          runJob: (path, { file, windowStart, forceEncode }, onStage, isCurrent) => runJob(path, {
            thumbnailId: file, windowStart, ...(forceEncode ? { forceEncode } : {}),
          }, onStage, isCurrent),
        });
        scrubber = { mount, preview };
      }
      hovered = entry;
      entry.thumbnail.append(scrubber.mount);
      entry.playhead.hidden = false;
      scrubber.preview.set({
        analysisId: "clips-bin", framing: "fit",
        cuts: [{ file: id, start: 0, end: duration, source_start: 0 }],
      });
    }
    const fraction = Math.max(0, Math.min(1, (event.clientX - bounds.left) / bounds.width));
    entry.playhead.style.left = (fraction * 100) + "%";
    scrubTime = Math.min(fraction * duration, Math.max(0, duration - .5 / clipFPS));
    if (scrubFrame === null) {
      scrubFrame = requestAnimationFrame(() => {
        scrubFrame = null;
        scrubber.preview.render(scrubTime, false);
      });
    }
  }

  function updatePlacement(entry) {
    const ready = Boolean(onPlace && canPlace && !busy);
    entry.tile.draggable = ready;
    entry.place.disabled = !ready;
  }

  function showUse(id, entry) {
    const count = counts.get(id) ?? 0;
    const usage = count ? count + (count === 1 ? " shot" : " shots") : "Available";
    if (entry.usage.textContent === usage) return;
    entry.usage.textContent = usage;
    entry.tile.dataset.used = String(count > 0);
  }

  function setCuts(cuts = []) {
    counts = new Map();
    for (const cut of cuts) counts.set(cut.file, (counts.get(cut.file) ?? 0) + 1);
    for (const [id, entry] of tiles) showUse(id, entry);
  }

  function setClips(clips) {
    if (shownClips === clips) return;
    shownClips = clips;
    const incoming = new Map(clips?.map((clip) => [clip.id, clip]));
    for (const [id, entry] of tiles) {
      if (incoming.has(id)) continue;
      if (hovered === entry) stopScrubbing();
      entry.tile.remove();
      tiles.delete(id);
    }
    let next = list.firstElementChild;
    for (const [id, clip] of incoming) {
      let entry = tiles.get(id);
      if (!entry) {
        entry = makeTile();
        tiles.set(id, entry);
        const current = entry;
        current.place.addEventListener("click", () => {
          if (!current.place.disabled) onPlace(id);
        });
        current.tile.addEventListener("dragstart", (event) => {
          if (!current.tile.draggable || !event.dataTransfer) return;
          stopScrubbing();
          event.dataTransfer.effectAllowed = "copy";
          event.dataTransfer.setData(clipDragType, id);
        });
        for (const event of ["pointerenter", "pointermove"]) {
          current.thumbnail.addEventListener(event, (pointer) => scrub(current, pointer));
        }
        current.thumbnail.addEventListener("pointerleave", () => {
          if (hovered === current) stopScrubbing();
        });
        updatePlacement(current);
      }
      const name = clip.name || "Clip";
      if (entry.name.textContent !== name) {
        entry.name.textContent = entry.name.title = name;
        entry.place.setAttribute("aria-label", "Add " + name + " at playhead");
        entry.place.title = "Add at playhead";
      }
      const duration = durationLabel(clip.duration);
      if (entry.duration.textContent !== duration) entry.duration.textContent = duration;
      if (hovered === entry && (entry.url !== clip.thumbnailUrl || entry.sourceDuration !== clip.duration)) stopScrubbing();
      entry.sourceDuration = clip.duration;
      setThumbnail(entry, clip.thumbnailUrl);
      showUse(id, entry);
      if (entry.tile !== next) list.insertBefore(entry.tile, next);
      next = entry.tile.nextElementSibling;
    }
    list.hidden = !tiles.size;
  }

  function setStatus(text, error = false) {
    status.textContent = text || "";
    status.hidden = !text;
    status.classList.toggle("error", error);
  }

  function setBusy(value) {
    busy = Boolean(value);
    add.disabled = busy;
    for (const entry of tiles.values()) updatePlacement(entry);
    if (busy) {
      stopScrubbing();
      drop.classList.remove("dragging");
    }
  }

  function setCanPlace(value) {
    if (canPlace === Boolean(value)) return;
    canPlace = Boolean(value);
    for (const entry of tiles.values()) updatePlacement(entry);
  }

  add.addEventListener("click", () => {
    if (!busy) onPick();
  });
  for (const type of ["dragenter", "dragover"]) {
    drop.addEventListener(type, (event) => {
      if (!event.dataTransfer.types.includes("Files")) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = busy ? "none" : "copy";
      drop.classList.toggle("dragging", !busy);
    });
  }
  drop.addEventListener("dragleave", (event) => {
    if (!drop.contains(event.relatedTarget)) drop.classList.remove("dragging");
  });
  drop.addEventListener("drop", (event) => {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    drop.classList.remove("dragging");
    if (!busy && !window.pywebview?.api?.pick) setStatus("Drop clips into the desktop app.", true);
  });
  return { panel, setClips, setCuts, setStatus, setBusy, setCanPlace };
}
