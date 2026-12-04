"""Store reusable timed lyric groups with the working project."""

import json
import math
import re
from uuid import uuid4

from .caption_style import word_style_override
from .draft_store import lyric_rows


def initialize_lyric_groups(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS editor_lyric_groups (
            id TEXT NOT NULL UNIQUE, name TEXT NOT NULL, words TEXT NOT NULL, base_style TEXT
        )
    """)
    columns = {column[1] for column in conn.execute("PRAGMA table_info(editor_lyric_groups)")}
    if "base_style" not in columns:
        conn.execute("ALTER TABLE editor_lyric_groups ADD COLUMN base_style TEXT")


def _lyric_group(value, identifier):
    if not isinstance(value, dict) or not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier):
        raise ValueError("The project contains an invalid saved lyric group.")
    name = value.get("name")
    if not isinstance(name, str) or not name.strip() or any(ord(char) < 32 for char in name):
        raise ValueError("Enter a name for the saved lyrics.")
    words = lyric_rows(value.get("words"))
    if not words or any(not word["text"].strip() or word["start"] is None or word["end"] is None
                        or word["end"] <= word["start"] for word in words):
        raise ValueError("Select one or more lyrics with timing to save.")
    first = min(word["start"] for word in words)
    if any(not math.isfinite(word["end"] - first) for word in words):
        raise ValueError("The saved lyrics contain invalid timing.")
    group = {"id": identifier, "name": name.strip(), "words": [
        {**word, "start": word["start"] - first, "end": word["end"] - first} for word in words
    ]}
    if "baseStyle" in value:
        group["baseStyle"] = word_style_override(value["baseStyle"])
    return group


def lyric_group_fields(value):
    if not isinstance(value, list):
        raise ValueError("Saved lyric groups must be a list.")
    groups = {}
    for entry in value:
        group = _lyric_group(entry, entry.get("id") if isinstance(entry, dict) else None)
        if group["id"] in groups:
            raise ValueError("The project contains a repeated saved lyric group.")
        groups[group["id"]] = group
    return list(groups.values())


def _stored_group(row):
    identifier, name, words, base_style = row
    group = {"id": identifier, "name": name, "words": json.loads(words)}
    if base_style is not None:
        group["baseStyle"] = json.loads(base_style)
    return group


def read_lyric_groups(conn):
    return [_stored_group(row) for row in conn.execute(
        "SELECT id, name, words, base_style FROM editor_lyric_groups ORDER BY rowid",
    )]


def read_lyric_group(conn, identifier):
    if not isinstance(identifier, str) or (row := conn.execute(
        "SELECT id, name, words, base_style FROM editor_lyric_groups WHERE id = ?", (identifier,),
    ).fetchone()) is None:
        raise ValueError("This saved lyric group no longer exists.")
    return _stored_group(row)


def _group_values(group):
    base_style = json.dumps(group["baseStyle"], allow_nan=False) if "baseStyle" in group else None
    return group["id"], group["name"], json.dumps(group["words"], allow_nan=False), base_style


def add_lyric_group(conn, value):
    group = _lyric_group(value, uuid4().hex)
    conn.execute("INSERT INTO editor_lyric_groups (id, name, words, base_style) VALUES (?, ?, ?, ?)", _group_values(group))
    return group["id"]


def delete_lyric_group(conn, identifier):
    if not isinstance(identifier, str) or not conn.execute(
        "DELETE FROM editor_lyric_groups WHERE id = ?", (identifier,),
    ).rowcount:
        raise ValueError("This saved lyric group no longer exists.")


def restore_lyric_groups(conn, groups):
    conn.execute("DELETE FROM editor_lyric_groups")
    conn.executemany("INSERT INTO editor_lyric_groups (id, name, words, base_style) VALUES (?, ?, ?, ?)", map(_group_values, groups))
