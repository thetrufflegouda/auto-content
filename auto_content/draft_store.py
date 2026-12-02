"""Validate and store the active editor draft with portable media references."""

import json
import math
from pathlib import Path

from .caption_style import word_style_override


class DraftConflict(ValueError):
    pass


def _text(value, label):
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError(f"Send valid text for {label}.")
    return value


def draft_paths(value):
    if not isinstance(value, list) or any(not isinstance(path, str) or not path.strip() or "\x00" in path for path in value):
        raise ValueError("Send a list of local footage paths.")
    return value


def _number(value, label, *, optional=False, signed=False):
    if optional and value is None:
        return None
    if type(value) in (int, float):
        try:
            number = float(value)
            if math.isfinite(number) and (signed or number >= 0):
                return number
        except OverflowError:
            pass
    raise ValueError(f"Send a valid time for {label}.")


def _flag(value):
    if type(value) is not bool:
        raise ValueError("Send valid placement and review flags for the draft.")
    return value


def _span(value, label, *, placement=False):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError(f"Send valid bounds for {label}.")
    start = _number(value.get("start"), label)
    end = _number(value.get("end"), label)
    if end <= start or (placement and end - start > 120 + 1e-6):
        raise ValueError(f"Send valid bounds for {label}.")
    span = {"start": start, "end": end}
    if placement:
        span.update(inPlaced=_flag(value.get("inPlaced")), outPlaced=_flag(value.get("outPlaced")))
    return span


def lyric_rows(lyrics):
    if not isinstance(lyrics, list):
        raise ValueError("Draft lyrics must be a list of rows.")
    words = []
    for lyric in lyrics:
        if not isinstance(lyric, dict):
            raise ValueError("Send text and optional times for each draft lyric.")
        row = {
            "text": _text(lyric.get("text"), "a lyric"),
            "start": _number(lyric.get("start"), "lyric start", optional=True, signed=True),
            "end": _number(lyric.get("end"), "lyric end", optional=True, signed=True),
            "review": _flag(lyric.get("review", False)),
        }
        if "line" in lyric:
            line = lyric["line"]
            if type(line) is not int or not 0 <= line <= 2**53 - 1:
                raise ValueError("Send a nonnegative whole line number for each grouped lyric.")
            row["line"] = line
        if "breakBefore" in lyric:
            if type(lyric["breakBefore"]) is not bool:
                raise ValueError("Send a valid lyric row break.")
            if lyric["breakBefore"]:
                row["breakBefore"] = True
        if "styleOverride" in lyric and (style := word_style_override(lyric["styleOverride"])):
            row["styleOverride"] = style
        words.append(row)
    return words


def editor_fields(value):
    if not isinstance(value, dict):
        raise ValueError("Send an editor draft to save.")
    words = lyric_rows(value.get("lyrics", []))
    association = value.get("section")
    if association is not None:
        if (not isinstance(association, dict) or not isinstance(association.get("id"), str)
                or type(association.get("revision")) is not int or association["revision"] < 1):
            raise ValueError("Send the saved song section and its revision.")
        association = {"id": association["id"], "revision": association["revision"]}
    mode = value.get("lyricsMode", "auto")
    if mode not in ("auto", "paste"):
        raise ValueError("Choose Auto or Paste for the draft lyrics.")
    scope = value.get("lyricsScope", "song")
    if scope not in ("song", "excerpt"):
        raise ValueError("Choose whether the pasted lyrics cover the entire song or this excerpt.")
    return {
        "audio": _text(value.get("audio", ""), "the soundtrack"),
        "footage": draft_paths(value.get("footage", [])),
        "vocal": _text(value.get("vocal", ""), "the vocal stem"),
        "range": _span(value.get("range"), "In and Out", placement=True),
        "playhead": _number(value.get("playhead"), "the playhead", optional=True),
        "lyrics": words,
        "lyricsCoverage": _span(value.get("lyricsCoverage"), "lyric coverage"),
        "lyricsCurrent": _flag(value.get("lyricsCurrent", False)),
        "lyricsMode": mode,
        "lyricsScope": scope,
        "lyricsText": _text(value.get("lyricsText", ""), "the pasted lyrics"),
        "section": association,
    }


def expect_revision(value, current):
    if type(value) is not int or value < 0:
        raise ValueError("Send the current draft revision.")
    if value != current:
        raise DraftConflict("The draft changed in another window. This window’s edits were kept here. Reopen the app to load the saved draft.")


def repeated_write(current, saved, expected, write_id):
    return (write_id is not None and saved is not None and type(expected) is int
            and current == expected + 1 and saved.get("writeId") == write_id)


def _encode_path(value, root):
    raw = value.strip()
    if raw.startswith('"') and raw.endswith('"'):
        raw = raw[1:-1]
    if not raw or raw.startswith(("\\\\", "//")):
        return value
    path = Path(raw)
    if not path.is_absolute():
        return value
    try:
        relative = path.resolve().relative_to(root)
    except (ValueError, OSError, RuntimeError):
        return value
    return {"relative": relative.as_posix()}


def _decode_path(value, root):
    if isinstance(value, str):
        return value
    relative = Path(value["relative"])
    if relative.anchor or ".." in relative.parts:
        raise ValueError("A saved media reference is outside the portable folder.")
    return str(root / relative)


def map_plan_paths(plan, path):
    if plan is None:
        return None
    return {
        **plan, "footagePaths": [path(entry) for entry in plan["footagePaths"]],
        "assets": {key: {**asset, "path": path(asset["path"])} for key, asset in plan["assets"].items()},
    }


def _map_paths(draft, path):
    return {
        **draft, "audio": path(draft["audio"]), "vocal": path(draft["vocal"]),
        "footage": [path(entry) for entry in draft["footage"]],
        "plan": map_plan_paths(draft["plan"], path),
    }


def read_draft(conn, root):
    row = conn.execute("SELECT revision, snapshot FROM editor_draft WHERE id = 1").fetchone()
    if row is None:
        return 0, None
    revision, raw = row
    snapshot = json.loads(raw)
    if snapshot.get("emptyProject") is True:
        return revision, None
    return revision, _map_paths(snapshot, lambda value: _decode_path(value, root))


def clear_draft(conn, root, revision, settings):
    # Keep a complete blank snapshot for older builds while retaining the revision after reset.
    blank = {**editor_fields({}), "settings": settings, "audioFingerprint": None, "plan": None,
             "emptyProject": True}
    current, _ = store_draft(conn, root, revision, blank)
    return current


def write_draft(conn, root, revision, draft):
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        return store_draft(conn, root, revision, draft)


def store_draft(conn, root, revision, draft):
    """Write or retry an editor draft within the caller's write transaction."""
    current, saved = read_draft(conn, root)
    if repeated_write(current, saved, revision, draft.get("writeId")):
        return current, saved
    expect_revision(revision, current)
    snapshot = json.dumps(_map_paths(draft, lambda value: _encode_path(value, root)), allow_nan=False)
    conn.execute("""
        INSERT INTO editor_draft (id, revision, snapshot) VALUES (1, ?, ?)
        ON CONFLICT(id) DO UPDATE SET revision = excluded.revision, snapshot = excluded.snapshot
    """, (revision + 1, snapshot))
    return revision + 1, draft


def public_plan(plan):
    if plan is None:
        return None
    return {"cutStart": plan["cutStart"], "cuts": plan["cuts"], "footage": plan["footagePaths"]}


def public_draft(revision, draft):
    if draft is None:
        return {"revision": revision, "draft": None}
    public = {key: value for key, value in draft.items() if key not in ("audioFingerprint", "plan", "writeId")}
    public["audioBound"] = draft["audioFingerprint"] is not None
    public["plan"] = public_plan(draft["plan"])
    return {"revision": revision, "draft": public}
