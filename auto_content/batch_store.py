"""Persist batch edits against one approved song section revision."""

import json

from .draft_store import (
    DraftConflict, _decode_path, _encode_path, _number, _text, draft_paths, expect_revision,
    map_plan_paths, public_plan, repeated_write,
)


def initialize_batch_drafts(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS batch_drafts (
            section_id TEXT NOT NULL, section_revision INTEGER NOT NULL,
            revision INTEGER NOT NULL, snapshot TEXT NOT NULL,
            PRIMARY KEY (section_id, section_revision)
        )
    """)


def _shot_index(value):
    return type(value) is int and 0 <= value <= 2**53 - 1


def batch_fields(value):
    if not isinstance(value, dict) or not isinstance(value.get("rows", []), list):
        raise ValueError("Send a batch draft with a list of rows.")
    rows = []
    identifiers = set()
    for item in value.get("rows", []):
        if not isinstance(item, dict):
            raise ValueError("Send a valid batch row.")
        identifier = _text(item.get("id"), "a batch row ID")
        if not identifier.strip() or identifier in identifiers:
            raise ValueError("Each batch row needs a nonempty, unique ID.")
        identifiers.add(identifier)
        settings = item.get("settings", {})
        include = item.get("include", True)
        selected = item.get("selected", 0)
        locked = item.get("locked", [])
        if not isinstance(settings, dict) or type(include) is not bool:
            raise ValueError("Send valid look settings and an inclusion flag for each batch row.")
        if (not _shot_index(selected) or not isinstance(locked, list)
                or not all(_shot_index(index) for index in locked) or len(locked) != len(set(locked))):
            raise ValueError("Send a selected shot and unique locked shot indexes for each batch row.")
        row = {
            "id": identifier, "footage": draft_paths(item.get("footage", [])),
            "lookId": _text(item.get("lookId", ""), "a batch look ID"), "settings": settings,
            "include": include, "selected": selected, "locked": locked,
        }
        if "plan" in item:
            plan = item["plan"]
            if plan is not None and not isinstance(plan, dict):
                raise ValueError("Send a valid batch cut plan.")
            row["plan"] = plan
        rows.append(row)
    return {"position": _number(value.get("position", 0), "the batch playhead"), "rows": rows}


def _map_paths(draft, path):
    rows = []
    for row in draft["rows"]:
        mapped = {**row, "footage": [path(entry) for entry in row["footage"]]}
        if "plan" in row:
            mapped["plan"] = map_plan_paths(row["plan"], path)
        rows.append(mapped)
    return {**draft, "rows": rows}


def read_batch_draft(conn, root, section_id, section_revision):
    if type(section_revision) is not int or section_revision < 1:
        raise ValueError("Send the saved song section's revision.")
    result = conn.execute("""
        SELECT song.revision, batch.revision, batch.snapshot FROM song_sections AS song
        LEFT JOIN batch_drafts AS batch
            ON batch.section_id = song.id AND batch.section_revision = song.revision
        WHERE song.id = ?
    """, (section_id,)).fetchone()
    if result is None:
        raise ValueError("That saved song section is unavailable.")
    current_section, revision, raw = result
    if current_section != section_revision:
        raise DraftConflict("The saved song section changed. Open its current revision to continue with batch drafts.")
    return _decode_draft(root, revision, raw)


def read_batch_snapshot(conn, root, section_id, section_revision):
    """Read the stored board without requiring that its section revision is current."""
    row = conn.execute(
        "SELECT revision, snapshot FROM batch_drafts WHERE section_id = ? AND section_revision = ?",
        (section_id, section_revision),
    ).fetchone()
    return _decode_draft(root, *row) if row is not None else (0, None)


def _decode_draft(root, revision, raw):
    if raw is None:
        return 0, None
    return revision, _map_paths(json.loads(raw), lambda value: _decode_path(value, root))


def write_batch_draft(conn, root, section_id, section_revision, revision, draft):
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        return store_batch_draft(conn, root, section_id, section_revision, revision, draft)


def store_batch_draft(conn, root, section_id, section_revision, revision, draft):
    """Write or retry a batch draft within the caller's write transaction."""
    current, saved = read_batch_draft(conn, root, section_id, section_revision)
    if repeated_write(current, saved, revision, draft.get("writeId")):
        return current, saved
    expect_revision(revision, current)
    snapshot = json.dumps(_map_paths(draft, lambda value: _encode_path(value, root)), allow_nan=False)
    conn.execute("""
        INSERT INTO batch_drafts (section_id, section_revision, revision, snapshot) VALUES (?, ?, ?, ?)
        ON CONFLICT(section_id, section_revision) DO UPDATE
            SET revision = excluded.revision, snapshot = excluded.snapshot
    """, (section_id, section_revision, revision + 1, snapshot))
    return revision + 1, draft


def public_batch_draft(revision, draft):
    if draft is None:
        return {"revision": revision, "draft": None}
    public = {key: value for key, value in draft.items() if key not in ("rows", "writeId")}
    public["rows"] = [
        {**row, "plan": public_plan(row["plan"])} if "plan" in row else dict(row)
        for row in draft["rows"]
    ]
    return {"revision": revision, "draft": public}
