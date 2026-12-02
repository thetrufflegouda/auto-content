"""Store reusable timed lyric groups with the working project."""

import json
import math
import re
from uuid import uuid4

from .draft_store import lyric_rows


def initialize_lyric_groups(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS editor_lyric_groups (
            id TEXT NOT NULL UNIQUE, name TEXT NOT NULL, words TEXT NOT NULL
        )
    """)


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
    return {"id": identifier, "name": name.strip(), "words": [
        {**word, "start": word["start"] - first, "end": word["end"] - first} for word in words
    ]}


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


def read_lyric_groups(conn):
    return [{"id": identifier, "name": name, "words": json.loads(words)}
            for identifier, name, words in conn.execute("SELECT id, name, words FROM editor_lyric_groups ORDER BY rowid")]


def _group_values(group):
    return group["id"], group["name"], json.dumps(group["words"], allow_nan=False)


def add_lyric_group(conn, value):
    group = _lyric_group(value, uuid4().hex)
    conn.execute("INSERT INTO editor_lyric_groups (id, name, words) VALUES (?, ?, ?)", _group_values(group))
    return group["id"]


def restore_lyric_groups(conn, groups):
    conn.execute("DELETE FROM editor_lyric_groups")
    conn.executemany("INSERT INTO editor_lyric_groups (id, name, words) VALUES (?, ?, ?)", map(_group_values, groups))
