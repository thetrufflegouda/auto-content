"""Store a named edit as a versioned file with linked original media."""

import json
import math
import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import NamedTemporaryFile

from .batch_store import _map_paths as _map_batch_paths, batch_fields
from .draft_store import _map_paths, _number, _text, draft_paths, editor_fields, map_plan_paths
from .footage_style import cut_footage_look
from .lyric_group_store import lyric_group_fields
from .render import FPS, _frame_count
from .version_store import map_version_drafts, version_fields


_FORMAT = "auto-content-project"
_VERSION = 1
_BATCH_VERSION = 2
_TIMELINE_VERSION = 3
_SECTION_VERSION = 4
_PROJECT_EDITOR_VERSION = 5
_MAX_BYTES = 16 * 1024 * 1024


def _local_reference(value):
    if not isinstance(value, str) or any(ord(char) < 32 for char in value):
        raise ValueError("The project contains an invalid media reference.")
    reference = value.strip()
    if reference.startswith('"') and reference.endswith('"'):
        reference = reference[1:-1]
    path = Path(reference)
    windows = PureWindowsPath(reference)
    if (reference.startswith(("\\\\", "//")) or ".." in path.parts or ".." in windows.parts
            or ((windows.drive or windows.root) and not path.is_absolute())):
        raise ValueError("A project media reference must stay on a local drive or inside the project folder.")
    if any(":" in part for part in windows.parts if part != windows.anchor):
        raise ValueError("The project contains an invalid media reference.")
    return reference


def _encode_reference(reference, root):
    if not reference or not Path(reference).is_absolute():
        return reference
    try:
        relative = Path(reference).resolve().relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return reference
    return {"relative": relative.as_posix()}


def _decode_reference(value, root):
    if isinstance(value, str):
        return _local_reference(value)
    if (not isinstance(value, dict) or set(value) != {"relative"}
            or not isinstance(value["relative"], str)):
        raise ValueError("The project contains an invalid media reference.")
    relative = value["relative"]
    if (not relative or "\\" in relative or ":" in relative
            or PurePosixPath(relative).anchor or ".." in PurePosixPath(relative).parts
            or any(ord(char) < 32 for char in relative)):
        raise ValueError("A saved media reference is outside the project folder.")
    try:
        resolved = (root / relative).resolve()
        resolved.relative_to(root)
    except (OSError, RuntimeError, ValueError) as error:
        raise ValueError("A saved media reference is outside the project folder.") from error
    return str(resolved)


def _digest(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError(f"The project contains an invalid {label} fingerprint.")
    return value


def _cut_bounds(cut, previous_frame, duration=None):
    start = _number(cut.get("start"), "cut start")
    end = _number(cut.get("end"), "cut end")
    if start >= end or not math.isfinite(end * FPS) or (duration is not None and end > duration):
        raise ValueError("The project contains a cut outside the timeline.")
    first, last = _frame_count(start), _frame_count(end)
    if first != previous_frame or last <= first:
        raise ValueError("The project contains cuts that do not join on the timeline.")
    return start, end, last


def _plan(raw, section=None, *, allow_gaps=True):
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("The project contains an invalid cut plan.")
    cuts = raw.get("cuts")
    assets = raw.get("assets")
    catalog = raw.get("footage")
    paths = raw.get("footagePaths")
    if (not isinstance(cuts, list) or not cuts or not isinstance(assets, dict)
            or not isinstance(catalog, list) or not isinstance(paths, list)):
        raise ValueError("The project contains an incomplete cut plan.")

    footage = {}
    for item in catalog:
        if (not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]
                or not isinstance(item.get("name"), str) or not item["name"]
                or "\x00" in item["id"] or "\x00" in item["name"] or item["id"] in footage):
            raise ValueError("The project contains an invalid footage entry.")
        length = _number(item.get("duration"), "footage length")
        if length <= 0:
            raise ValueError("The project contains an invalid footage length.")
        footage[item["id"]] = {"id": item["id"], "name": item["name"], "duration": length}

    checked_assets = {}
    for identifier, asset in assets.items():
        if identifier not in footage or not isinstance(asset, dict) or "path" not in asset:
            raise ValueError("The project contains an invalid footage reference.")
        signature = asset.get("signature")
        if (not isinstance(signature, (list, tuple)) or len(signature) != 5
                or any(type(value) is not int for value in signature) or any(value < 0 for value in signature[:3])):
            raise ValueError("The project contains an invalid footage signature.")
        checked = {"path": asset["path"], "signature": list(signature)}
        if "fingerprint" in asset:
            checked["fingerprint"] = _digest(asset["fingerprint"], "footage")
        checked_assets[identifier] = checked

    checked_cuts = []
    # Editor cuts can use the full soundtrack. A saved batch still uses its approved excerpt grid.
    duration_limit = None if allow_gaps else 120 + 1 / FPS
    previous_frame = 0
    for cut in cuts:
        if not isinstance(cut, dict) or "file" not in cut:
            raise ValueError("A project cut refers to footage outside the saved edit.")
        file = cut["file"]
        if file is None:
            if not allow_gaps:
                raise ValueError("A saved batch cut needs footage at each approved cut.")
        elif not isinstance(file, str) or file not in checked_assets or "fingerprint" not in checked_assets[file]:
            raise ValueError("A project cut refers to footage outside the saved edit.")
        start, end, previous_frame = _cut_bounds(cut, previous_frame, duration_limit)
        source = _number(cut.get("source_start"), "cut source start")
        if file is None and source != 0:
            raise ValueError("A timeline gap must start at zero in its source.")
        clip = {"file": file, "start": start, "end": end, "source_start": source}
        look = cut_footage_look(cut)
        if look is not None:
            clip["footageLook"] = look
        checked_cuts.append(clip)

    duration = _number(raw.get("duration"), "analyzed excerpt length")
    if not 0 < duration <= 120 + 1 / FPS:
        raise ValueError("The project contains an invalid excerpt length.")
    beats, waveform = (raw.get(name) for name in ("beats", "waveform"))
    if not isinstance(beats, list) or not isinstance(waveform, list):
        raise ValueError("The project contains invalid beat or waveform data.")
    linked = section is not None and _plan_section_matches(raw, section)
    return {
        "cutStart": _number(raw.get("cutStart"), "cut plan start"),
        "cuts": checked_cuts, "assets": checked_assets, "footagePaths": paths, "footage": list(footage.values()),
        "start": _number(raw.get("start"), "analyzed excerpt start"), "duration": duration,
        "beats": [_number(value, "beat") for value in beats],
        "waveform": [_number(value, "waveform sample") for value in waveform],
        "sectionId": section["id"] if linked else None,
        "sectionRevision": section["revision"] if linked else None,
    }


def _plan_section_matches(plan, section):
    revision = plan.get("sectionRevision")
    return plan.get("sectionId") == section["id"] and type(revision) is int and revision == section["revision"]


def _scalar(value):
    return (value is None or type(value) in (bool, int, str)
            or type(value) is float and math.isfinite(value))


def _project_settings(settings):
    if not isinstance(settings, dict) or any(
        not _scalar(value) and not (isinstance(value, dict) and all(map(_scalar, value.values())))
        for value in settings.values()
    ):
        raise ValueError("The project contains invalid editor settings.")
    return settings


def _plan_paths(plan):
    if plan is None:
        return
    if any(not Path(asset["path"]).is_absolute() for asset in plan["assets"].values()):
        raise ValueError("The cut plan must link to local footage.")
    draft_paths(plan["footagePaths"])


def _snapshot(raw, decode, section=None):
    if not isinstance(raw, dict) or not {"audio", "vocal", "footage", "settings", "plan", "audioFingerprint"} <= raw.keys():
        raise ValueError("The project does not contain a complete editor snapshot.")
    if not isinstance(raw["footage"], list):
        raise ValueError("The project contains an invalid list of footage references.")
    settings = _project_settings(raw["settings"])
    fingerprint = raw["audioFingerprint"]
    if fingerprint is not None:
        fingerprint = _digest(fingerprint, "soundtrack")
    association = None
    if section is not None:
        association = {"id": section["id"], "revision": section["revision"]}
        previous = raw.get("section")
        if previous is not None and (
            not isinstance(previous, dict) or previous.get("id") != section["id"]
            or type(previous.get("revision")) is not int or previous["revision"] != section["revision"]
        ):
            raise ValueError("The embedded batch belongs to a different saved song section.")
        if fingerprint is not None and fingerprint != section["fingerprint"]:
            raise ValueError("The embedded song section belongs to a different soundtrack.")
    mapped = _map_paths({**raw, "section": association, "plan": _plan(raw["plan"], section)}, decode)
    plan = mapped["plan"]
    if fingerprint is not None and not Path(mapped["audio"]).is_absolute():
        raise ValueError("The project must link its verified soundtrack to a local file.")
    if plan is not None and fingerprint is None:
        raise ValueError("The cut plan must link to the verified soundtrack.")
    _plan_paths(plan)
    return {**editor_fields(mapped), "settings": settings, "audioFingerprint": fingerprint, "plan": plan}


def _version_snapshots(raw_draft, versions, decode, bundles, *, require_sections=False):
    sections = {}
    for bundle in bundles:
        section = bundle["section"]
        sections[(section["id"], section["revision"])] = section
    attached = set()

    def snapshot(raw):
        reference = raw.get("section") if isinstance(raw, dict) else None
        section = None
        if (isinstance(reference, dict) and isinstance(reference.get("id"), str)
                and type(reference.get("revision")) is int):
            key = (reference["id"], reference["revision"])
            section = sections.get(key)
            if section is not None:
                attached.add(key)
        if require_sections and reference is not None and section is None:
            raise ValueError("A timeline refers to a saved song section missing from this project.")
        return _snapshot(raw, decode, section)

    active = snapshot(raw_draft)
    checked_versions = map_version_drafts(versions, snapshot)
    retained_ids = set(versions.get("retainedSections", []))
    retained = {key for key in sections if key[0] in retained_ids}
    if {key[0] for key in retained} != retained_ids or len(retained) != len(retained_ids):
        raise ValueError("Every retained song section must have one saved revision in this project.")
    attached.update(retained)
    if sections.keys() != attached:
        if require_sections:
            raise ValueError("An embedded song section is not used by any timeline in this project.")
        raise ValueError("The embedded batch belongs to a different saved song section.")
    return active, checked_versions


def _song_section(raw, decode):
    if not isinstance(raw, dict):
        raise ValueError("The project contains an incomplete song section.")
    identifier = _text(raw.get("id"), "the song section ID")
    revision = raw.get("revision")
    if not identifier.strip() or type(revision) is not int or not 1 <= revision <= 2**53 - 1:
        raise ValueError("The project contains an invalid song section or revision.")
    name = _text(raw.get("name"), "the song section name").strip()
    if not 1 <= len(name) <= 120:
        raise ValueError("The project contains an invalid song section name.")
    audio_path = decode(raw.get("audioPath"))
    if not Path(audio_path).is_absolute():
        raise ValueError("The song section must link to a local soundtrack.")
    start = _number(raw.get("start"), "song section start")
    duration = _number(raw.get("duration"), "song section duration")
    if not 0 < duration <= 120 + 1e-6:
        raise ValueError("The project contains an invalid song section duration.")

    raw_beats = raw.get("beats")
    if not isinstance(raw_beats, list):
        raise ValueError("The project contains invalid song section beat data.")
    beats = [_number(beat, "song section beat") for beat in raw_beats]
    if any(beat > duration + 1e-6 for beat in beats):
        raise ValueError("Keep beats within the saved song section.")
    words = editor_fields({"lyrics": raw.get("words")})["lyrics"]
    for word in words:
        first, last = word["start"], word["end"]
        if not word["text"].strip() or first is None or last is None or not 0 <= first < last <= duration + 1e-6:
            raise ValueError("Keep lyric words within the saved song section.")
        del word["review"]

    cuts = raw.get("cuts")
    if not isinstance(cuts, list) or not cuts:
        raise ValueError("The project contains no approved song section cut grid.")
    checked_cuts = []
    frame = 0
    for cut in cuts:
        if not isinstance(cut, dict):
            raise ValueError("The project contains an invalid song section cut.")
        first, last, frame = _cut_bounds(cut, frame, duration + 1 / FPS)
        checked_cuts.append({"start": first, "end": last})
    if frame != _frame_count(duration):
        raise ValueError("The last cut must reach the end of the saved song section.")
    return {
        "id": identifier, "revision": revision, "name": name, "audioPath": audio_path,
        "fingerprint": _digest(raw.get("fingerprint"), "song section soundtrack"),
        "start": start, "duration": duration, "settings": _project_settings(raw.get("settings")),
        "beats": beats, "words": words, "cuts": checked_cuts,
    }


def _section_bundle(raw, decode, *, require_draft=False):
    if not isinstance(raw, dict):
        raise ValueError("The project contains an invalid song section bundle.")
    source = raw.get("draft")
    if not isinstance(source, dict) and (require_draft or source is not None):
        raise ValueError("The project contains an incomplete batch draft.")
    section = _song_section(raw.get("section"), decode)
    if source is None:
        return {"section": section, "draft": None}
    rows = source.get("rows")
    if not isinstance(rows, list):
        raise ValueError("The project contains an invalid batch row list.")
    cut_frames = [_frame_count(cut["end"]) for cut in section["cuts"]]
    mapped = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("footage", []), list):
            raise ValueError("The project contains an invalid batch row.")
        raw_plan = row.get("plan")
        plan = map_plan_paths(_plan(raw_plan, section, allow_gaps=False), decode)
        if plan is not None:
            _plan_paths(plan)
            if (not _plan_section_matches(plan, section)
                    or abs(plan["cutStart"] - section["start"]) > 1e-6
                    or [_frame_count(cut["end"]) for cut in plan["cuts"]] != cut_frames):
                raise ValueError("A project batch row does not use the approved song section cuts.")
        mapped.append({
            **row, "footage": [decode(path) for path in row.get("footage", [])],
            "plan": plan, "settings": _project_settings(row.get("settings", {})),
        })
    draft = batch_fields({"position": source.get("position", 0), "rows": mapped})
    if draft["position"] > section["duration"]:
        raise ValueError("Keep the batch playhead inside the saved song section.")
    for row in draft["rows"]:
        limit = len(row["plan"]["cuts"]) if row["plan"] is not None else 0
        if row["selected"] >= max(1, limit) or any(index >= limit for index in row["locked"]):
            raise ValueError("Keep selected and locked shots inside each saved batch cut plan.")
    return {"section": section, "draft": draft}


def _project_sections(raw, decode):
    if not isinstance(raw, list):
        raise ValueError("The project must contain a list of saved song sections.")
    bundles, seen = [], set()
    for value in raw:
        bundle = _section_bundle(value, decode)
        archived = value.get("archived", False)
        if type(archived) is not bool:
            raise ValueError("The project contains an invalid song section archive status.")
        section = bundle["section"]
        key = (section["id"], section["revision"])
        if key in seen:
            raise ValueError("The project contains a repeated saved song section revision.")
        seen.add(key)
        bundles.append({**bundle, "archived": archived})
    return bundles


def _encode_section_bundle(bundle, encode):
    section, draft = bundle["section"], bundle["draft"]
    result = {"section": {**section, "audioPath": encode(section["audioPath"])}}
    if draft is not None:
        result["draft"] = _map_batch_paths(draft, encode)
    if bundle.get("archived"):
        result["archived"] = True
    return result


def _json_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("The project file contains repeated fields.")
    return result


def _invalid_number(_value):
    raise ValueError("The project file contains an invalid number.")


def read_project(path: Path) -> dict:
    with path.open("rb") as file:
        payload = file.read(_MAX_BYTES + 1)
    if len(payload) > _MAX_BYTES:
        raise ValueError("This project file is too large.")
    try:
        document = json.loads(payload.decode("utf-8"), object_pairs_hook=_json_object, parse_constant=_invalid_number)
    except (UnicodeError, ValueError, RecursionError) as error:
        raise ValueError("This is not a readable Auto Content project file.") from error
    if not isinstance(document, dict) or document.get("format") != _FORMAT:
        raise ValueError("This is not an Auto Content project file.")
    version = document.get("version")
    if type(version) is not int or version not in (
        _VERSION, _BATCH_VERSION, _TIMELINE_VERSION, _SECTION_VERSION, _PROJECT_EDITOR_VERSION,
    ):
        raise ValueError("This Auto Content project file version is unsupported.")
    root = path.parent.resolve()

    def decode(value):
        return _decode_reference(value, root)

    if version == _VERSION:
        return _snapshot(document.get("draft"), decode)
    if version in (_SECTION_VERSION, _PROJECT_EDITOR_VERSION):
        sections = _project_sections(document.get("projectSections", []), decode)
        versions = version_fields(document.get("projectVersions"))
        if version == _SECTION_VERSION and not sections:
            raise ValueError("The project contains no saved song sections.")
        draft, versions = _version_snapshots(
            document.get("draft"), versions, decode, sections, require_sections=True,
        )
        draft.update(projectVersions=versions, projectSections=sections)
        if version == _PROJECT_EDITOR_VERSION and "lyricGroups" in document:
            draft["lyricGroups"] = lyric_group_fields(document["lyricGroups"])
        return draft
    if version == _TIMELINE_VERSION:
        batch = (_section_bundle(document["projectBatch"], decode, require_draft=True)
                 if "projectBatch" in document else None)
        draft, versions = _version_snapshots(
            document.get("draft"), version_fields(document.get("projectVersions")), decode,
            [batch] if batch else [],
        )
        draft["projectVersions"] = versions
        if batch is not None:
            draft["projectBatch"] = batch
        return draft
    batch = _section_bundle(document.get("projectBatch"), decode, require_draft=True)
    draft = _snapshot(document.get("draft"), decode, batch["section"])
    draft["projectBatch"] = batch
    return draft


def save_project(path: Path, draft: dict, project_batch=None, *, project_versions=None, project_sections=None,
                 lyric_groups=None) -> None:
    root = path.parent.resolve()

    def encode(value):
        return _encode_reference(value, root)

    sections = _project_sections(project_sections, _local_reference) if project_sections is not None else []
    batch = (_section_bundle(project_batch, _local_reference, require_draft=True)
             if project_batch is not None else None)
    if sections and batch is not None:
        raise ValueError("Save the batch with its song section in the project.")
    versions = version_fields(project_versions) if project_versions is not None else None
    groups = lyric_group_fields(lyric_groups) if lyric_groups is not None else []
    if groups or sections or (versions and (versions["active"] != 1 or versions["inactive"] or versions.get("names")
                                            or versions.get("sectionDrafts") or versions.get("retainedSections"))):
        versions = versions or {"active": 1, "inactive": []}
        snapshot, versions = _version_snapshots(
            draft, versions, _local_reference, sections or ([batch] if batch else []),
            require_sections=bool(sections or versions.get("sectionDrafts") or versions.get("retainedSections")),
        )
        version = _SECTION_VERSION if sections else _TIMELINE_VERSION
        if groups or versions.get("sectionDrafts") or versions.get("retainedSections"):
            version = _PROJECT_EDITOR_VERSION
        document = {
            "format": _FORMAT, "version": version,
            "draft": _map_paths(snapshot, encode),
            "projectVersions": map_version_drafts(versions, lambda entry: _map_paths(entry, encode)),
        }
    else:
        snapshot = _snapshot(draft, _local_reference, batch["section"] if batch else None)
        document = {"format": _FORMAT, "version": _BATCH_VERSION if batch else _VERSION,
                    "draft": _map_paths(snapshot, encode)}
    if batch is not None:
        document["projectBatch"] = _encode_section_bundle(batch, encode)
    if sections:
        document["projectSections"] = [_encode_section_bundle(bundle, encode) for bundle in sections]
    if groups:
        document["lyricGroups"] = groups
    data = json.dumps(document, allow_nan=False).encode("utf-8")
    if len(data) > _MAX_BYTES:
        raise ValueError("This project file is too large.")
    _replace_file(root / path.name, data)


def _replace_file(path, data):
    staging = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=".auto-content-", suffix=".tmp", delete=False) as file:
            staging = Path(file.name)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(staging, path)
    except BaseException as error:
        if staging is not None:
            try:
                staging.unlink(missing_ok=True)
            except OSError as cleanup:
                error.add_note(f"Could not clean up the staged file: {cleanup}")
        raise
