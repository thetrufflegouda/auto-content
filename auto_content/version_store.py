"""Keep inactive editor snapshots alongside the current working draft."""

import json

from .draft_store import _decode_path, _encode_path, _map_paths


def initialize_versions(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS editor_versions (
            id INTEGER PRIMARY KEY CHECK (id = 1), snapshot TEXT NOT NULL
        )
    """)


def _version_number(value):
    return type(value) is int and 1 <= value <= 2**53 - 1


def version_name(value):
    if not isinstance(value, str) or any(ord(char) < 32 for char in value):
        raise ValueError("Enter a draft name between 1 and 120 characters.")
    name = value.strip()
    if not 1 <= len(name) <= 120:
        raise ValueError("Enter a draft name between 1 and 120 characters.")
    return name


def version_fields(value):
    if not isinstance(value, dict) or not _version_number(value.get("active")):
        raise ValueError("Choose a valid active timeline version.")
    active, inactive = value["active"], value.get("inactive")
    if not isinstance(inactive, list):
        raise ValueError("The timeline versions must include a list of inactive versions.")
    numbers = {active}
    snapshots = []
    for entry in inactive:
        if not isinstance(entry, dict) or not _version_number(entry.get("number")):
            raise ValueError("Choose a valid number for each timeline version.")
        number, draft = entry["number"], entry.get("draft")
        if number in numbers or not isinstance(draft, dict):
            raise ValueError("Each timeline version needs its own number and editor snapshot.")
        numbers.add(number)
        snapshots.append({"number": number, "draft": draft})
    if 1 not in numbers:
        raise ValueError("The timeline versions must include Version 1.")
    names = value.get("names", {})
    if not isinstance(names, dict) or not names.keys() <= set(map(str, numbers)):
        raise ValueError("Each draft name must belong to a saved timeline version.")
    named = {number: version_name(name) for number, name in names.items()}
    return {"active": active, "inactive": sorted(snapshots, key=lambda entry: entry["number"]),
            **({"names": named} if named else {})}


def map_version_drafts(versions, transform):
    return {
        **versions,
        "inactive": [
            {"number": entry["number"], "draft": transform(entry["draft"])}
            for entry in versions["inactive"]
        ],
    }


def read_versions(conn, root):
    row = conn.execute("SELECT snapshot FROM editor_versions WHERE id = 1").fetchone()
    if row is None:
        return {"active": 1, "inactive": []}
    versions = version_fields(json.loads(row[0]))
    return map_version_drafts(versions, lambda draft: _map_paths(draft, lambda path: _decode_path(path, root)))


def store_versions(conn, root, versions):
    """Store inactive snapshots within the transaction that updates the active draft."""
    versions = map_version_drafts(
        version_fields(versions), lambda draft: _map_paths(draft, lambda path: _encode_path(path, root)),
    )
    conn.execute("""
        INSERT INTO editor_versions (id, snapshot) VALUES (1, ?)
        ON CONFLICT(id) DO UPDATE SET snapshot = excluded.snapshot
    """, (json.dumps(versions, allow_nan=False),))
