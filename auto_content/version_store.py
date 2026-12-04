"""Keep inactive version and section snapshots alongside the current editor."""

import json
from collections import defaultdict, deque

from .draft_store import _decode_path, _encode_path, _map_paths


_TIME_TOLERANCE = 1e-6


def without_word_overrides(rows):
    return [{key: value for key, value in row.items() if key != "styleOverride"} for row in rows]


def section_updates(previous, draft):
    """Only changes to the shared section's range and timed words follow other drafts."""
    if (previous is None or not previous["section"] or previous["section"] != draft["section"]
            or not previous["audioFingerprint"] or previous["audioFingerprint"] != draft["audioFingerprint"]):
        return {}
    updates = {}
    bounds = draft["range"]
    if bounds is not None and bounds != previous["range"]:
        updates["range"] = bounds
    words = without_word_overrides(draft["lyrics"])
    if words != without_word_overrides(previous["lyrics"]):
        updates["lyrics"] = words
    if updates:
        for field in ("lyricsCoverage", "lyricsCurrent"):
            updates[field] = draft[field]
    return updates


def _match_words(previous, current):
    def times(word):
        return (word["start"], word["end"]) if word["start"] is not None and word["end"] is not None else None

    found, used = {}, set()
    # Timed text identifies repeated words. Text order survives retiming, and timing survives renames.
    for identity in (lambda word: (word["text"], times(word)), lambda word: word["text"], times):
        positions = defaultdict(deque)
        for index, word in enumerate(previous):
            if index not in used and (key := identity(word)) is not None:
                positions[key].append(index)
        for index, word in enumerate(current):
            if index not in found and (matches := positions.get(identity(word))):
                found[index] = match = matches.popleft()
                used.add(match)
    return found


def _with_local_word_styles(previous, incoming, updated):
    original_by_current = _match_words(previous, updated)
    local_by_original = _match_words(incoming, previous)
    words = []
    for index, word in enumerate(updated):
        original = original_by_current.get(index)
        matching_local = local_by_original.get(original)
        style = incoming[matching_local].get("styleOverride") if matching_local is not None else None
        words.append({**word, "styleOverride": style} if style else word)
    return words


def _associated_section_rows(active, versions):
    records = ([{"number": versions["active"], "draft": active}] if active is not None else []) + [
        row for group in ("inactive", "sectionDrafts") for row in versions.get(group, [])
    ]
    associated = []
    for row in sorted(records, key=lambda item: item["number"]):
        draft = row["draft"]
        section, fingerprint = draft["section"], draft["audioFingerprint"]
        if section is not None and fingerprint:
            associated.append(((section["id"], fingerprint), row))
    return associated


def _earliest_placed_drafts(associated):
    earliest = {}
    for identity, row in associated:
        draft = row["draft"]
        bounds = draft["range"]
        if bounds and bounds["inPlaced"] and bounds["outPlaced"]:
            if earliest.get(identity) is None:
                earliest[identity] = draft
        else:
            earliest.setdefault(identity, None)
    return earliest


def project_section_drafts(active, versions, fingerprint):
    """Find the original working snapshots for every named section of this soundtrack."""
    associated = _associated_section_rows(active, versions)
    drafts = {identifier: draft for (identifier, recording), draft in _earliest_placed_drafts(associated).items()
              if recording == fingerprint}
    for identifier in versions.get("retainedSections", []):
        drafts.setdefault(identifier, None)
    return drafts


def reconcile_section_drafts(active, versions):
    """Repair older project snapshots whose copies of the same section drifted apart."""
    associated = _associated_section_rows(active, versions)
    earliest = _earliest_placed_drafts(associated)

    versions_changed = False
    for identity, row in associated:
        draft = row["draft"]
        approved = earliest.get(identity)
        if approved is None or draft is approved:
            continue
        if (draft["range"] == approved["range"] and
                without_word_overrides(draft["lyrics"]) == without_word_overrides(approved["lyrics"])):
            continue
        row["draft"] = {
            **draft, "range": approved["range"], "lyricsCoverage": approved["lyricsCoverage"],
            "lyricsCurrent": approved["lyricsCurrent"], "writeId": None,
            "lyrics": _with_local_word_styles(approved["lyrics"], draft["lyrics"], without_word_overrides(approved["lyrics"])),
        }
        if draft is active:
            active = row["draft"]
        else:
            versions_changed = True
    return active, versions_changed


def _same_span(before, after):
    return (before and after and before["inPlaced"] and before["outPlaced"]
            and after["inPlaced"] and after["outPlaced"]
            and abs((before["end"] - before["start"]) - (after["end"] - after["start"])) <= _TIME_TOLERANCE)


def _move_section_plan(plan, before, after, song_duration):
    if plan is None or not _same_span(before, after):
        return plan
    cut_start = plan["cutStart"] + (after["start"] - before["start"])
    limit = song_duration if song_duration is not None else after["end"]
    if -_TIME_TOLERANCE <= cut_start and cut_start + plan["cuts"][-1]["end"] <= limit + _TIME_TOLERANCE:
        return {**plan, "cutStart": max(0, cut_start)}
    return plan


def share_section_updates(versions, previous, updates, *, song_duration=None, revision=None):
    """Apply shared fields across sibling snapshots inside the caller's write transaction."""
    changed = False
    target = previous["section"]
    new_range = updates.get("range")
    moved = _same_span(previous["range"], new_range)
    for group in ("inactive", "sectionDrafts"):
        for row in versions.get(group, []):
            incoming = row["draft"]
            if (row["number"] == versions["active"] or incoming["section"] != target
                    or incoming["audioFingerprint"] != previous["audioFingerprint"]):
                continue
            draft = {**incoming, **updates}
            if "lyrics" in updates:
                draft["lyrics"] = _with_local_word_styles(previous["lyrics"], incoming["lyrics"], updates["lyrics"])
            if moved:
                draft["plan"] = _move_section_plan(incoming["plan"], incoming["range"], new_range, song_duration)
            if revision is not None:
                draft["section"] = {**target, "revision": revision}
                plan = draft["plan"]
                if plan is not None and (plan["sectionId"], plan["sectionRevision"]) == (target["id"], target["revision"]):
                    draft["plan"] = {**plan, "sectionRevision": revision}
            if draft != incoming:
                row["draft"] = draft
                changed = True
    return changed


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


def section_draft_key(number, draft):
    section = draft.get("section")
    return number, section["id"] if section is not None else None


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
    names = value.get("names", {})
    if not isinstance(names, dict) or not names.keys() <= set(map(str, numbers)):
        raise ValueError("Each draft name must belong to a saved timeline version.")
    named = {number: version_name(name) for number, name in names.items()}
    section_drafts = value.get("sectionDrafts", [])
    if not isinstance(section_drafts, list):
        raise ValueError("Send the working timelines for the saved sections.")
    parked = {}
    for entry in section_drafts:
        if (not isinstance(entry, dict) or not _version_number(entry.get("number"))
                or entry["number"] not in numbers or not isinstance(entry.get("draft"), dict)):
            raise ValueError("Each section timeline must belong to a saved timeline version.")
        number, draft = entry["number"], entry["draft"]
        section = draft.get("section")
        if section is not None and (not isinstance(section, dict) or not isinstance(section.get("id"), str)
                                    or not section["id"]):
            raise ValueError("A section timeline must refer to a valid song section.")
        key = section_draft_key(number, draft)
        if key in parked:
            raise ValueError("Each version must have only one working timeline per song section.")
        parked[key] = {"number": number, "draft": draft}
    retained = value.get("retainedSections", [])
    if (not isinstance(retained, list) or any(not isinstance(identifier, str) or not identifier.strip()
                                             or "\x00" in identifier for identifier in retained)
            or len(set(retained)) != len(retained)):
        raise ValueError("Send a list of distinct saved sections retained by the project.")
    return {"active": active, "inactive": sorted(snapshots, key=lambda entry: entry["number"]),
            **({"names": named} if named else {}),
            **({"sectionDrafts": list(parked.values())} if parked else {}),
            **({"retainedSections": retained} if retained else {})}


def map_version_drafts(versions, transform):
    mapped = {**versions}
    for key in ("inactive", "sectionDrafts"):
        if key not in versions:
            continue
        mapped[key] = [
            {"number": entry["number"], "draft": transform(entry["draft"])}
            for entry in versions[key]
        ]
    return mapped


def inactive_drafts(versions):
    return [entry["draft"] for group in ("inactive", "sectionDrafts") for entry in versions.get(group, [])]


def remove_section_drafts(versions, active, identifier):
    parked = {section_draft_key(row["number"], row["draft"]): row["draft"]
              for row in versions.get("sectionDrafts", [])}

    def keep_current(number, draft):
        if section_draft_key(number, draft)[1] != identifier:
            return draft
        replacements = [key for key in parked if key[0] == number and key[1] != identifier]
        # Prefer a named timeline already edited in this draft, then its unnamed timeline.
        if replacements:
            key = min(replacements, key=lambda key: (key[1] is None, (parked[key]["range"] or {}).get("start", 0)))
            return parked.pop(key)
        plan = draft["plan"]
        if plan is not None:
            plan = {**plan, "sectionId": None, "sectionRevision": None}
        return {**draft, "section": None, "plan": plan}

    active = keep_current(versions["active"], active)
    for row in versions["inactive"]:
        row["draft"] = keep_current(row["number"], row["draft"])
    versions["sectionDrafts"] = [{"number": number, "draft": draft}
                                  for (number, section), draft in parked.items() if section != identifier]
    versions["retainedSections"] = [key for key in versions.get("retainedSections", []) if key != identifier]
    return active


def swap_section_draft(versions, identifier, outgoing, *, consume_incoming=True):
    """Park the outgoing timeline and take a snapshot when explicitly switching."""
    active = versions["active"]
    parked = {section_draft_key(row["number"], row["draft"]): row["draft"]
              for row in versions.get("sectionDrafts", [])}
    incoming = parked.pop((active, identifier), None) if consume_incoming else None
    if outgoing is not None:
        parked[section_draft_key(active, outgoing)] = outgoing
    versions["sectionDrafts"] = [{"number": number, "draft": draft} for (number, _), draft in parked.items()]
    return incoming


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
