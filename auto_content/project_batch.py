"""Prepare a saved project timeline for the shared preview and export renderer."""

import math
import re
from pathlib import Path

from .export_destination import ExportDestination
from .render import FPS, _excerpt_frames, _frame_count


def fit_saved_cuts(plan, start, duration):
    frames = _excerpt_frames(duration)
    if plan is None:
        return [{"file": None, "start": 0, "end": frames / FPS, "source_start": 0}]

    # Use the same frame grid as padClipPlan, including a sub-frame authored origin.
    cuts = plan["cuts"]
    first_frame = math.floor(plan["cutStart"] * FPS + 1e-7)
    origin = max(0, plan["cutStart"] - first_frame / FPS)
    shift = _frame_count(start - origin) - first_frame
    if not shift and _frame_count(cuts[-1]["end"]) == frames:
        return cuts
    lengths = {item["id"]: item["duration"] for item in plan["footage"]}

    def slice_cut(cut, first, last, offset):
        source_start = 0
        if cut["file"] is not None:
            source_duration = lengths.get(cut["file"], 0)
            tail = max(0, source_duration - min(.1, source_duration / 2))
            source = cut["source_start"] + (offset - _frame_count(cut["start"])) / FPS
            source_start = max(0, min(source, max(cut["source_start"], tail)))
        return {**cut, "start": first / FPS, "end": last / FPS, "source_start": source_start}

    fitted = []

    def add_gap(first, last):
        if last > first:
            fitted.append({"file": None, "start": first / FPS, "end": last / FPS, "source_start": 0})

    add_gap(0, min(frames, -shift))
    for cut in cuts:
        first = max(0, _frame_count(cut["start"]) - shift)
        last = min(frames, _frame_count(cut["end"]) - shift)
        if first < last:
            fitted.append(slice_cut(cut, first, last, first + shift))
    add_gap(_frame_count(fitted[-1]["end"]) if fitted else 0, frames)
    return fitted


def section_words(draft, start, end, *, require_complete=True):
    words = []
    for word in draft["lyrics"]:
        first, last = word["start"], word["end"]
        if not word["text"].strip():
            continue
        if first is None or last is None or last <= first:
            if require_complete:
                raise ValueError("Set timing for the unfinished lyrics in this section before exporting.")
            continue
        if first < end and last > start:
            words.append({**word, "start": max(start, first) - start, "end": min(end, last) - start})
    return words


def capture_export_folder(path):
    if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
        raise ValueError("Choose an export folder on a local drive.")
    folder = path.resolve(strict=True)
    if not folder.is_dir() or str(folder).startswith(("\\\\", "//")):
        raise ValueError("Choose an existing export folder on a local drive.")
    details = folder.stat()
    return folder, (details.st_dev, details.st_ino)


def _export_component(name, default):
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "-", name).strip(" .")
    return safe.encode("utf-8")[:70].decode("utf-8", errors="ignore").rstrip(" .") or default


def next_section_export(folder, identity, project_name, draft_name, section_name, reserved):
    stem = "-".join((_export_component(project_name, "Untitled"), _export_component(draft_name, "Draft"),
                     _export_component(section_name, "Section")))
    sequence = 0
    while True:
        filename = f"{stem}-v{sequence}.mp4" if sequence else f"{stem}.mp4"
        if filename.casefold() not in reserved:
            destination = ExportDestination.capture(folder / filename)
            if destination.directory != identity or destination.path.parent != folder:
                raise ValueError("The batch export folder changed. Choose the destination again.")
            if destination.existing is None:
                reserved.add(filename.casefold())
                return destination
        sequence += 1
