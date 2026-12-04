export function createTimelineVersions({ api, saveEdit, saveDraft, activate,
  markChanged = () => {}, confirmDelete, setBusy, readySong, pause, message }) {
  const $ = (id) => document.getElementById(id);
  const panel = $("versions-panel");
  const list = $("versions-list");
  const trigger = $("versions-open");
  const activeTitle = $("active-draft-name");
  const close = $("versions-close");
  const add = $("versions-add");
  const notice = $("versions-status");
  let catalog = null;
  let pending = null;
  let renaming = null;
  let working = false;
  let loading = 0;
  let previewScope = null;
  const thumbnailStrips = new Map();

  function cancelPreviewScope(id) {
    if (id) void api("/api/previews/cancel", { id }).catch(() => {});
  }

  function setActiveName(name) {
    const title = name || "Draft 1";
    if (activeTitle.textContent === title) return;
    activeTitle.textContent = title;
    activeTitle.title = title;
  }

  function button(label, action, className = "") {
    const control = document.createElement("button");
    control.type = "button";
    control.className = className;
    control.textContent = label;
    control.disabled = working;
    control.addEventListener("click", action);
    return control;
  }

  function releaseImages({ images }) {
    for (const image of images) image.removeAttribute("src");
  }

  function footageStrip(number, footage) {
    const cached = thumbnailStrips.get(number);
    if (cached?.footage === footage) return cached.thumbnails;
    if (cached) releaseImages(cached);
    const thumbnails = document.createElement("ul");
    const images = [];
    const request = loading;
    thumbnails.className = "version-footage";
    thumbnails.setAttribute("aria-label", "Used clips");
    for (const clip of footage) {
      const tile = document.createElement("li");
      tile.title = clip.name;
      if (clip.thumbnailUrl) {
        const image = document.createElement("img");
        image.alt = clip.name;
        image.loading = "lazy";
        image.decoding = "async";
        image.addEventListener("error", () => {
          if (panel.open && request === loading) tile.textContent = clip.name;
        }, { once: true });
        image.src = previewScope ? `${clip.thumbnailUrl}?previewScope=${encodeURIComponent(previewScope)}` : clip.thumbnailUrl;
        images.push(image);
        tile.append(image);
      } else {
        tile.textContent = clip.name;
      }
      thumbnails.append(tile);
    }
    thumbnailStrips.set(number, { footage, thumbnails, images });
    return thumbnails;
  }

  function endRename(edit, save) {
    if (renaming !== edit) return;
    renaming = null;
    const name = edit.value.trim();
    if (!save || !name || name === edit.original) {
      draw();
      return;
    }
    void saveName(edit.number, name);
  }

  async function saveName(number, name) {
    working = true;
    setBusy(true);
    draw();
    try {
      const revision = await saveDraft();
      if (revision === null) throw new Error("Save the current draft before renaming a version.");
      const result = await api("/api/versions/rename", { revision, version: number, name });
      catalog.versions.find((draft) => draft.number === result.number).name = result.name;
      if (catalog.active === number) setActiveName(result.name);
      markChanged(revision);
      message(notice, "");
    } catch (error) {
      message(notice, error.message, true);
    } finally {
      working = false;
      setBusy(false);
      draw();
      if (panel.open) list.querySelector(`[data-draft-title="${number}"]`)?.focus();
    }
  }

  async function deleteDraft(number, label) {
    const opened = catalog;
    if (working || !panel.open || !opened || number === opened.active) return;
    if (!await confirmDelete(`Delete “${label}” from this project’s drafts?`, "Delete draft")) return;
    if (!panel.open || working || catalog !== opened) return;

    working = true;
    setBusy(true);
    draw();
    message(notice, "Deleting draft…");
    try {
      const revision = await saveDraft();
      if (revision === null) throw new Error("Save the current draft before deleting a version.");
      const result = await api("/api/versions/delete", { revision, version: number });
      catalog = { active: result.active, versions: opened.versions.filter((draft) => draft.number !== number) };
      markChanged(result.revision);
      message(notice, "Deleted " + label + ".");
    } catch (error) {
      message(notice, error.message, true);
    } finally {
      working = false;
      setBusy(false);
      draw();
      if (panel.open) (list.querySelector(`[data-draft-delete="${number}"]`) ??
        list.querySelector(`[data-draft-title="${catalog.active}"]`) ?? add).focus();
    }
  }

  function draftTitle(number, name) {
    const label = name ?? "Draft " + number;
    if (renaming?.number === number) {
      const edit = renaming;
      const field = document.createElement("input");
      field.type = "text";
      field.className = "version-name-input";
      field.maxLength = 120;
      field.value = edit.value;
      field.setAttribute("aria-label", "Draft name");
      field.addEventListener("input", () => { edit.value = field.value; });
      field.addEventListener("blur", () => endRename(edit, true));
      field.addEventListener("keydown", (event) => {
        if (event.key !== "Enter" && event.key !== "Escape") return;
        if (event.isComposing) return;
        event.preventDefault();
        event.stopPropagation();
        endRename(edit, event.key === "Enter");
        if (event.key === "Escape") list.querySelector(`[data-draft-title="${number}"]`)?.focus();
      });
      return field;
    }
    const title = button(label, () => {
      renaming = { number, original: label, value: label };
      draw();
      const field = list.querySelector(".version-name-input");
      field?.focus();
      field?.select();
    }, "version-name");
    title.dataset.draftTitle = String(number);
    title.title = "Rename draft";
    title.setAttribute("aria-label", "Rename " + label);
    return title;
  }

  function card(number, name, editable = false) {
    const item = document.createElement("li");
    item.className = "version-card";
    const heading = document.createElement("div");
    heading.className = "version-heading";
    const title = editable ? draftTitle(number, name) : document.createElement("strong");
    if (!editable) title.textContent = "Draft " + number;
    heading.append(title);
    item.append(heading);
    return { item, heading };
  }

  function showPaths(summary, create) {
    const names = pending.paths.map((path) => path.split(/[\\/]/).filter(Boolean).at(-1) ?? path);
    summary.textContent = names.length > 2 ? names.slice(0, 2).join(", ") + " +" + (names.length - 2)
      : names.join(", ") || "Optional footage";
    summary.title = pending.paths.join("\n");
    summary.hidden = !names.length && !window.pywebview?.api?.pick;
    create.disabled = working || !readySong();
  }

  function addPaths(paths) {
    if (working || !pending || !Array.isArray(paths)) return;
    const valid = paths.filter((path) => typeof path === "string" && path.trim()).map((path) => path.trim());
    if (!valid.length) {
      message(notice, "Choose local clips or a footage folder.", true);
      return;
    }
    pending.paths = [...new Set([...pending.paths, ...valid])];
    message(notice, "");
    draw();
    list.querySelector(".version-drop .primary:not(:disabled)")?.focus();
  }

  async function pick(kind) {
    const target = pending;
    try {
      const paths = await window.pywebview.api.pick(kind);
      if (panel.open && target === pending && paths?.length) addPaths(paths);
    } catch (error) {
      if (panel.open && target === pending) message(notice, error.message, true);
    }
  }

  function pendingCard(number) {
    const { item, heading } = card(number);
    item.dataset.versionNumber = String(number);
    const name = document.createElement("input");
    name.type = "text";
    name.className = "version-name-input";
    name.maxLength = 120;
    name.value = pending.name;
    name.placeholder = "Draft " + number;
    name.disabled = working;
    name.setAttribute("aria-label", "New draft name");
    name.addEventListener("input", () => { pending.name = name.value; });
    name.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.isComposing) return;
      event.preventDefault();
      void createDraft();
    });
    heading.replaceChildren(name, button("Cancel", () => {
      pending = null;
      message(notice, "");
      draw();
      add.focus();
    }));
    const drop = document.createElement("div");
    drop.className = "version-drop";
    const summary = document.createElement("p");
    summary.className = "version-source-summary";
    const actions = document.createElement("div");
    actions.className = "version-source-actions";
    const create = button("Create", () => void createDraft(), "primary");
    if (window.pywebview?.api?.pick) {
      actions.append(button("Clips", () => void pick("footage")), button("Folder", () => void pick("folder")));
      drop.setAttribute("role", "group");
      drop.setAttribute("aria-label", "Drop clips for Draft " + number);
      drop.title = "Drop clips here";
    } else {
      const field = document.createElement("input");
      field.type = "text";
      field.placeholder = "Optional clip or folder paths";
      field.setAttribute("aria-label", "Local footage paths separated by |");
      field.value = pending.paths.join(" | ");
      field.disabled = working;
      field.addEventListener("input", () => {
        pending.paths = field.value.split("|").map((part) => part.trim()).filter(Boolean);
        showPaths(summary, create);
      });
      drop.append(field);
    }
    actions.append(create);
    showPaths(summary, create);
    drop.append(actions, summary);
    item.append(drop);
    if (!readySong()) {
      const unavailable = document.createElement("p");
      unavailable.className = "version-source-summary";
      unavailable.textContent = "Set In and Out on the timeline before creating a draft.";
      item.append(unavailable);
    }
    return item;
  }

  function draw() {
    if (!panel.open) return;
    add.disabled = working || !catalog || Boolean(pending);
    const cards = [];
    for (const { number, footage, name } of catalog?.versions ?? []) {
      const { item, heading } = card(number, name, true);
      const current = number === catalog.active;
      item.dataset.current = String(current);
      if (current) {
        const active = document.createElement("span");
        active.className = "version-current";
        active.textContent = "Current";
        heading.append(active);
      } else {
        const label = name ?? "Draft " + number;
        const actions = document.createElement("div");
        actions.className = "version-source-actions";
        const open = button("Open", () => void openDraft(number));
        const remove = button("Delete", () => void deleteDraft(number, label));
        open.setAttribute("aria-label", "Open " + label);
        remove.setAttribute("aria-label", "Delete " + label);
        remove.dataset.draftDelete = String(number);
        actions.append(open, remove);
        heading.append(actions);
      }
      if (footage.length) item.append(footageStrip(number, footage));
      cards.push(item);
    }
    if (pending && catalog) cards.push(pendingCard(Math.max(...catalog.versions.map(({ number }) => number)) + 1));
    list.replaceChildren(...cards);
  }

  async function openPanel() {
    if (panel.open || working) return;
    const request = ++loading;
    pause();
    panel.showModal();
    renaming = null;
    catalog = null;
    draw();
    message(notice, "Loading versions…");
    try {
      if (!await saveEdit()) throw new Error("Save the current draft before opening its versions.");
      if (!panel.open || request !== loading) return;
      const result = await api("/api/versions?previewScope=1");
      if (!panel.open || request !== loading) {
        cancelPreviewScope(result.previewScope);
        return;
      }
      previewScope = result.previewScope;
      catalog = result;
      setActiveName(catalog.versions.find(({ number }) => number === catalog.active)?.name || "Draft " + catalog.active);
      message(notice, "");
      draw();
    } catch (error) {
      if (panel.open && request === loading) message(notice, error.message, true);
    }
  }

  async function changeDraft(action, stage) {
    if (working || !catalog) return;
    working = true;
    setBusy(true);
    draw();
    message(notice, stage);
    try {
      const revision = await saveDraft();
      if (revision === null) throw new Error("Save the current draft before changing versions.");
      await action(revision);
      pending = catalog = null;
      dismissPanel();
    } catch (error) {
      message(notice, error.message, true);
    } finally {
      working = false;
      setBusy(false);
      draw();
    }
  }

  function createDraft() {
    if (!pending || !readySong()) return;
    const { paths: footage, name: value } = pending;
    const name = value.trim();
    return changeDraft((revision) => activate("/api/versions/create", { revision, footage, ...(name && { name }) }),
      "Creating draft…");
  }

  function openDraft(version) {
    return changeDraft((revision) => activate("/api/versions/open", { revision, version }), "Opening draft…");
  }

  function releasePanel() {
    loading += 1;
    cancelPreviewScope(previewScope);
    previewScope = null;
    renaming = null;
    list.replaceChildren();
    for (const cached of thumbnailStrips.values()) releaseImages(cached);
    thumbnailStrips.clear();
    if (!working) catalog = null;
  }

  function dismissPanel() {
    if (!panel.open) return;
    panel.close();
    releasePanel();
  }

  trigger.addEventListener("click", () => void openPanel());
  close.addEventListener("click", dismissPanel);
  panel.addEventListener("cancel", (event) => {
    event.preventDefault();
    dismissPanel();
  });
  add.addEventListener("click", () => {
    pending = { paths: [], name: "" };
    draw();
    list.lastElementChild.querySelector(".version-name-input")?.focus();
  });

  function dropTarget(event) {
    return event.target.closest?.(".version-card[data-version-number]");
  }

  for (const type of ["dragenter", "dragover"]) {
    list.addEventListener(type, (event) => {
      const target = dropTarget(event);
      if (!target || !event.dataTransfer.types.includes("Files")) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = working ? "none" : "copy";
      target.classList.toggle("dragging", !working);
    });
  }
  list.addEventListener("dragleave", (event) => {
    const target = dropTarget(event);
    if (target && !target.contains(event.relatedTarget)) target.classList.remove("dragging");
  });
  list.addEventListener("drop", (event) => {
    const target = dropTarget(event);
    if (!target) return;
    event.preventDefault();
    target.classList.remove("dragging");
    if (working) return;
    if (window.pywebview?.api?.pick) event.autoContentVersionNumber = Number(target.dataset.versionNumber);
    else message(notice, "Enter the local paths or drop clips in the desktop app.", true);
  }, { capture: true });
  window.addEventListener("auto-content-version-drop", ({ detail }) => {
    const number = Number(list.querySelector(".version-card[data-version-number]")?.dataset.versionNumber);
    if (panel.open && detail?.versionNumber === number) addPaths(detail.paths);
  });

  return { setActiveName, setBusy: (value) => { trigger.disabled = value; } };
}
