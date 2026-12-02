const $ = (id) => document.getElementById(id);
const minimumWidth = .15;
const minimumHeight = .08;
const clamp = (value, minimum, maximum) => Math.min(maximum, Math.max(minimum, value));

export function constrainBox(box) {
  const width = clamp(box.width, minimumWidth, 1);
  const height = clamp(box.height, minimumHeight, 1);
  return { x: clamp(box.x, 0, 1 - width), y: clamp(box.y, 0, 1 - height), width, height };
}

export function snapBoxPosition(box, frameWidth, frameHeight, tolerance = 9) {
  const centeredX = (1 - box.width) / 2;
  const centeredY = (1 - box.height) / 2;
  const snapX = Math.abs(box.x - centeredX) * frameWidth <= tolerance;
  const snapY = Math.abs(box.y - centeredY) * frameHeight <= tolerance;
  return {
    box: constrainBox({ ...box, x: snapX ? centeredX : box.x, y: snapY ? centeredY : box.y }),
    snapX, snapY,
  };
}

export function resizeBox(box, width, height, corner = "se") {
  const west = corner.endsWith("w");
  const north = corner.startsWith("n");
  const right = box.x + box.width;
  const bottom = box.y + box.height;
  const nextWidth = clamp(width, minimumWidth, west ? right : 1 - box.x);
  const nextHeight = clamp(height, minimumHeight, north ? bottom : 1 - box.y);
  return {
    ...box,
    x: west ? right - nextWidth : box.x,
    y: north ? bottom - nextHeight : box.y,
    width: nextWidth,
    height: nextHeight,
  };
}

function moveCorner(box, corner, dx, dy) {
  const width = box.width + (corner.endsWith("w") ? -dx : dx);
  const height = box.height + (corner.startsWith("n") ? -dy : dy);
  return resizeBox(box, width, height, corner);
}

function sameBox(first, second) {
  if (!first || !second) return first === second;
  return ["x", "y", "width", "height"].every((key) => Math.abs(first[key] - second[key]) < 1e-9);
}

export function createLyricBox({ getDefaultBox, onChange, onVisibility, onEdit = () => {} }) {
  let savedBox = null;
  let open = false;
  let busy = false;
  let tracking = null;
  const frame = $("preview-frame");
  const box = $("lyric-drag-box");
  const overlay = $("lyric-box-overlay");
  const reset = $("box-reset");

  function actualBox() {
    return savedBox ?? getDefaultBox();
  }

  function setGuides(x = false, y = false) {
    $("snap-x").hidden = !x;
    $("snap-y").hidden = !y;
  }

  function paint() {
    if (!open) return;
    const shape = actualBox();
    box.style.left = shape.x * 100 + "%";
    box.style.top = shape.y * 100 + "%";
    box.style.width = shape.width * 100 + "%";
    box.style.height = shape.height * 100 + "%";
  }

  function update(next) {
    if (sameBox(savedBox, next)) return;
    savedBox = next;
    paint();
    onChange();
  }

  function recordEdit(label, before) {
    const after = savedBox;
    if (sameBox(before, after)) return;
    const restore = (value) => {
      finishGesture("discard");
      setGuides();
      update(value);
    };
    onEdit({ label, undo: () => restore(before), redo: () => restore(after) });
  }

  function finishGesture(action) {
    if (!tracking) return;
    const { id, before, corner } = tracking;
    tracking = null;
    if (box.hasPointerCapture(id)) box.releasePointerCapture(id);
    setGuides();
    box.classList.remove("dragging");
    if (action === "commit") recordEdit(corner ? "Resize lyric box" : "Move lyric box", before);
    if (action === "cancel") update(before);
  }

  function setOpen(value) {
    if (!value) finishGesture("cancel");
    open = value;
    overlay.hidden = !open;
    reset.hidden = !open;
    frame.classList.toggle("box-editing", open);
    $("edit-box").setAttribute("aria-pressed", String(open));
    $("edit-box").textContent = open ? "Done editing box" : "Edit lyric box";
    setGuides();
    onVisibility();
    paint();
  }

  $("edit-box").addEventListener("click", () => {
    if (!busy) setOpen(!open);
  });
  reset.addEventListener("click", () => {
    if (busy) return;
    finishGesture("cancel");
    const before = savedBox;
    setGuides();
    update(null);
    recordEdit("Reset lyric box", before);
  });

  box.addEventListener("pointerdown", (event) => {
    if (busy || tracking || event.button !== 0) return;
    event.preventDefault();
    const handle = event.target.closest("[data-resize-corner]");
    const corner = handle?.dataset.resizeCorner;
    (handle ?? box).focus({ preventScroll: true });
    tracking = { id: event.pointerId, x: event.clientX, y: event.clientY, base: { ...actualBox() },
      before: savedBox, corner };
    box.setPointerCapture(event.pointerId);
    box.classList.toggle("dragging", !corner);
  });
  box.addEventListener("pointermove", (event) => {
    if (busy || tracking?.id !== event.pointerId || !frame.clientWidth || !frame.clientHeight) return;
    const { x, y, base, corner, before } = tracking;
    const dx = (event.clientX - x) / frame.clientWidth;
    const dy = (event.clientY - y) / frame.clientHeight;
    if (!dx && !dy) {
      setGuides();
      update(before);
      return;
    }
    if (corner) {
      const next = moveCorner(base, corner, dx, dy);
      update(sameBox(base, next) ? before : next);
      return;
    }
    const snapped = snapBoxPosition({ ...base, x: base.x + dx, y: base.y + dy }, frame.clientWidth, frame.clientHeight);
    setGuides(snapped.snapX, snapped.snapY);
    update(sameBox(base, snapped.box) ? before : snapped.box);
  });
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
    box.addEventListener(type, (event) => {
      if (tracking?.id !== event.pointerId) return;
      finishGesture(type === "pointerup" ? "commit" : "cancel");
    });
  }

  box.addEventListener("keydown", (event) => {
    if (busy) return;
    const move = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[event.key];
    if (event.key === "Escape") {
      setOpen(false);
      $("edit-box").focus();
    }
    if (!move || tracking) return;
    event.preventDefault();
    const step = event.shiftKey ? .05 : .01;
    const [x, y] = move.map((value) => value * step);
    const base = actualBox();
    const before = savedBox;
    const corner = event.target.closest("[data-resize-corner]")?.dataset.resizeCorner;
    if (corner) {
      const next = moveCorner(base, corner, x, y);
      if (sameBox(base, next)) return;
      update(next);
      recordEdit("Resize lyric box", before);
    } else {
      const moved = constrainBox({ ...base, x: base.x + x, y: base.y + y });
      setGuides(Math.abs(moved.x + moved.width / 2 - .5) < .001, Math.abs(moved.y + moved.height / 2 - .5) < .001);
      if (sameBox(base, moved)) return;
      update(moved);
      recordEdit("Move lyric box", before);
    }
  });

  return {
    get: () => savedBox,
    visible: () => open,
    isEditing: () => tracking !== null,
    load(value) {
      finishGesture("discard");
      savedBox = value ? constrainBox(value) : null;
      setGuides();
      paint();
    },
    refresh: paint,
    setBusy(value) {
      busy = value;
      if (busy) finishGesture("cancel");
      $("edit-box").disabled = value;
      reset.disabled = value;
    },
  };
}
