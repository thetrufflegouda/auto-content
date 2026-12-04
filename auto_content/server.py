"""Serve the local editor and manage its short-lived media workers."""

import json
import math
import mimetypes
import os
import re
import shutil
import signal
import sqlite3
import struct
import subprocess
import sys
import threading
import time
from collections import deque
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, quote, unquote, urlsplit
from uuid import NAMESPACE_URL, uuid4, uuid5

from .batch_store import (
    batch_fields, initialize_batch_drafts, public_batch_draft, read_batch_draft, read_batch_snapshot, store_batch_draft,
    write_batch_draft,
)
from .caption_style import caption_text_patch, font_family, word_style_override
from .clip_remux import CLIP_WINDOW_DURATION, CLIP_WINDOW_STEP
from .draft_media import (
    draft_analysis_result, media_fingerprint, require_footage_signatures, restore_plan_assets, unchanged_plan_assets,
)
from .draft_store import (
    DraftConflict, clear_draft, draft_paths, editor_fields, expect_revision, public_draft, read_draft, repeated_write,
    store_draft,
)
from .export_destination import ExportDestination
from .render import DEFAULT_LINE_SPACING, FPS, _DIMENSIONS, _frame_count
from .fonts import caption_font_scale, installed_families
from .footage_style import cut_footage_look, footage_look
from .lyric_group_store import (
    add_lyric_group, delete_lyric_group, initialize_lyric_groups, read_lyric_group, read_lyric_groups, restore_lyric_groups,
)
from .media_cache import MediaCache
from .media_tools import media_program
from .project_batch import capture_export_folder, fit_saved_cuts, next_section_export, section_words
from .version_store import (
    inactive_drafts, initialize_versions, project_section_drafts, read_versions, reconcile_section_drafts,
    remove_section_drafts, section_updates, share_section_updates, store_versions, swap_section_draft,
    version_name, without_word_overrides,
)
from .worker import AUDIO_SUFFIXES, MAX_BIN_ROOTS, VIDEO_SUFFIXES, _local_path, _media_signature, _thumbnail, model_ready


PROJECT_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = Path(__file__).resolve().parent / "web"
_DEFAULT_SKIN = "paper"
_SKIN_CHOICES = {_DEFAULT_SKIN, "console", "original", "olive", "blue", "graphite"}
_ORIGINAL_PREVIEW_PROFILE = 1  # Change when the browser compatibility rules change.
_SONG_ANALYSIS_REVISION = 2  # Beat timestamps now follow the attack within the tracked beat.
# A browser PNG can exceed the uncompressed RGBA size slightly.
_MAX_CAPTION_PNG_BYTES = 10 * 1024 * 1024
_PLAYBACK_STAGES = {
    "song": ("audio.m4a", "audioUrl", "/audio"),
    "clip": ("clip.mp4", "previewUrl", "/clip"),
    "thumbnail": ("thumbnail.jpg", "thumbnailUrl", "/thumbnail"),
}
DEFAULT_SETTINGS = {
    "aspect": "9:16", "framing": "fill", "captions": "reveal",
    "position": "top", "accent": "#FDE047", "cutRhythm": "fixed", "every": 2, "seed": 0,
    "font": "default", "letterCase": "original", "layout": "justify",
    "lyricBox": None, "textBlur": 0, "textGrain": 0, "lineSpacing": DEFAULT_LINE_SPACING,
}
SETTINGS_CHOICES = {
    "aspect": {"9:16", "1:1", "16:9"}, "framing": {"fill", "fit"},
    "cutRhythm": {"adaptive", "fixed"},
    "captions": {"reveal", "single", "karaoke", "plain", "off"}, "position": {"bottom", "middle", "top"},
}


def _lyric_box(value):
    if value is None:
        return None
    members = ("x", "y", "width", "height")
    if not isinstance(value, dict) or any(
        type(value.get(name)) not in (int, float) or not 0 <= value[name] <= 1 for name in members
    ):
        raise ValueError("Use a lyric box with normalized coordinates inside the frame.")
    x, y, width, height = (float(value[name]) for name in members)
    tolerance = 1e-9
    if width + tolerance < 0.15 or height + tolerance < 0.08:
        raise ValueError("The lyric box needs to be at least 15% wide and 8% tall.")
    if x + width > 1 + tolerance or y + height > 1 + tolerance:
        raise ValueError("Keep the lyric box inside the frame.")
    return {"x": x, "y": y, "width": min(width, 1 - x) if x + width > 1 else width,
            "height": min(height, 1 - y) if y + height > 1 else height}


def _settings(patch, base=None):
    if not isinstance(patch, dict):
        raise ValueError("Editing settings must be an object.")
    result = {**DEFAULT_SETTINGS, **(base or {})}
    if base is not None:
        result["layout"] = base.get("layout", "center")
        result["position"] = base.get("position", "bottom")
        if "lineSpacing" not in base:
            result.pop("lineSpacing")
    for name, choices in SETTINGS_CHOICES.items():
        if name in patch:
            value = patch[name]
            if not isinstance(value, str) or value not in choices:
                raise ValueError(f"Choose a supported value for {name}.")
            result[name] = value
    for name in ("every", "seed"):
        if name in patch:
            value = patch[name]
            if type(value) is not int or value < (1 if name == "every" else 0):
                raise ValueError("Cut interval must be a positive whole number." if name == "every" else
                                 "Variation seed must be a nonnegative whole number.")
            result[name] = value
    if "lyricBox" in patch:
        result["lyricBox"] = _lyric_box(patch["lyricBox"])
    if "footageLook" in patch:
        result["footageLook"] = footage_look(patch["footageLook"])
    result.update(caption_text_patch(patch))
    return result


def _template_settings(patch, base=None):
    if isinstance(patch, dict):
        patch = {name: value for name, value in patch.items() if name != "lyricBox"}
    settings = _settings(patch, base)
    settings.pop("lyricBox")
    return settings


def _settings_base(body, inherited=None):
    snapshot = body.get("settingsSnapshot", False)
    if type(snapshot) is not bool:
        raise ValueError("Specify whether the editing settings are a complete snapshot.")
    # The editor omits optional typography fields when a saved look uses legacy styling.
    return {} if snapshot else inherited


def _export_preview_captions(body):
    value = body.get("previewCaptions", False)
    if type(value) is not bool:
        raise ValueError("Specify whether to export lyrics from the preview.")
    return value


def _time(value, label, *, positive=False):
    if type(value) in (int, float):
        try:
            number = float(value)
            if math.isfinite(number) and (number > 0 if positive else number >= 0):
                return number
        except OverflowError:
            pass
    raise ValueError(f"Enter a valid number of seconds for {label}.")


def _version_shots(draft):
    """Return the shot starts and IDs in the marked range at preview/export frame precision."""
    plan = draft["plan"]
    if plan is None:
        return []
    bounds, cuts = draft["range"], plan["cuts"]
    if bounds is None:
        return [(cut["start"], cut["file"]) for cut in cuts]
    duration = bounds["end"] - bounds["start"]
    if _frame_count(duration) < 1:
        return []
    return [(cut["start"], cut["file"]) for cut in fit_saved_cuts(plan, bounds["start"], duration)]


def _timed_words(words, duration):
    if not isinstance(words, list):
        raise ValueError("Lyrics must be a list of timed words.")
    validated = []
    for word in words:
        if not isinstance(word, dict) or not isinstance(word.get("text"), str) or not word["text"].strip():
            raise ValueError("Each included lyric needs text and start and end times.")
        if word.get("start") is None or word.get("end") is None:
            raise ValueError("Set both times for each included lyric or exclude the untimed word.")
        start = _time(word["start"], "lyric start")
        end = _time(word["end"], "lyric end")
        if min(end, duration) <= start or end > duration + 0.001:
            raise ValueError("Each lyric must end after it starts and within the excerpt.")
        entry = {"text": word["text"], "start": start, "end": min(end, duration)}
        if "line" in word:
            if type(word["line"]) is not int or word["line"] < 0:
                raise ValueError("A lyric line reference must be a nonnegative whole number.")
            entry["line"] = word["line"]
        if "breakBefore" in word:
            if type(word["breakBefore"]) is not bool:
                raise ValueError("Send a valid lyric row break.")
            if word["breakBefore"]:
                entry["breakBefore"] = True
        if "styleOverride" in word and (style := word_style_override(word["styleOverride"])):
            entry["styleOverride"] = style
        validated.append(entry)
    return validated


def _approved_lines(words):
    lines = {}
    for word in words:
        if "line" in word:
            lines.setdefault(word["line"], []).append(word["text"])
    return [{"id": line, "text": " ".join(text), "status": "aligned"} for line, text in lines.items()]


def _timeline_cuts(cuts, duration, footage, *, trim_to=None, allow_gaps=True):
    from .render import FPS, _frame_count

    if not isinstance(cuts, list) or not cuts:
        raise ValueError("Send a clip or an explicit gap covering the timeline.")
    output = []
    previous = 0
    final_frame = _frame_count(trim_to if trim_to is not None else duration)
    for number, cut in enumerate(cuts, 1):
        if not isinstance(cut, dict) or "file" not in cut:
            raise ValueError("A timeline clip refers to footage outside this analysis.")
        file = cut["file"]
        if file is None:
            if not allow_gaps:
                raise ValueError("Batch shots need footage at each approved cut.")
        elif not isinstance(file, str) or file not in footage:
            raise ValueError("A timeline clip refers to footage outside this analysis.")
        start = _time(cut.get("start"), "cut start")
        end = _time(cut.get("end"), "cut end", positive=True)
        source_start = _time(cut.get("source_start"), "clip source start")
        if file is None and source_start != 0:
            raise ValueError("A timeline gap must start at zero in its source.")
        look = cut_footage_look(cut)
        if max(start, end) > duration + 1 / FPS:
            raise ValueError(f"Cut {number} must stay inside the excerpt.")
        first = _frame_count(start)
        if trim_to is not None:
            if start >= end:
                raise ValueError(f"Cut {number} must end after it starts.")
            if start >= trim_to or first >= final_frame:
                continue
            end = min(end, trim_to)
        last = _frame_count(end)
        if first != previous or not first < last <= final_frame:
            raise ValueError(f"Cut {number} must join the previous cut and stay inside the excerpt.")
        clip = {
            "file": footage[file] if file is not None else None, "source_start": source_start,
            "start": first / FPS, "end": last / FPS,
        }
        if look is not None:
            clip["footageLook"] = look
        output.append(clip)
        previous = last
    if previous != final_frame:
        raise ValueError("The last cut must reach the end of the excerpt.")
    return output


class _SectionConflict(ValueError):
    pass


def _check_section_revision(expected, current):
    if expected is None:
        return
    if type(expected) is not int or expected < 1:
        raise ValueError("The saved section revision must be a positive whole number.")
    if expected != current:
        raise _SectionConflict("The saved song section has changed. Reopen it to use the latest timing.")


def _section_name(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 120:
        raise ValueError("Give the song section a name between 1 and 120 characters.")
    return value.strip()


def _draft_write_id(body):
    value = body.get("writeId")
    if value is not None and (not isinstance(value, str) or re.fullmatch(r"[0-9a-f-]{36}", value) is None):
        raise ValueError("Send a valid draft save identifier.")
    return value


class _WindowsJob:
    """The OS terminates every assigned process when this handle closes."""

    def __init__(self, process):
        import ctypes
        from ctypes import wintypes

        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimits), ("IoInfo", ctypes.c_ulonglong * 6),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        class Accounting(ctypes.Structure):
            _fields_ = [
                ("TotalUserTime", ctypes.c_longlong), ("TotalKernelTime", ctypes.c_longlong),
                ("ThisPeriodTotalUserTime", ctypes.c_longlong), ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateJobObjectW
        create.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        create.restype = wintypes.HANDLE
        set_limits = kernel.SetInformationJobObject
        set_limits.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        set_limits.restype = wintypes.BOOL
        assign = kernel.AssignProcessToJobObject
        assign.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        assign.restype = wintypes.BOOL
        self._close = kernel.CloseHandle
        self._close.argtypes = (wintypes.HANDLE,)
        self._close.restype = wintypes.BOOL
        self._terminate = kernel.TerminateJobObject
        self._terminate.argtypes = (wintypes.HANDLE, wintypes.UINT)
        self._terminate.restype = wintypes.BOOL
        self._query = kernel.QueryInformationJobObject
        self._query.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p)
        self._query.restype = wintypes.BOOL
        self._status = Accounting()
        self._status_pointer = ctypes.byref(self._status)
        self._status_size = ctypes.sizeof(self._status)
        self._handle = create(None, None)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not set_limits(self._handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)) or not assign(
            self._handle, int(process._handle)
        ):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def close(self):
        handle, self._handle = self._handle, None
        if not handle:
            return
        try:
            if self._query(handle, 1, self._status_pointer, self._status_size, None) and self._status.ActiveProcesses:
                # A child can keep its output handle open after the Python worker dies.
                if self._terminate(handle, 1):
                    deadline = time.monotonic() + 2
                    while self._query(handle, 1, self._status_pointer, self._status_size, None):
                        if self._status.ActiveProcesses == 0 or time.monotonic() >= deadline:
                            break
                        time.sleep(0.02)
        finally:
            self._close(handle)


class _WorkerProcess:
    def __init__(self, request=None, *, command=None):
        if command is None:
            executable = Path(sys.executable)
            if executable.name.lower() == "pythonw.exe":
                executable = executable.with_name("python.exe")
            args = ["--worker"] if getattr(sys, "frozen", False) else ["-u", "-m", "auto_content.worker"]
            command = [str(executable), *args]
        self._close_lock = threading.Lock()
        self._closed = False
        self._direct = request is None
        self.process = subprocess.Popen(
            command, cwd=PROJECT_DIR,
            stdin=subprocess.PIPE if request is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace", close_fds=True,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            start_new_session=os.name != "nt",
        )
        self._job = None
        try:
            if os.name == "nt" and not self._direct:
                self._job = _WindowsJob(self.process)
            if request is not None:
                self.process.stdin.write(json.dumps(request, allow_nan=False) + "\n")
                self.process.stdin.close()
        except BaseException:
            if self._job is None and self.process.poll() is None:
                self.process.kill()
            self.close()
            self.process.wait()
            if self.process.stdin is not None:
                self.process.stdin.close()
            self.process.stdout.close()
            raise

    def close(self):
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        if self._job is not None:
            self._job.close()
        elif os.name == "nt" and self._direct:
            if self.process.poll() is None:
                self.process.kill()
        elif os.name != "nt":
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


@dataclass
class _Job:
    identifier: str
    operation: str
    request: dict
    status: str = "queued"
    stage: str = "Waiting for the media worker"
    error: str | None = None
    result: dict | None = None
    sources: dict | None = None
    output: Path | None = None
    worker: _WorkerProcess | None = None
    clip_key: tuple | None = None
    export_destination: ExportDestination | None = None
    task: Future | None = None
    stage_id: str | None = None
    caption_stage: Path | None = None
    pending_caption_frames: list[int] | None = None
    preview_consumers: set[str | None] = field(default_factory=set)

    def public(self):
        payload = {"id": self.identifier, "status": self.status, "stage": self.stage}
        if self.error is not None:
            payload["error"] = self.error
        if self.result is not None:
            payload["result"] = self.result
        return payload


class AppSession:
    def __init__(self, data_dir=None, output_dir=None, model_dir=None):
        self.data_dir = Path(data_dir or PROJECT_DIR / ".local").resolve()
        self.output_dir = Path(output_dir or PROJECT_DIR / "outputs").resolve()
        self.model_dir = Path(model_dir or os.environ.get("AUTO_CONTENT_MODEL_DIR") or
                              PROJECT_DIR / "models" / "whisper").resolve()
        self.work_root = self.data_dir / "jobs"
        self.work_root.mkdir(parents=True, exist_ok=True)
        if self.work_root.resolve() != self.work_root:
            raise ValueError("The app’s media staging folder must be inside its data folder.")
        self.preview_dir = self.data_dir / "previews"
        self.preview_dir.mkdir(exist_ok=True)
        if self.preview_dir.resolve() != self.preview_dir:
            raise ValueError("The app’s draft previews must be inside its data folder.")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "state.sqlite3"
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("CREATE TABLE IF NOT EXISTS templates (id TEXT PRIMARY KEY, name TEXT, settings TEXT)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS video_looks (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE, look TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS app_preferences (
                    id INTEGER PRIMARY KEY CHECK (id = 1), skin TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS song_sections (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, audio_path TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, start REAL NOT NULL, duration REAL NOT NULL,
                    settings TEXT NOT NULL, beats TEXT NOT NULL, words TEXT NOT NULL, cuts TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1, archived INTEGER NOT NULL DEFAULT 0
                )
            """)
            columns = {column[1] for column in conn.execute("PRAGMA table_info(song_sections)")}
            if "revision" not in columns:
                conn.execute("ALTER TABLE song_sections ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")
            if "archived" not in columns:
                conn.execute("ALTER TABLE song_sections ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS editor_draft (
                    id INTEGER PRIMARY KEY CHECK (id = 1), revision INTEGER NOT NULL, snapshot TEXT NOT NULL
                )
            """)
            initialize_batch_drafts(conn)
            initialize_versions(conn)
            initialize_lyric_groups(conn)
            root = self.data_dir.parent
            revision, recovery = read_draft(conn, root)
            if recovery is not None:
                versions = read_versions(conn, root)
                repaired, changed = reconcile_section_drafts(recovery, versions)
                if repaired is not recovery:
                    store_draft(conn, root, revision, repaired)
                if changed:
                    store_versions(conn, root, versions)
        self._lock = threading.Lock()
        self._closed = False
        self._jobs = {}
        self._export_destinations = {}
        self._batch_export_folders = {}
        self._batch_sources = {}
        self._batch_audio = {}
        self._batch_preview_snapshots = {}
        self._clip_jobs = {}
        self._song_jobs = {}
        self._model_setup_job = None
        self._thumbnails = {}
        self._thumbnail_ids = {}
        self._preview_scopes = {}
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="auto-content-media")
        self._preview_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="auto-content-preview")
        self._render_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="auto-content-export")
        self._bin_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="auto-content-bin")
        self._media_cache = MediaCache(self.data_dir / "media-cache-v1")

    def _connect(self):
        return closing(sqlite3.connect(self.db_path))

    def skin(self):
        with self._connect() as conn:
            row = conn.execute("SELECT skin FROM app_preferences WHERE id = 1").fetchone()
        return row[0] if row and row[0] in _SKIN_CHOICES else _DEFAULT_SKIN

    def save_skin(self, body):
        skin = body.get("skin")
        if not isinstance(skin, str) or skin not in _SKIN_CHOICES:
            raise ValueError("Choose an available app skin.")
        with self._connect() as conn, conn:
            conn.execute("""
                INSERT INTO app_preferences (id, skin) VALUES (1, ?)
                ON CONFLICT(id) DO UPDATE SET skin = excluded.skin
            """, (skin,))
        return {"skin": skin}

    def model_setup_prompt(self):
        return os.environ.get("AUTO_CONTENT_INSTALLED") == "1" and not (
            self.data_dir / ".lyrics-setup-asked"
        ).is_file()

    def setup_model(self, body):
        install = body.get("install")
        if type(install) is not bool:
            raise ValueError("Choose whether to install the local lyric generator.")
        try:
            with (self.data_dir / ".lyrics-setup-asked").open("xb"):
                pass
        except FileExistsError:
            pass
        if not install or model_ready(self.model_dir):
            return {"id": None}
        return self._enqueue("model-setup", {"modelDir": str(self.model_dir)})

    def _read_draft(self):
        with self._connect() as conn:
            return read_draft(conn, self.data_dir.parent)

    def draft(self, song_id=None, *, include_version=False):
        root = self.data_dir.parent
        with self._connect() as conn, conn:
            conn.execute("BEGIN")
            revision, draft = read_draft(conn, root)
            result = public_draft(revision, draft)
            association = draft["section"] if draft is not None else None
            versions = read_versions(conn, root)
            number = versions["active"]
            parked = [entry["draft"]["section"] for entry in versions.get("sectionDrafts", [])
                      if entry["number"] == number]
            if include_version:
                result["activeDraftName"] = versions.get("names", {}).get(str(number), f"Draft {number}")
                result["projectSections"] = self._project_sections(conn, draft, versions)
                result["hasParkedUnnamedEdit"] = None in parked
            archived = {}
            for reference in (association, *parked):
                if reference is None or reference["id"] in archived:
                    continue
                row = conn.execute("""
                    SELECT id, name, audio_path, start, duration, settings, revision FROM song_sections
                    WHERE id = ? AND revision = ? AND archived = 1
                """, (reference["id"], reference["revision"])).fetchone()
                if row is not None:
                    archived[reference["id"]] = {**self._section_summary(row), "archived": True}
            if association is not None and association["id"] in archived:
                result["archivedSection"] = archived.pop(association["id"])
            if archived:
                result["archivedSections"] = list(archived.values())
        if song_id and draft and self._same_draft_song(draft, song_id):
            result["reusableSongId"] = song_id
        return result

    def _same_draft_song(self, draft, song_id):
        if not draft["audio"] or not draft["audioFingerprint"]:
            return False
        try:
            source = self._completed_song(song_id).sources
            if (draft["audio"] != source["audio"] or
                    draft["audioFingerprint"] != source["fingerprint"]):
                return False
            path = _local_path(draft["audio"])
            return str(path) == source["audio"] and _media_signature(path) == tuple(source["audioSignature"])
        except (OSError, ValueError, RuntimeError):
            return False

    def save_project_file(self, path: Path, revision: int):
        from .project_file import save_project

        project_sections = {}
        root = self.data_dir.parent
        with self._connect() as conn, conn:
            conn.execute("BEGIN")
            current, draft = read_draft(conn, root)
            expect_revision(revision, current)
            if draft is None:
                raise ValueError("Start an edit before saving a project.")
            versions = read_versions(conn, root)
            lyric_groups = read_lyric_groups(conn)
            snapshots = [draft, *inactive_drafts(versions)]
            parked = {id(entry["draft"]) for entry in versions.get("sectionDrafts", [])}
            for snapshot in snapshots:
                association = snapshot["section"]
                if association is None:
                    continue
                identifier, section_revision = association["id"], association["revision"]
                key = (identifier, section_revision)
                if key in project_sections:
                    continue
                section = self._section_record(conn, identifier, include_archived=True)
                _, board = read_batch_snapshot(conn, root, identifier, section_revision)
                if section is None or section["revision"] != section_revision:
                    if board is not None or id(snapshot) in parked:
                        raise DraftConflict("The saved song section changed. Open its current revision before saving this project.")
                    snapshot["section"] = None
                    continue
                archived = section.pop("archived")
                project_sections[key] = {"section": section, "draft": board, "archived": archived}
            for identifier in versions.get("retainedSections", []):
                section = self._section_record(conn, identifier, include_archived=True)
                if section is None:
                    raise DraftConflict("A shared song section is missing from this project.")
                key = (identifier, section["revision"])
                if key not in project_sections:
                    _, board = read_batch_snapshot(conn, root, *key)
                    archived = section.pop("archived")
                    project_sections[key] = {"section": section, "draft": board, "archived": archived}
        save_project(path, draft, project_versions=versions, project_sections=list(project_sections.values()),
                     lyric_groups=lyric_groups)

    def new_project(self, revision):
        root = self.data_dir.parent
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            current = clear_draft(conn, root, revision, _settings({}))
            store_versions(conn, root, {"active": 1, "inactive": []})
            restore_lyric_groups(conn, [])
        self._clear_batch_sources()
        return current

    def open_project_file(self, path: Path, revision: int):
        from .project_file import read_project

        current, _ = self._read_draft()
        expect_revision(revision, current)
        draft = read_project(path)
        project_sections = draft.pop("projectSections", [])
        project_batch = draft.pop("projectBatch", None)
        if project_batch is not None:
            project_sections.append(project_batch)
        versions = draft.pop("projectVersions", {"active": 1, "inactive": []})
        lyric_groups = draft.pop("lyricGroups", [])
        snapshots = [draft, *inactive_drafts(versions)]
        for snapshot in snapshots:
            snapshot["settings"] = _settings(snapshot["settings"], {})
            snapshot["writeId"] = None
        root = self.data_dir.parent
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            current, _ = read_draft(conn, root)
            expect_revision(revision, current)
            restored_sections = {}
            for bundle in project_sections:
                source = bundle["section"]
                restored_sections[source["id"], source["revision"]] = self._restore_project_section(conn, root, bundle)
            if versions.get("retainedSections"):
                restored_ids = {identifier: association["id"] for (identifier, _), association in restored_sections.items()}
                versions["retainedSections"] = [restored_ids[identifier] for identifier in versions["retainedSections"]]
            for snapshot in snapshots:
                association = snapshot["section"]
                if association is not None:
                    snapshot["section"] = restored_sections[association["id"], association["revision"]]
                plan = snapshot["plan"]
                if plan is not None:
                    section = restored_sections.get((plan["sectionId"], plan["sectionRevision"]))
                    if section is not None:
                        plan.update(sectionId=section["id"], sectionRevision=section["revision"])
            draft, _ = reconcile_section_drafts(draft, versions)
            saved = store_draft(conn, root, revision, draft)
            store_versions(conn, root, versions)
            restore_lyric_groups(conn, lyric_groups)
        self._clear_batch_sources()
        return public_draft(*saved)

    def _clear_batch_sources(self):
        with self._lock:
            preview_scopes = tuple(self._preview_scopes)
            unfinished_exports = [job.identifier for job in self._jobs.values() if job.pending_caption_frames is not None]
            self._batch_sources.clear()
            self._batch_audio.clear()
            self._batch_preview_snapshots.clear()
        for scope in preview_scopes:
            self.cancel_preview_scope({"id": scope})
        for identifier in unfinished_exports:
            self.cancel_export_captions(identifier)

    def lyric_groups(self):
        with self._connect() as conn:
            return {"groups": read_lyric_groups(conn)}

    def save_lyric_group(self, body):
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            identifier = add_lyric_group(conn, body)
            return {"id": identifier, "groups": read_lyric_groups(conn)}

    def delete_lyric_group(self, body):
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            delete_lyric_group(conn, body.get("id"))
            return {"groups": read_lyric_groups(conn)}

    def lyric_group_export_name(self, identifier):
        from .lyric_group_file import lyric_filename

        with self._connect() as conn:
            return lyric_filename(read_lyric_group(conn, identifier)["name"])

    def export_lyric_group_file(self, path, identifier, fallback_style=None):
        from .lyric_group_file import save_lyric_file

        with self._connect() as conn:
            group = read_lyric_group(conn, identifier)
        save_lyric_file(path, group, fallback_style)

    def import_lyric_group_file(self, path):
        from .lyric_group_file import read_lyric_file

        return self.save_lyric_group(read_lyric_file(path))

    def _restore_project_section(self, conn, root, bundle):
        section = bundle["section"]
        section = {**section, "settings": _settings(section["settings"], {})}
        archived = bundle.get("archived", False)
        board = batch_fields(bundle["draft"]) if bundle["draft"] is not None else None
        if board is not None:
            for row in board["rows"]:
                row["settings"] = _settings(row["settings"], {})
                for name in ("position", "lyricBox", "every", "cutRhythm"):
                    row["settings"][name] = section["settings"][name]
        snapshot = None
        identifier = original_id = section["id"]
        revision = section["revision"]
        attempt = 0
        while True:
            candidate = {**section, "id": identifier}
            existing = self._section_record(conn, identifier, include_archived=True)
            matches = False
            if existing is not None:
                existing_archived = existing.pop("archived")
                matches = existing == candidate and (not archived or existing_archived)
            rebound = saved_board = None
            if board is not None:
                rebound = {**board, "rows": [
                    {**row, "plan": {**row["plan"], "sectionId": identifier, "sectionRevision": revision}
                     if row.get("plan") is not None else None}
                    for row in board["rows"]
                ]}
                _, saved_board = read_batch_snapshot(conn, root, identifier, revision)
                if saved_board is not None:
                    saved_board.pop("writeId", None)
            if matches and (board is None or rebound == saved_board):
                break
            if (existing is None or matches) and saved_board is None:
                if existing is None:
                    conn.execute("""
                        INSERT INTO song_sections
                            (id, name, audio_path, fingerprint, start, duration, settings, beats, words, cuts,
                             revision, archived)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (identifier, section["name"], section["audioPath"], section["fingerprint"],
                          section["start"], section["duration"],
                          *(json.dumps(section[key], allow_nan=False) for key in ("settings", "beats", "words", "cuts")),
                          revision, int(archived)))
                if rebound is not None:
                    store_batch_draft(conn, root, identifier, revision, 0, rebound)
                break
            # A repeat open can reuse the preserved copy, even if the original has newer edits.
            if snapshot is None:
                snapshot = json.dumps((section, board), sort_keys=True, separators=(",", ":"), allow_nan=False)
            attempt += 1
            identifier = uuid5(NAMESPACE_URL, f"auto-content:project-batch:{original_id}:{attempt}:{snapshot}").hex
        return {"id": identifier, "revision": revision}

    def _completed_song(self, identifier):
        with self._lock:
            job = self._jobs.get(identifier) if isinstance(identifier, str) else None
            if job is None or job.operation != "song" or job.status != "done" or not job.sources:
                raise ValueError("Open and verify the soundtrack first.")
            return job

    def _draft_plan(self, spec, previous, fingerprint, *, section=None):
        from .draft_media import capture_plan_assets
        from .render import FPS, _frame_count

        if not isinstance(spec, dict):
            raise ValueError("Send a valid draft cut plan.")
        analysis = self._completed_analysis(spec.get("id"))
        source, result = analysis.sources, analysis.result
        if section is not None and (result.get("sectionId"), result.get("sectionRevision")) != (
            section["id"], section["revision"],
        ):
            raise _SectionConflict("Prepare the draft using the current saved song section.")
        if fingerprint is not None and source["fingerprint"] != fingerprint:
            raise ValueError("The draft soundtrack differs from the cut plan’s recording.")
        cuts = spec.get("cuts")
        if not isinstance(cuts, list) or not cuts or not isinstance(cuts[-1], dict):
            raise ValueError("A draft cut plan needs a clip or a gap.")
        if section is None:
            cut_start = _time(spec.get("cutStart"), "the draft cut plan start")
            length = _time(cuts[-1].get("end"), "the draft cut plan length", positive=True)
        else:
            cut_start, length = section["start"], section["duration"]
        if cut_start + length > source["sourceDuration"] + 1 / FPS or (section is not None and length > 120 + 1 / FPS):
            raise ValueError("Keep the draft cut plan inside the soundtrack.")
        checked = _timeline_cuts(cuts, length, source["footage"], allow_gaps=section is None)
        if section is not None and [(_frame_count(cut["start"]), _frame_count(cut["end"])) for cut in checked] != [
            (_frame_count(cut["start"]), _frame_count(cut["end"])) for cut in section["cuts"]
        ]:
            raise ValueError("Keep the approved cut points in the saved song section.")
        saved_cuts = [{**row, "file": original["file"]} for original, row in zip(cuts, checked)]
        assets = capture_plan_assets(analysis, saved_cuts, previous["assets"] if previous else None)
        return source["fingerprint"], {
            "cutStart": cut_start, "cuts": saved_cuts, "assets": assets,
            "footagePaths": draft_paths(spec.get("footage", [])),
            "footage": [{key: value for key, value in row.items() if key != "thumbnailUrl"}
                        for row in result["footage"]],
            "start": result["start"], "duration": result["duration"],
            "beats": result["beats"], "waveform": result["waveform"],
            "sectionId": result.get("sectionId"), "sectionRevision": result.get("sectionRevision"),
        }

    def save_draft(self, body):
        revision, previous = self._read_draft()
        expected = body.get("revision")
        write_id = _draft_write_id(body)
        if repeated_write(revision, previous, expected, write_id):
            return public_draft(revision, previous)
        expect_revision(expected, revision)
        raw = body.get("draft")
        draft = editor_fields(raw)
        draft["settings"] = _settings(raw.get("settings", {}), {})
        previous_fingerprint = previous["audioFingerprint"] if previous else None
        fingerprint = previous_fingerprint
        song_duration = None
        if "songId" in raw:
            if raw["songId"] is None:
                fingerprint = None
            else:
                song = self._completed_song(raw["songId"])
                if draft["audio"].strip() != song.request["audio"]:
                    raise ValueError("The draft soundtrack field changed while its recording was being verified.")
                fingerprint = song.sources["fingerprint"]
                song_duration = song.sources.get("sourceDuration")
        elif previous_fingerprint is not None:
            draft["audio"] = previous["audio"]
        plan = previous["plan"] if previous else None
        if "plan" in raw:
            if raw["plan"] is None:
                plan = None
            else:
                fingerprint, plan = self._draft_plan(raw["plan"], plan, fingerprint)
        elif plan is not None and fingerprint != previous_fingerprint:
            raise ValueError("Keep the draft’s recording or start a separate edit before replacing its cut plan.")
        draft.update(audioFingerprint=fingerprint, plan=plan, writeId=write_id)
        shared = section_updates(previous, draft)
        root = self.data_dir.parent
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            saved = store_draft(conn, root, revision, draft)
            former = previous["section"] if previous else None
            target = draft["section"]["id"] if draft["section"] else None
            if former is not None and former["id"] != target:
                # Loading another recording parks the outgoing named timeline, including older project copies.
                if conn.execute("SELECT 1 FROM song_sections WHERE id = ? AND revision = ?",
                                (former["id"], former["revision"])).fetchone():
                    versions = read_versions(conn, root)
                    swap_section_draft(versions, target, previous, consume_incoming=False)
                    store_versions(conn, root, versions)
            elif shared and conn.execute(
                "SELECT 1 FROM song_sections WHERE id = ? AND revision = ? AND fingerprint = ?",
                (former["id"], former["revision"], fingerprint),
            ).fetchone():
                versions = read_versions(conn, root)
                if share_section_updates(versions, previous, shared, song_duration=song_duration):
                    store_versions(conn, root, versions)
            return public_draft(*saved)

    def resume_draft(self, body):
        revision, draft = self._read_draft()
        expect_revision(body.get("revision"), revision)
        if draft is None or draft["plan"] is None:
            raise ValueError("This draft has no cut plan to reopen.")
        song = self._completed_song(body.get("songId"))
        if song.sources["fingerprint"] != draft["audioFingerprint"]:
            raise ValueError("Choose the original recording to reopen this draft’s cuts.")
        plan = draft["plan"]
        if plan["cutStart"] + plan["cuts"][-1]["end"] > song.sources["sourceDuration"] + 1 / FPS:
            raise ValueError("The saved timeline extends past the end of the soundtrack.")
        request = {"draftPlan": plan, "audioSource": song.sources, "settings": draft["settings"]}
        if "footage" in body:
            request["replacementFootage"] = draft_paths(body["footage"])
        elif self._same_draft_song(draft, song.identifier) and (assets := unchanged_plan_assets(plan)) is not None:
            result = draft_analysis_result(plan, song.sources, assets)
            sources = result.pop("sources")
            identifier = uuid4().hex
            with self._lock:
                if self._closed:
                    raise ValueError("The application is closing.")
                result["footage"] = self._footage_thumbnails(result["footage"], sources)
                self._jobs[identifier] = _Job(identifier, "analyze", request, status="done", stage="Complete",
                                              result=result, sources=sources)
            return {"id": identifier}
        return self._enqueue("analyze", request)

    def versions(self):
        root = self.data_dir.parent
        with self._connect() as conn, conn:
            conn.execute("BEGIN")
            _, draft = read_draft(conn, root)
            saved = read_versions(conn, root)
        rows = [*saved["inactive"], {"number": saved["active"], "draft": draft}]
        names = saved.get("names", {})
        return {"active": saved["active"], "versions": [
            {"number": row["number"], "footage": self._version_footage(row["draft"]),
             **({"name": names[str(row["number"])]} if str(row["number"]) in names else {})}
            for row in sorted(rows, key=lambda item: item["number"])
        ]}

    def _version_footage(self, draft):
        if draft is None or draft["plan"] is None:
            return []
        plan = draft["plan"]
        catalog = {item["id"]: item for item in plan["footage"]}
        used_ids = dict.fromkeys(identifier for _, identifier in _version_shots(draft) if identifier is not None)
        footage, paths = [], set()
        with self._lock:
            for identifier in used_ids:
                asset = plan["assets"][identifier]
                if asset["path"] in paths:
                    continue
                paths.add(asset["path"])
                item = catalog[identifier]
                footage.append({
                    "path": asset["path"], "name": item["name"],
                    "thumbnailUrl": self._thumbnail_url(asset["path"], asset["signature"], item["duration"]),
                })
        return footage

    def create_version(self, body):
        paths = list(dict.fromkeys(path.strip() for path in draft_paths(body.get("footage", []))))
        if len(paths) > MAX_BIN_ROOTS:
            raise ValueError(f"Choose up to {MAX_BIN_ROOTS} footage files or folders at a time.")
        name = body.get("name")
        return self._activate_version(body.get("revision"), new_footage=paths,
                                      new_name=version_name(name) if name is not None and name != "" else None)

    def open_version(self, body):
        number = body.get("version")
        if type(number) is not int or number < 1:
            raise ValueError("Choose a draft number to open.")
        return self._activate_version(body.get("revision"), number=number)

    def rename_version(self, body):
        number = body.get("version")
        if type(number) is not int or number < 1:
            raise ValueError("Choose a draft number to rename.")
        name = version_name(body.get("name"))
        root = self.data_dir.parent
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            revision, _ = read_draft(conn, root)
            expect_revision(body.get("revision"), revision)
            versions = read_versions(conn, root)
            if number != versions["active"] and all(row["number"] != number for row in versions["inactive"]):
                raise ValueError("That draft is unavailable.")
            names = versions.setdefault("names", {})
            if name == f"Draft {number}":
                names.pop(str(number), None)
            else:
                names[str(number)] = name
            store_versions(conn, root, versions)
        return {"number": number, "name": name}

    def delete_version(self, body):
        number = body.get("version")
        if type(number) is not int or number < 1:
            raise ValueError("Choose a draft number to delete.")
        root = self.data_dir.parent
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            revision, draft = read_draft(conn, root)
            expect_revision(body.get("revision"), revision)
            versions = read_versions(conn, root)
            if number == versions["active"]:
                raise ValueError("Open another draft before deleting the current draft.")
            removed = [row["draft"] for row in versions["inactive"] if row["number"] == number]
            if draft is None or not removed:
                raise ValueError("That draft is unavailable.")
            parked = versions.get("sectionDrafts", [])
            removed.extend(row["draft"] for row in parked if row["number"] == number)
            versions["inactive"] = [row for row in versions["inactive"] if row["number"] != number]
            versions["sectionDrafts"] = [row for row in parked if row["number"] != number]
            versions.get("names", {}).pop(str(number), None)
            retained = dict.fromkeys(versions.get("retainedSections", []))
            for snapshot in removed:
                association = snapshot["section"]
                if association is not None and conn.execute(
                    "SELECT 1 FROM song_sections WHERE id = ? AND revision = ?",
                    (association["id"], association["revision"]),
                ).fetchone():
                    retained[association["id"]] = None
            versions["retainedSections"] = list(retained)
            store_versions(conn, root, versions)
        return {"active": versions["active"], "revision": revision}

    def _new_version_sections(self, conn, draft, versions, footage):
        fingerprint = draft["audioFingerprint"]
        sections = {}
        for identifier, shared in project_section_drafts(draft, versions, fingerprint).items():
            section = self._section_record(conn, identifier, include_archived=True)
            if section is None or section["fingerprint"] != fingerprint or (section["archived"] and shared is None):
                continue
            starting = self._initial_section_draft(section, draft, shared)
            target = {"id": identifier, "revision": section["revision"]}
            sections[identifier] = self._bind_section({**starting, "footage": footage}, target)
        return sections

    def _activate_version(self, revision, *, number=None, new_draft=None, new_footage=None, new_name=None):
        root = self.data_dir.parent
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            current, draft = read_draft(conn, root)
            expect_revision(revision, current)
            if draft is None:
                raise ValueError("Start an edit before changing drafts.")
            saved = read_versions(conn, root)
            active = saved["active"]
            if active == number:
                return {"active": active, "revision": current}
            draft, _ = reconcile_section_drafts(draft, saved)
            inactive = {row["number"]: row["draft"] for row in saved["inactive"]}
            new_sections = {}
            if new_footage is not None:
                bounds = draft["range"]
                if not draft["audioFingerprint"] or not bounds or not bounds["inPlaced"] or not bounds["outPlaced"]:
                    raise ValueError("Open a soundtrack and place In and Out before creating a draft.")
                new_sections = self._new_version_sections(conn, draft, saved, new_footage)
                current_section = draft["section"]["id"] if draft["section"] else None
                new_draft = new_sections.pop(current_section, None)
                if new_draft is None:
                    new_draft = {**draft, "footage": new_footage, "plan": None, "playhead": bounds["start"],
                                 "lyrics": without_word_overrides(draft["lyrics"])}
            if new_draft is not None:
                number = max(active, max(inactive, default=0)) + 1
                if new_name is not None:
                    saved.setdefault("names", {})[str(number)] = new_name
                if new_footage is not None:
                    parked = saved.setdefault("sectionDrafts", [])
                    parked.extend({"number": number, "draft": timeline} for timeline in new_sections.values())
            else:
                new_draft = inactive.pop(number, None)
                if new_draft is None:
                    raise ValueError("That draft is unavailable.")
            inactive[active] = draft
            new_revision, _ = store_draft(conn, root, revision, {**new_draft, "writeId": None})
            store_versions(conn, root, {**saved, "active": number, "inactive": [
                {"number": key, "draft": value} for key, value in inactive.items()
            ]})
            return {"active": number, "revision": new_revision}

    def _project_timelines(self):
        root = self.data_dir.parent
        with self._connect() as conn, conn:
            conn.execute("BEGIN")
            revision, active = read_draft(conn, root)
            versions = read_versions(conn, root)
            drafts = {entry["number"]: entry["draft"] for entry in versions["inactive"]}
            drafts[versions["active"]] = active
            parked = versions.get("sectionDrafts", [])
            section_ids = set(versions.get("retainedSections", []))
            for draft in [*drafts.values(), *(entry["draft"] for entry in parked)]:
                if draft and draft["section"]:
                    section_ids.add(draft["section"]["id"])
            sections = {
                key: self._section_record(conn, key, include_archived=True)
                for key in section_ids
            }

        audio_ids = {section["fingerprint"] for section in sections.values() if section is not None}
        originals = {fingerprint: project_section_drafts(active, versions, fingerprint) for fingerprint in audio_ids}
        timelines = {}
        for entry in parked:
            draft = entry["draft"]
            if draft["section"]:
                timelines.setdefault(entry["number"], {})[draft["section"]["id"]] = draft
        result = []
        for number, draft in sorted(drafts.items()):
            name = versions.get("names", {}).get(str(number), f"Draft {number}")
            rows = timelines.get(number, {})
            if draft and draft["section"]:
                rows[draft["section"]["id"]] = draft
            fingerprints = {snapshot["audioFingerprint"] for snapshot in rows.values()}
            if draft:
                fingerprints.add(draft["audioFingerprint"])
            for key, section in sections.items():
                if key not in rows and section and not section["archived"] and section["fingerprint"] in fingerprints:
                    rows[key] = self._initial_section_draft(section, draft, originals[section["fingerprint"]].get(key))
            if not rows and draft and draft["range"] and draft["range"]["inPlaced"] and draft["range"]["outPlaced"]:
                rows[None] = draft
            ordered = sorted(
                ((key, sections[key]["name"] if sections.get(key) else "Current edit", snapshot)
                 for key, snapshot in rows.items() if snapshot["range"] is not None),
                key=lambda row: (row[2]["range"]["start"], row[1].casefold(), row[0] or ""),
            )
            result.append((number, name, ordered))
        return revision, result

    def project_batch(self, *, open_preview=False):
        revision, drafts = self._project_timelines()
        catalog = {"revision": revision, "drafts": [
            {"number": number, "name": name, "sections": [
                {"id": key, "name": label, "start": snapshot["range"]["start"], "end": snapshot["range"]["end"],
                 "hasFootage": any(identifier is not None for _, identifier in _version_shots(snapshot))}
                for key, label, snapshot in sections
            ]} for number, name, sections in drafts
        ]}
        if open_preview:
            scope = self.open_preview_scope()
            with self._lock:
                self._batch_preview_snapshots[scope] = revision, {
                    (number, key): draft for number, _, rows in drafts for key, _, draft in rows
                }
                if len(self._batch_preview_snapshots) > 16:
                    self._batch_preview_snapshots.pop(next(iter(self._batch_preview_snapshots)))
            catalog["previewScope"] = scope
        return catalog

    def close_preview(self, body):
        result = self.cancel_preview_scope(body)
        if isinstance(body.get("id"), str):
            with self._lock:
                self._batch_preview_snapshots.pop(body["id"], None)
        return result

    @staticmethod
    def _project_render_request(snapshot, *, require_complete=True):
        bounds = snapshot["range"]
        if not bounds["inPlaced"] or not bounds["outPlaced"]:
            raise ValueError("Place In and Out in this section before previewing or exporting it.")
        if not snapshot["audio"] or not snapshot["audioFingerprint"]:
            raise ValueError("Reopen the original soundtrack for this section.")
        start, end = bounds["start"], bounds["end"]
        duration = end - start
        plan = snapshot["plan"]
        assets = plan["assets"] if plan is not None else {}
        cuts = _timeline_cuts(fit_saved_cuts(plan, start, duration), duration, {key: key for key in assets})
        settings = _settings(snapshot["settings"], {})
        words = [] if settings["captions"] == "off" else _timed_words(
            section_words(snapshot, start, end, require_complete=require_complete), duration,
        )
        return {"audio": snapshot["audio"], "fingerprint": snapshot["audioFingerprint"],
                "start": start, "duration": duration, "cuts": cuts, "words": words, "settings": settings,
                "projectAssets": assets}

    def _project_timeline(self, body):
        version, section_id = body.get("version"), body.get("sectionId")
        if type(version) is not int or (section_id is not None and not isinstance(section_id, str)):
            raise ValueError("Choose a section in this project.")
        if (scope := body.get("previewScope")) is not None:
            with self._lock:
                active = self._batch_preview_snapshots.get(scope) if isinstance(scope, str) else None
            if active is None:
                raise ValueError("This preview was closed. Open Batch Export again.")
            revision, snapshots = active
            expect_revision(body.get("revision"), revision)
            snapshot = snapshots.get((version, section_id))
        else:
            revision, drafts = self._project_timelines()
            expect_revision(body.get("revision"), revision)
            snapshot = next((item for number, _, rows in drafts if number == version
                             for key, _, item in rows if key == section_id), None)
        if snapshot is None:
            raise ValueError("That project section is unavailable.")
        return snapshot

    @staticmethod
    def _batch_song_request(snapshot):
        return {"audio": snapshot["audio"], "expectedFingerprint": snapshot["audioFingerprint"],
                "draftRecording": True}

    def project_batch_audio(self, body):
        return self._enqueue("song", self._batch_song_request(self._project_timeline(body)),
                             preview_scope=body.get("previewScope"))

    def project_batch_timeline(self, body):
        snapshot = self._project_timeline(body)
        request = self._project_render_request(snapshot, require_complete=False)
        song = self._cached_song(self._batch_song_request(snapshot))
        audio_url = song.result["audioUrl"] if song else self._batch_audio_url(request["audio"], request["fingerprint"])
        assets = request["projectAssets"]
        analysis_id = None
        used = {cut["file"] for cut in request["cuts"] if cut["file"] is not None}
        if used:
            analysis_id = uuid4().hex
            project_assets = {key: assets[key] for key in used}
            source = {"footage": {key: value["path"] for key, value in project_assets.items()},
                      "footageSignatures": {key: value["signature"] for key, value in project_assets.items()},
                      "projectAssets": project_assets}
            footage = [item for item in snapshot["plan"]["footage"] if item["id"] in used]
            with self._lock:
                self._batch_sources[analysis_id] = _Job(analysis_id, "batch-preview", {}, status="done",
                                                       result={"footage": footage}, sources=source)
                if len(self._batch_sources) > 128:
                    self._batch_sources.pop(next(iter(self._batch_sources)))
        return {key: request[key] for key in ("start", "duration", "cuts", "words", "settings")} | {
            "analysisId": analysis_id, "audioUrl": audio_url,
        }

    def project_batch_filmstrip(self, body):
        snapshot = self._project_timeline(body)
        request = self._project_render_request(snapshot, require_complete=False)
        catalogue = {item["id"]: item for item in (snapshot["plan"] or {}).get("footage", ())}
        assets = request["projectAssets"]
        cuts = request["cuts"]
        length = _frame_count(request["duration"])
        count = min(5, length)
        frames = []
        available = {}
        index = 0
        for position in range(count):
            frame = ((2 * position + 1) * length) // (2 * count)
            time = frame / FPS
            while time >= cuts[index]["end"] - 1e-9 and index < len(cuts) - 1:
                index += 1
            cut = cuts[index]
            thumbnail = None
            if (key := cut["file"]) is not None:
                if key not in available:
                    try:
                        available[key] = restore_plan_assets({key: assets[key]}, [cut])[key]
                    except ValueError:
                        available[key] = None
                if (asset := available[key]) is not None:
                    duration = catalogue[key]["duration"]
                    source_time = min(cut["source_start"] + max(0, time - cut["start"]), max(0, duration - .5 / FPS))
                    with self._lock:
                        thumbnail = self._thumbnail_url(asset["path"], asset["signature"], duration,
                                                        source_time=round(source_time, 6))
            frames.append({"time": time, "thumbnailUrl": thumbnail, "footageLook": cut.get("footageLook")})
        return {key: request[key] for key in ("duration", "words", "settings")} | {"frames": frames}

    def _batch_audio_url(self, path, expected_fingerprint):
        try:
            source = _local_path(path)
            if not source.is_file() or source.suffix.lower() not in AUDIO_SUFFIXES | VIDEO_SUFFIXES:
                raise ValueError
            signature = _media_signature(source)
        except (OSError, ValueError) as error:
            raise ValueError("Reopen the original soundtrack for this section.") from error
        with self._lock:
            for identifier, (previous, fingerprint, verified_signature, _) in self._batch_audio.items():
                if (source, expected_fingerprint, signature) == (previous, fingerprint, verified_signature):
                    return f"/batch-audio/{identifier}"
            identifier = uuid4().hex
            self._batch_audio[identifier] = source, expected_fingerprint, signature, False
            if len(self._batch_audio) > 64:
                self._batch_audio.pop(next(iter(self._batch_audio)))
        return f"/batch-audio/{identifier}"

    def batch_audio_source(self, identifier):
        with self._lock:
            entry = self._batch_audio.get(identifier)
        if entry is None:
            return None
        path, fingerprint, signature, verified = entry
        try:
            if _local_path(str(path)) != path or _media_signature(path) != signature:
                return None
            if not verified:
                actual, _ = media_fingerprint(path, changed="The soundtrack changed.", expected_signature=signature)
                if actual != fingerprint:
                    return None
                with self._lock:
                    if identifier not in self._batch_audio:
                        return None
                    self._batch_audio[identifier] = path, fingerprint, signature, True
        except (OSError, ValueError):
            return None
        return path, signature

    def direct_clip_signature(self, identifier):
        with self._lock:
            job = self._jobs.get(identifier)
            if job and job.result and job.result.get("previewMode") == "direct":
                return tuple(job.request["sourceSignature"])
        return None

    def register_batch_export_folder(self, path, project_name="Untitled"):
        folder = capture_export_folder(path)
        with self._lock:
            if self._closed:
                raise ValueError("The application is closing.")
            token = uuid4().hex
            self._batch_export_folders[token] = (*folder, project_name)
            return token

    def export_project_batch(self, body):
        preview_captions = _export_preview_captions(body)
        revision, drafts = self._project_timelines()
        expect_revision(body.get("revision"), revision)
        if "selected" in body:
            selection = body["selected"]
            if not isinstance(selection, list) or not selection or any(
                not isinstance(row, dict) or type(row.get("version")) is not int or
                "sectionId" not in row or (row["sectionId"] is not None and not isinstance(row["sectionId"], str))
                for row in selection
            ):
                raise ValueError("Select one or more sections to export.")
            selected = {(row["version"], row["sectionId"]) for row in selection}
            available = {(number, key) for number, _, rows in drafts for key, _, _ in rows}
            if not selected <= available:
                raise ValueError("A selected section is unavailable. Reopen Batch Export and select it again.")
            drafts = [(number, name, [row for row in rows if (number, row[0]) in selected])
                      for number, name, rows in drafts]
        if not any(rows for _, _, rows in drafts):
            raise ValueError("Save at least one song section or mark an excerpt before exporting.")
        token = body.get("destination")
        with self._lock:
            directory = self._batch_export_folders.pop(token, None) if isinstance(token, str) else None
        if directory is None:
            raise ValueError("Choose a folder for the batch export again.")
        folder, identity, project_name = directory
        # Preserve existing outputs and avoid case-only collisions even across platforms.
        try:
            reserved = {item.name.casefold() for item in folder.iterdir()}
        except OSError as error:
            raise ValueError("The export folder is unavailable. Choose it again.") from error
        jobs = []
        for number, draft_name, rows in drafts:
            for key, label, snapshot in rows:
                row = {"version": number, "sectionId": key}
                try:
                    request = {**self._project_render_request(snapshot), "previewOnly": False}
                    destination = next_section_export(folder, identity, project_name, draft_name, label, reserved)
                    source_paths = (asset["path"] for asset in request["projectAssets"].values())
                    destination.protect_sources((request["audio"], *source_paths))
                    row.update(self._enqueue("render", request, export_destination=destination,
                                             preview_captions=preview_captions))
                    row["fileName"] = destination.path.name
                except ValueError as error:
                    row["error"] = str(error)
                except OSError:
                    row["error"] = "Could not use the chosen export folder or a linked source."
                jobs.append(row)
        return {"jobs": jobs}

    def _batch_section(self, body):
        revision = body.get("sectionRevision")
        if type(revision) is not int or revision < 1:
            raise ValueError("Send the saved song section’s revision.")
        section = self._section(body.get("sectionId"))
        _check_section_revision(revision, section["revision"])
        return section

    def _read_batch_draft(self, section):
        with self._connect() as conn:
            return read_batch_draft(conn, self.data_dir.parent, section["id"], section["revision"])

    def batch_draft(self, body):
        return public_batch_draft(*self._read_batch_draft(self._batch_section(body)))

    def save_batch_draft(self, body):
        section = self._batch_section(body)
        revision, previous = self._read_batch_draft(section)
        expected = body.get("revision")
        write_id = _draft_write_id(body)
        if repeated_write(revision, previous, expected, write_id):
            return public_batch_draft(revision, previous)
        expect_revision(expected, revision)
        draft = batch_fields(body.get("draft"))
        if draft["position"] > section["duration"]:
            raise ValueError("Keep the batch playhead inside the saved song section.")
        previous_rows = {row["id"]: row for row in previous["rows"]} if previous else {}
        for row in draft["rows"]:
            settings = _settings(row["settings"], {})
            for name in ("position", "lyricBox", "every", "cutRhythm"):
                settings[name] = section["settings"][name]
            row["settings"] = settings
            prior = previous_rows.get(row["id"], {}).get("plan")
            if "plan" not in row:
                row["plan"] = prior
            elif row["plan"] is not None:
                _, row["plan"] = self._draft_plan(row["plan"], prior, section["fingerprint"], section=section)
            limit = len(row["plan"]["cuts"]) if row["plan"] is not None else 0
            if row["selected"] >= max(1, limit) or any(index >= limit for index in row["locked"]):
                raise ValueError("Keep selected and locked shots inside the draft’s cut plan.")
        draft["writeId"] = write_id
        with self._connect() as conn:
            return public_batch_draft(*write_batch_draft(
                conn, self.data_dir.parent, section["id"], section["revision"], revision, draft,
            ))

    def resume_batch_draft(self, body):
        section = self._batch_section(body)
        revision, draft = self._read_batch_draft(section)
        expect_revision(body.get("revision"), revision)
        row = next((row for row in draft["rows"] if row["id"] == body.get("rowId")), None) if draft else None
        if row is None or row["plan"] is None:
            raise ValueError("This batch draft has no cut plan to reopen.")
        song = self._completed_song(body.get("songId"))
        if song.sources["fingerprint"] != section["fingerprint"]:
            raise ValueError("Choose the original recording for this batch.")
        request = {"draftPlan": row["plan"], "audioSource": song.sources, "settings": row["settings"], "section": section}
        if "footage" in body:
            request["replacementFootage"] = draft_paths(body["footage"])
        return self._enqueue("analyze", request)

    def templates(self):
        with self._connect() as conn:
            rows = conn.execute("SELECT id, name, settings FROM templates ORDER BY name COLLATE NOCASE, id")
            return [{"id": identifier, "name": name, "settings": _template_settings({}, json.loads(settings))}
                    for identifier, name, settings in rows]

    def save_template(self, body):
        name = body.get("name", "")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 120:
            raise ValueError("Give the template a name between 1 and 120 characters.")
        identifier = body.get("id")
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if identifier is None:
                values = _template_settings(body.get("settings", {}), _settings_base(body))
                conn.execute("INSERT INTO templates VALUES (?, ?, ?)", (uuid4().hex, name.strip(), json.dumps(values)))
            else:
                if not isinstance(identifier, str):
                    raise ValueError("Choose a saved template to update.")
                existing = conn.execute("SELECT settings FROM templates WHERE id = ?", (identifier,)).fetchone()
                if existing is None:
                    raise ValueError("That template no longer exists.")
                values = _template_settings(body.get("settings", {}), _settings_base(body, json.loads(existing[0])))
                conn.execute("UPDATE templates SET name = ?, settings = ? WHERE id = ?",
                             (name.strip(), json.dumps(values), identifier))
        return {"templates": self.templates()}

    def video_looks(self):
        with self._connect() as conn:
            rows = conn.execute("SELECT id, name, look FROM video_looks ORDER BY name_key")
            return [{"id": identifier, "name": name, "look": footage_look(json.loads(look))}
                    for identifier, name, look in rows]

    def save_video_look(self, body):
        name = body.get("name")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120 or "\x00" in name:
            raise ValueError("Give the video look a name between 1 and 120 characters.")
        name = name.strip()
        look = footage_look(body.get("look"))
        with self._connect() as conn, conn:
            conn.execute("""
                INSERT INTO video_looks (id, name, name_key, look) VALUES (?, ?, ?, ?)
                ON CONFLICT(name_key) DO UPDATE SET name = excluded.name, look = excluded.look
            """, (uuid4().hex, name, name.casefold(), json.dumps(look)))
        return {"videoLooks": self.video_looks()}

    def sections(self):
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT id, name, audio_path, start, duration, settings, revision FROM song_sections
                WHERE archived = 0
                ORDER BY name COLLATE NOCASE, id
            """)
            return [self._section_summary(row) for row in rows]

    def _project_sections(self, conn, active, versions):
        references = {snapshot["section"]["id"]: snapshot["section"]["revision"]
                      for snapshot in [*inactive_drafts(versions), active] if snapshot and snapshot["section"]}
        identifiers = dict.fromkeys([*references, *versions.get("retainedSections", [])])
        sections = []
        for identifier in identifiers:
            row = conn.execute("""
                SELECT id, name, audio_path, start, duration, settings, revision, archived
                FROM song_sections WHERE id = ?
            """, (identifier,)).fetchone()
            if row is not None and (references[identifier] == row[6] if identifier in references else not row[7]):
                sections.append(self._section_summary(row[:-1]))
        return sorted(sections, key=lambda section: (section["name"].casefold(), section["id"]))

    def activate_section(self, body):
        identifier = body.get("id")
        if identifier is not None and (not isinstance(identifier, str) or not identifier):
            raise ValueError("Choose a saved song section.")
        root = self.data_dir.parent
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            revision, outgoing = read_draft(conn, root)
            expect_revision(body.get("revision"), revision)
            previous = outgoing["section"] if outgoing else None
            section = None
            if identifier is not None:
                section = self._section_record(conn, identifier, include_archived=True)
                if section is None:
                    raise ValueError("That saved song section is unavailable.")
                _check_section_revision(body.get("sectionRevision"), section["revision"])
            target = {"id": identifier, "revision": section["revision"]} if section else None
            if target == previous:
                return {"restored": False, "revision": revision}

            versions = read_versions(conn, root)
            outgoing, _ = reconcile_section_drafts(outgoing, versions)
            same_section = previous is not None and previous["id"] == identifier
            incoming = swap_section_draft(versions, identifier, None if same_section else outgoing)
            if same_section:
                incoming = outgoing
            if incoming is None:
                if section is None:
                    incoming = outgoing
                else:
                    shared = project_section_drafts(outgoing, versions, section["fingerprint"]).get(identifier)
                    if section["archived"] and shared is None:
                        raise ValueError("That archived section has no timeline in the current version.")
                    incoming = self._initial_section_draft(section, outgoing, shared)
            if section and incoming["audioFingerprint"] != section["fingerprint"]:
                raise ValueError("The section timeline belongs to a different soundtrack.")
            updated = self._bind_section(incoming, target)
            saved_revision, _ = store_draft(conn, root, revision, updated)
            store_versions(conn, root, versions)
        return {"restored": True, "revision": saved_revision}

    @staticmethod
    def _initial_section_draft(section, previous, shared=None):
        start = section["start"]
        end = start + section["duration"]
        words = [{**word, "start": start + word["start"], "end": start + word["end"]}
                 for word in section["words"]]
        existing = previous or {}
        same_recording = existing.get("audioFingerprint") == section["fingerprint"]
        retained = {key: existing[key] for key in ("vocal", "lyricsMode", "lyricsScope", "lyricsText")
                    if same_recording and key in existing}
        audio = (existing.get("audio") if same_recording else (shared or {}).get("audio")) or section["audioPath"]
        draft = editor_fields({
            **retained, "audio": audio, "footage": existing.get("footage", []),
            "range": {"start": start, "end": end, "inPlaced": True, "outPlaced": True},
            "playhead": start, "lyrics": without_word_overrides(words), "lyricsCurrent": True,
            "lyricsCoverage": {"start": start, "end": end},
        })
        if shared is not None:
            draft.update(range=shared["range"], playhead=shared["range"]["start"],
                         lyrics=without_word_overrides(shared["lyrics"]), lyricsCurrent=shared["lyricsCurrent"],
                         lyricsCoverage=shared["lyricsCoverage"])
        return {**draft, "audioFingerprint": section["fingerprint"], "settings": section["settings"], "plan": None}

    @staticmethod
    def _bind_section(draft, target):
        plan = draft["plan"]
        if plan is not None and (plan.get("sectionId"), plan.get("sectionRevision")) != (
            (target["id"], target["revision"]) if target else (None, None)
        ):
            plan = {**plan, "sectionId": None, "sectionRevision": None}
        return {**draft, "section": target, "plan": plan, "writeId": None}

    @staticmethod
    def _section_summary(row):
        identifier, name, audio_path, start, duration, settings, revision = row
        return {"id": identifier, "name": name, "audioPath": audio_path, "start": start,
                "duration": duration, "settings": _settings({}, json.loads(settings)), "revision": revision}

    def delete_section(self, body):
        identifier, revision = body.get("id"), body.get("revision")
        if not isinstance(identifier, str) or not identifier:
            raise ValueError("Choose a saved song section.")
        if type(revision) is not int or revision < 1:
            raise ValueError("The saved section revision must be a positive whole number.")
        if "draftRevision" in body:
            return self._delete_project_section(identifier, revision, body["draftRevision"])
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT revision FROM song_sections WHERE id = ?", (identifier,)).fetchone()
            if row is None:
                raise ValueError("That saved song section is unavailable.")
            _check_section_revision(revision, row[0])
            # Named projects and batch drafts can still refer to this exact approved timing.
            conn.execute("UPDATE song_sections SET archived = 1 WHERE id = ? AND archived = 0", (identifier,))
        return {"sections": self.sections()}

    def _delete_project_section(self, identifier, section_revision, draft_revision):
        root = self.data_dir.parent
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            revision, active = read_draft(conn, root)
            expect_revision(draft_revision, revision)
            versions = read_versions(conn, root)
            section = next((section for section in self._project_sections(conn, active, versions)
                            if section["id"] == identifier), None)
            if active is None or section is None:
                raise ValueError("That song section does not belong to this project.")
            _check_section_revision(section_revision, section["revision"])
            active = remove_section_drafts(versions, active, identifier)
            saved_revision, _ = store_draft(conn, root, revision, {**active, "writeId": None})
            store_versions(conn, root, versions)
        return {"draftRevision": saved_revision}

    def rename_section(self, body):
        identifier, revision = body.get("id"), body.get("revision")
        if not isinstance(identifier, str) or not identifier:
            raise ValueError("Choose a saved song section.")
        if type(revision) is not int or revision < 1:
            raise ValueError("The saved section revision must be a positive whole number.")
        previous_name = _section_name(body.get("previousName"))
        name = _section_name(body.get("name"))
        editor = "draftRevision" in body
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if editor:
                root = self.data_dir.parent
                current, active = read_draft(conn, root)
                expect_revision(body["draftRevision"], current)
                versions = read_versions(conn, root)
                if not any(section["id"] == identifier for section in self._project_sections(conn, active, versions)):
                    raise ValueError("That song section does not belong to this project.")
            row = conn.execute(
                "SELECT name, revision FROM song_sections WHERE id = ? AND (archived = 0 OR ?)",
                (identifier, editor),
            ).fetchone()
            if row is None:
                raise ValueError("That saved song section is unavailable.")
            current_name, current_revision = row
            _check_section_revision(revision, current_revision)
            if name != current_name:
                if previous_name != current_name:
                    raise _SectionConflict("The saved song section was renamed. Reopen it to use the current name.")
                # Timing revisions identify the cut grid, lyrics, and style used by drafts.
                conn.execute("UPDATE song_sections SET name = ? WHERE id = ?", (name, identifier))
            if editor:
                return {"sections": self._project_sections(conn, active, versions)}
        return {"sections": self.sections()}

    def _section(self, identifier):
        if not isinstance(identifier, str):
            raise ValueError("Choose a saved song section.")
        with self._connect() as conn:
            section = self._section_record(conn, identifier)
        if section is None:
            raise ValueError("That saved song section is unavailable.")
        return {**section, "lines": _approved_lines(section["words"])}

    @staticmethod
    def _section_record(conn, identifier, *, include_archived=False):
        row = conn.execute("""
            SELECT id, name, audio_path, fingerprint, start, duration, settings, beats, words, cuts, revision, archived
            FROM song_sections WHERE id = ?
        """, (identifier,)).fetchone()
        if row is None:
            return None
        identifier, name, audio_path, fingerprint, start, duration, settings, beats, words, cuts, revision, archived = row
        result = {"id": identifier, "name": name, "audioPath": audio_path, "fingerprint": fingerprint,
                  "start": start, "duration": duration, "settings": _settings({}, json.loads(settings)),
                  "beats": json.loads(beats), "words": json.loads(words), "cuts": json.loads(cuts),
                  "revision": revision}
        if include_archived:
            result["archived"] = bool(archived)
        return result

    def _preserve_previous_section(self, conn, identifier, revision, versions, *, rebind_drafts):
        root = self.data_dir.parent
        previous = {"id": identifier, "revision": revision}
        drafts = [draft for draft in inactive_drafts(versions) if draft["section"] == previous]
        if not drafts and not rebind_drafts:
            return False
        _, board = read_batch_snapshot(conn, root, identifier, revision)
        if rebind_drafts and board is None:
            return False
        section = self._section_record(conn, identifier)
        preserved = self._restore_project_section(conn, root, {
            "section": {**section, "id": uuid4().hex}, "draft": board, "archived": True,
        })
        if rebind_drafts:
            # Keep the old approved grid for legacy batch data without separating live draft sections.
            versions.setdefault("retainedSections", []).append(preserved["id"])
            return True
        for draft in drafts:
            draft["section"] = preserved
            plan = draft["plan"]
            if plan is not None and (plan["sectionId"], plan["sectionRevision"]) == (identifier, revision):
                plan.update(sectionId=preserved["id"], sectionRevision=preserved["revision"])
        return True

    def _completed_analysis(self, identifier):
        with self._lock:
            job = self._jobs.get(identifier) if isinstance(identifier, str) else None
            if job is None or job.operation != "analyze" or job.status != "done":
                raise ValueError("Analyze the soundtrack and footage first.")
            return job

    def _completed_clip_source(self, identifier):
        if isinstance(identifier, str):
            with self._lock:
                timeline = self._batch_sources.get(identifier)
            if timeline is not None:
                return timeline
        return self._completed_analysis(identifier)

    def _section_excerpt(self, body, analysis):
        if "songId" not in body:
            result = analysis.result
            return analysis.sources, result["start"], result["duration"], result["beats"], analysis.sources.get("rhythm")

        song = self._completed_song(body["songId"])
        source = song.sources
        start = _time(body.get("start"), "In")
        duration = _time(body.get("duration"), "excerpt length", positive=True)
        length = source["sourceDuration"]
        if duration < min(1, length) - 1e-6 or duration > 120 + 1e-6 or start + duration > length + 1e-6:
            raise ValueError("Keep In and Out inside the soundtrack and choose an excerpt of up to 120 seconds.")
        try:
            current = _media_signature(Path(source["audio"])) == tuple(source["audioSignature"])
        except OSError:
            current = False
        if not current:
            raise ValueError("The recording changed or moved. Open the original soundtrack again before saving.")
        if analysis is not None:
            if analysis.sources["fingerprint"] != source["fingerprint"]:
                raise ValueError("These cuts belong to a different recording.")
            result = analysis.result
            if abs(start - result["start"]) < 1e-6 and abs(duration - result["duration"]) < 1e-6:
                return source, start, duration, result["beats"], analysis.sources.get("rhythm")
        beats = [beat - start for beat in song.result["beats"] if start < beat < start + duration]
        from .analysis import slice_rhythm

        rhythm = slice_rhythm(source["rhythm"], start, duration) if "rhythm" in source else None
        return source, start, duration, beats, rhythm

    def save_section(self, body):
        from .render import FPS, _frame_count, assign_auto_lyric_lines, beat_cut_starts

        name = _section_name(body.get("name"))
        legacy = "songId" not in body
        analysis = self._completed_analysis(body.get("analysisId")) if legacy or "analysisId" in body else None
        source, start, duration, beats, rhythm = self._section_excerpt(body, analysis)
        cuts = None
        if analysis is not None:
            cuts = [{"start": row["start"], "end": row["end"]} for row in
                    _timeline_cuts(body.get("cuts"), duration, analysis.sources["footage"])]
        elif "cuts" in body:
            raise ValueError("Prepare footage to save manually edited cuts.")
        identifier = body.get("id")
        fingerprint = source["fingerprint"]
        bound_revision = None
        root = self.data_dir.parent
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            editor = None
            if "draftRevision" in body:
                current, editor = read_draft(conn, root)
                expect_revision(body["draftRevision"], current)
                bounds = editor["range"] if editor else None
                if (not bounds or not bounds["inPlaced"] or not bounds["outPlaced"]
                        or editor["audioFingerprint"] != fingerprint
                        or abs(bounds["start"] - start) > 1e-6 or abs(bounds["end"] - start - duration) > 1e-6):
                    raise DraftConflict("The working timeline changed. Check In and Out and save the section again.")
            existing = None
            range_changed = False
            if identifier is not None:
                if not isinstance(identifier, str):
                    raise ValueError("Choose a saved song section to update.")
                if editor and (editor["section"] is None or editor["section"]["id"] != identifier):
                    raise DraftConflict("Open the song section before saving its current edit.")
                existing = conn.execute(
                    "SELECT fingerprint, start, duration, revision, settings, beats, cuts FROM song_sections "
                    "WHERE id = ? AND (archived = 0 OR ?)",
                    (identifier, editor is not None),
                ).fetchone()
                if existing is None:
                    raise ValueError("That saved song section is unavailable.")
                old_fingerprint, old_start, old_duration, old_revision, old_settings, old_beats, old_cuts = existing
                if old_fingerprint != fingerprint:
                    raise ValueError("This recording belongs in a new song section.")
                range_changed = (abs(start - old_start) > 1e-6 or abs(duration - old_duration) > 1e-6
                                 or _frame_count(duration) != _frame_count(old_duration))
                revision = body.get("revision")
                if range_changed and revision is None:
                    raise ValueError("Send the saved song section’s revision to update In and Out.")
                _check_section_revision(revision, old_revision)
                if not range_changed:
                    start, duration = old_start, old_duration
            inherited = analysis.request["settings"] if analysis is not None else None
            if existing is not None and analysis is None:
                inherited = json.loads(old_settings)
            settings = _settings(body.get("settings", {}), _settings_base(body, inherited))
            words = assign_auto_lyric_lines(_timed_words(body.get("words"), duration), duration, settings)
            if cuts is None and existing is not None and not range_changed:
                # Updating timing or style without footage must keep the already approved grid.
                beats, cuts = json.loads(old_beats), json.loads(old_cuts)
            elif cuts is None:
                final_frame = _frame_count(duration)
                if existing is None:
                    starts = beat_cut_starts(duration, beats, settings["every"],
                                             cut_rhythm=settings["cutRhythm"], rhythm=rhythm)
                else:
                    # Keep approved cuts at their soundtrack positions and extend the outer shots to the new range.
                    shift = _frame_count(start - old_start)
                    boundaries = (_frame_count(cut["start"]) - shift for cut in json.loads(old_cuts)[1:])
                    starts = [0.0, *(frame / FPS for frame in boundaries if 0 < frame < final_frame)]
                ends = [*starts[1:], final_frame / FPS]
                cuts = [{"start": first, "end": last} for first, last in zip(starts, ends)]
            values = (name, source["audio"], json.dumps(settings), json.dumps(beats),
                      json.dumps(words), json.dumps(cuts))
            versions = None
            versions_changed = False
            rebind_drafts = False
            if existing is None:
                identifier = uuid4().hex
                conn.execute("""
                    INSERT INTO song_sections (id, fingerprint, start, duration, name, audio_path, settings, beats, words, cuts)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (identifier, fingerprint, start, duration, *values))
            else:
                rebind_drafts = bool(editor and editor["section"] == {"id": identifier, "revision": old_revision})
                versions = read_versions(conn, root)
                versions_changed = self._preserve_previous_section(conn, identifier, old_revision, versions,
                                                                   rebind_drafts=rebind_drafts)
                conn.execute("""
                    UPDATE song_sections SET start = ?, duration = ?, name = ?, audio_path = ?, settings = ?,
                        beats = ?, words = ?, cuts = ?, revision = revision + 1
                    WHERE id = ?
                """, (start, duration, *values, identifier))
            if "draftRevision" in body:
                previous = editor["section"]
                if previous is not None and previous["id"] != identifier:
                    if versions is None:
                        versions = read_versions(conn, root)
                    swap_section_draft(versions, identifier, editor)
                    versions_changed = True
                target = {"id": identifier, "revision": 1 if existing is None else old_revision + 1}
                if rebind_drafts and share_section_updates(versions, editor, {}, revision=target["revision"]):
                    versions_changed = True
                draft = self._bind_section({**editor, "lyricsCurrent": True}, target)
                bound_revision, _ = store_draft(conn, root, current, draft)
            if versions_changed:
                store_versions(conn, root, versions)
            if bound_revision is not None:
                if versions is None:
                    versions = read_versions(conn, root)
                return {"id": identifier, "sections": self._project_sections(conn, draft, versions),
                        "draftRevision": bound_revision}
        return {"id": identifier, "sections": self.sections()}

    def _relink_section(self, section, sources):
        audio_path = sources["audio"]
        if audio_path == section["audioPath"] or sources["fingerprint"] != section["fingerprint"]:
            return
        with self._connect() as conn, conn:
            conn.execute("""
                UPDATE song_sections SET audio_path = ?
                WHERE id = ? AND audio_path = ? AND fingerprint = ? AND revision = ?
            """, (audio_path, section["id"], section["audioPath"], section["fingerprint"], section["revision"]))

    def load_song(self, body):
        audio = body.get("audio")
        if not isinstance(audio, str) or not audio.strip():
            raise ValueError("Choose a soundtrack or enter its full local path.")
        request = {"audio": audio.strip()}
        section = None
        if "draftRevision" in body:
            with self._connect() as conn, conn:
                conn.execute("BEGIN")
                revision, draft = read_draft(conn, self.data_dir.parent)
                expect_revision(body["draftRevision"], revision)
                if draft is None:
                    raise ValueError("There is no saved draft to verify.")
                if (association := draft["section"]) is not None:
                    record = self._section_record(conn, association["id"], include_archived=True)
                    if record is not None and record["revision"] == association["revision"]:
                        section = record
            request["expectedFingerprint"] = draft["audioFingerprint"]
            request["draftRecording"] = True
        elif body.get("sectionId") is not None:
            section = self._section(body["sectionId"])
            _check_section_revision(body.get("sectionRevision"), section["revision"])
            request["expectedFingerprint"] = section["fingerprint"]
        if section is not None:
            request["section"] = {key: section[key] for key in ("id", "revision", "audioPath", "fingerprint")}
        return self._enqueue("song", request)

    def analyze(self, body):
        audio = body.get("audio")
        lyrics_only = body.get("lyricsOnly", False)
        if type(lyrics_only) is not bool:
            raise ValueError("Choose whether to analyze lyric timing only.")
        manual_video = body.get("manualVideo", False)
        if type(manual_video) is not bool or (manual_video and lyrics_only):
            raise ValueError("Choose manual video editing or lyric analysis.")
        regenerate_from = body.get("regenerateFrom")
        if regenerate_from is not None and (
            not isinstance(regenerate_from, dict) or lyrics_only or manual_video or body.get("sectionId") is not None
        ):
            raise ValueError("Select the existing video cut to regenerate it.")
        footage = body.get("footage", [])
        if (not isinstance(footage, list) or (not lyrics_only and not manual_video and not footage)
                or any(not isinstance(path, str) or not path.strip() for path in footage)):
            raise ValueError("Add at least one footage file or folder.")
        footage = [] if lyrics_only else [path.strip() for path in footage]
        if body.get("sectionId") is not None:
            section = self._section(body["sectionId"])
            _check_section_revision(body.get("sectionRevision"), section["revision"])
            if audio is not None and not isinstance(audio, str):
                raise ValueError("Enter the full local path of the recording to relink it.")
            settings = _settings(body.get("settings", {}), section["settings"])
            settings["position"] = section["settings"]["position"]
            settings["lyricBox"] = section["settings"]["lyricBox"]
            settings["every"] = section["settings"]["every"]
            settings["cutRhythm"] = section["settings"]["cutRhythm"]
            if manual_video:
                settings["captions"] = "off"
            return self._enqueue("analyze", {
                "audio": (audio or "").strip() or section["audioPath"], "footage": footage,
                "start": section["start"], "duration": section["duration"], "settings": settings, "section": section,
                "lyricsOnly": lyrics_only, "manualVideo": manual_video,
            })
        if not isinstance(audio, str) or not audio.strip():
            raise ValueError("Choose a soundtrack or enter its full local path.")
        if manual_video and ("start" not in body or "duration" not in body):
            raise ValueError("Place In and Out to start a manual timeline.")
        start = _time(body.get("start", 0), "excerpt start")
        duration = _time(body.get("duration", 15), "excerpt length", positive=True)
        settings = _settings(body.get("settings", {}))
        if manual_video:
            settings["captions"] = "off"
        previous_cuts = None
        if regenerate_from is not None:
            previous = self._completed_analysis(regenerate_from.get("id"))
            previous_cuts = _timeline_cuts(
                regenerate_from.get("cuts", previous.result["cuts"]),
                duration if "cuts" in regenerate_from else previous.result["duration"],
                previous.sources["footage"],
            )
            settings["seed"] = uuid4().int
        lyrics_mode = "auto" if manual_video else body.get("lyricsMode", "auto")
        if lyrics_mode not in ("auto", "paste"):
            raise ValueError("Choose Auto or Paste for lyric timing.")
        lyrics_text = body.get("lyricsText")
        if lyrics_mode == "paste" and (not isinstance(lyrics_text, str) or not lyrics_text.strip()):
            raise ValueError("Paste the lyrics for the selected excerpt before running alignment.")
        lyrics_scope = body.get("lyricsScope", "song") if lyrics_mode == "paste" else "song"
        if lyrics_scope not in ("song", "excerpt"):
            raise ValueError("Choose whether the pasted lyrics cover the entire song or this excerpt.")
        needs_lyrics = lyrics_mode == "paste" or settings["captions"] != "off"
        vocal_audio = body.get("vocalAudio") if needs_lyrics else None
        if vocal_audio is not None and (not isinstance(vocal_audio, str) or not vocal_audio.strip()):
            raise ValueError("Give the separate vocal stem as a full local file path.")
        if needs_lyrics and not model_ready(self.model_dir):
            raise ValueError("Choose Generate lyrics to install the local lyric generator.")
        rhythm_source = None
        if not lyrics_only and (manual_video or settings["cutRhythm"] == "adaptive") and "songId" in body:
            song = self._completed_song(body["songId"])
            if "rhythm" in song.sources:
                rhythm_source = {key: song.sources[key] for key in ("fingerprint", "rhythm")}
        return self._enqueue("analyze", {
            "audio": audio.strip(), "footage": footage,
            "start": start, "duration": duration,
            "settings": settings, "model_dir": str(self.model_dir),
            "lyricsMode": lyrics_mode, "lyricsText": lyrics_text if lyrics_mode == "paste" else None,
            "lyricsScope": lyrics_scope,
            "lyricsOnly": lyrics_only,
            "manualVideo": manual_video,
            "vocalAudio": vocal_audio.strip() if vocal_audio is not None else None,
            "rhythmSource": rhythm_source,
            "previousCuts": previous_cuts,
        })

    def register_export_destination(self, path: Path):
        destination = ExportDestination.capture(path)
        with self._lock:
            if self._closed:
                raise ValueError("The application is closing.")
            token = uuid4().hex
            self._export_destinations[token] = destination
            return token

    def _export_destination(self, token):
        # Call under the session lock.
        selected = self._export_destinations.get(token) if isinstance(token, str) else None
        if selected is None:
            raise ValueError("Choose the MP4 export location again.")
        return selected

    def render(self, body):
        from .render import _excerpt_frames

        preview_captions = _export_preview_captions(body)
        analysis = self._completed_analysis(body.get("id"))
        source = analysis.sources
        result = analysis.result
        start, requested_duration = result["start"], result["duration"]
        duration = requested_duration
        if "start" in body or "duration" in body:
            if "start" not in body or "duration" not in body:
                raise ValueError("Send both the excerpt start and length to change the render range.")
            start = _time(body["start"], "excerpt start")
            requested_duration = _time(body["duration"], "excerpt length", positive=True)
            if (start, requested_duration) != (result["start"], result["duration"]) and (
                "words" not in body or "cuts" not in body
            ):
                raise ValueError("Send the edited cuts and words for the selected excerpt.")
            available = source["sourceDuration"] - start
            if available <= 0:
                raise ValueError("The excerpt start must be before the end of the soundtrack.")
            duration = min(requested_duration, available)
            _excerpt_frames(duration)
        trim_to = duration if duration < requested_duration else None
        settings = _settings(body.get("settings", {}), _settings_base(body, analysis.request["settings"]))
        preview_only = body.get("previewOnly", False)
        if type(preview_only) is not bool:
            raise ValueError("Choose whether to render a preview or an export.")
        words = _timed_words(body.get("words", result["words"]), requested_duration)
        if trim_to is not None:
            words = [{**word, "end": min(word["end"], duration)} for word in words if word["start"] < duration]
        cuts = _timeline_cuts(body.get("cuts", result["cuts"]), requested_duration, source["footage"], trim_to=trim_to)
        signatures = {source["footage"][key]: value for key, value in source.get("footageSignatures", {}).items()}
        request = {
            "audio": source["audio"], "fingerprint": source["fingerprint"], "audioSignature": source["audioSignature"],
            "start": start, "duration": duration, "cuts": cuts, "words": words, "settings": settings,
            "footageSignatures": {cut["file"]: signatures[cut["file"]] for cut in cuts
                                  if cut["file"] is not None and cut["file"] in signatures},
            "previewOnly": preview_only,
        }
        if "destination" not in body:
            return self._enqueue("render", request, preview_captions=preview_captions and not preview_only)
        if preview_only:
            raise ValueError("An MP4 export location can only be used for a finished video.")
        token = body["destination"]
        with self._lock:
            destination = self._export_destination(token)
        destination.protect_sources((source["audio"], *source["footage"].values()))
        return self._enqueue("render", request, export_token=token, preview_captions=preview_captions)

    def prepare_video_clipboard(self, body):
        from .render import _excerpt_frames

        files = body.get("files")
        if not isinstance(files, list) or not files or any(not isinstance(file, str) or not file for file in files):
            raise ValueError("Copy one or more clips before pasting video.")
        stored = self._completed_analysis(body.get("fromAnalysisId"))
        song = self._completed_song(body.get("songId"))
        destination_id = body.get("analysisId")
        destination = self._completed_analysis(destination_id) if destination_id is not None else None
        start = _time(body.get("start"), "the destination In point")
        duration = _time(body.get("duration"), "the destination excerpt length", positive=True)
        available = song.sources["sourceDuration"] - start
        if duration > 120 + 1e-6 or duration > available + 1e-6 or available <= 0:
            raise ValueError("Keep the pasted clips inside the destination In and Out points.")
        duration = min(duration, available)
        frames = _excerpt_frames(duration)
        footage_paths = draft_paths(body.get("footage", []))
        settings = _settings(body.get("settings", {}), _settings_base(body, destination.request.get("settings")
                                                                    if destination is not None else None))

        # Catalog appends publish replacement dictionaries under the session lock.
        with self._lock:
            source, copied_result = stored.sources, stored.result
            existing = destination.sources if destination is not None else {}
            result = destination.result if destination is not None else None
        if destination is not None and existing["fingerprint"] != song.sources["fingerprint"]:
            raise ValueError("The destination timeline belongs to a different soundtrack.")
        paths = dict(existing.get("footage", {}))
        signatures = dict(existing.get("footageSignatures", {}))
        fingerprints = dict(existing.get("footageFingerprints", {}))
        footage = list(result["footage"]) if result is not None else []
        by_path = {Path(path): identifier for identifier, path in paths.items()}
        copied = {row["id"]: row for row in copied_result["footage"]}
        copied_paths = source["footage"]
        copied_signatures = source.get("footageSignatures", {})
        copied_fingerprints = source.get("footageFingerprints", {})
        file_map, imported, checked = {}, [], {}
        for file in dict.fromkeys(files):
            if file not in copied or file not in copied_paths or file not in copied_signatures:
                raise ValueError("A copied clip is unavailable. Copy the clips again.")
            path, signature = copied_paths[file], tuple(copied_signatures[file])
            identifier = by_path.get(Path(path))
            if identifier is None:
                identifier = uuid4().hex
                by_path[Path(path)] = identifier
                paths[identifier] = path
                signatures[identifier] = signature
                footage.append({**copied[file], "id": identifier})
                imported.append(path)
            elif tuple(signatures[identifier]) != signature:
                raise ValueError(f"'{Path(path).name}' changed since it was linked to the destination timeline.")
            if file in copied_fingerprints:
                fingerprints.setdefault(identifier, copied_fingerprints[file])
            checked[path] = signature
            file_map[file] = identifier

        require_footage_signatures(checked, changed="The copied clip '{name}' moved or changed. Relink it and copy it again.")
        audio = song.sources["audio"]
        require_footage_signatures({audio: song.sources["audioSignature"]},
                                   changed="The soundtrack '{name}' moved or changed. Load it again before pasting.")
        if result is None:
            waveform = song.result["waveform"]
            scale = len(waveform) / song.sources["sourceDuration"]
            result = {
                "audio": song.result["audio"], "start": start, "duration": duration, "cutStart": start,
                "sectionId": None, "sectionRevision": None,
                "cuts": [{"file": None, "source_start": 0, "start": 0, "end": frames / FPS}],
                "beats": [beat - start for beat in song.result["beats"] if start <= beat < start + duration],
                "waveform": waveform[math.floor(start * scale):math.ceil((start + duration) * scale)],
                "words": [], "lines": [], "warnings": [],
            }
        sources = {**song.sources, "footage": paths, "footageSignatures": signatures,
                   "footageFingerprints": fingerprints}
        identifier = uuid4().hex
        with self._lock:
            if self._closed:
                raise ValueError("The application is closing.")
            prepared = {**result, "footage": self._footage_thumbnails(footage, sources), "fileMap": file_map,
                        "restoredFootage": list(dict.fromkeys([*footage_paths, *imported]))}
            self._jobs[identifier] = _Job(identifier, "analyze", {"settings": settings}, status="done", stage="Complete",
                                          result=prepared, sources=sources)
        return {"id": identifier}

    def footage_bin(self, body):
        paths = list(dict.fromkeys(path.strip() for path in draft_paths(body.get("footage"))))
        if len(paths) > MAX_BIN_ROOTS:
            raise ValueError(f"Choose up to {MAX_BIN_ROOTS} footage files or folders at a time.")
        identifier = body.get("analysisId")
        if identifier is not None and not self._completed_analysis(identifier).result.get("cuts"):
            raise ValueError("Choose an existing video cut before adding sources to it.")
        with self._lock:
            known = {row["source"]: {"signature": row["sourceSignature"], "duration": row["sourceDuration"]}
                     for row in self._thumbnails.values()}
        return self._enqueue("footage-bin", {"footage": paths, "knownFootage": known, "analysisId": identifier})

    def _thumbnail_url(self, source, signature, duration, *, source_time=None):
        # Call under the session lock. Identifiers are stable for an exact source version, across analyses.
        key = Path(source), tuple(signature), source_time
        identifier = self._thumbnail_ids.get(key)
        if identifier is None:
            identifier = uuid4().hex
            self._thumbnail_ids[key] = identifier
            self._thumbnails[identifier] = {"source": source, "sourceSignature": signature, "sourceDuration": duration}
            if source_time is not None:
                self._thumbnails[identifier]["sourceTime"] = source_time
        return f"/thumbnail/{identifier}"

    def _footage_thumbnails(self, footage, sources):
        paths, signatures = sources["footage"], sources.get("footageSignatures", {})
        return [
            {**row, "thumbnailUrl": self._thumbnail_url(paths[row["id"]], signatures[row["id"]], row["duration"])}
            if row["id"] in signatures else row
            for row in footage
        ]

    def _finish_footage_bin(self, job, result):
        # The worker discovers media independently. Merge at publication to include any other
        # append that finished while it ran, and keep the approved plan and its existing IDs.
        analysis = self._jobs.get(job.request["analysisId"])
        existing_sources = analysis.sources if analysis else {}
        paths = dict(existing_sources.get("footage", {}))
        signatures = dict(existing_sources.get("footageSignatures", {}))
        existing_paths = {Path(path): identifier for identifier, path in paths.items()}
        footage = list(analysis.result["footage"]) if analysis else []
        added = 0
        for row in result["footage"]:
            path, signature, duration = row["path"], row["signature"], row["duration"]
            existing_id = existing_paths.get(Path(path))
            if existing_id is not None:
                if tuple(signatures.get(existing_id, ())) != tuple(signature):
                    result["warnings"].append(f"{row['name']} changed after the cut was prepared. Regenerate video to use the changed clip.")
                continue
            thumbnail = self._thumbnail_url(path, signature, duration)
            identifier = thumbnail.rsplit("/", 1)[-1]
            paths[identifier] = path
            signatures[identifier] = signature
            footage.append({"id": identifier, "name": row["name"], "duration": duration, "thumbnailUrl": thumbnail})
            added += 1
        if analysis is not None:
            analysis.sources = {**existing_sources, "footage": paths, "footageSignatures": signatures}
            analysis.result = {**analysis.result, "footage": footage}
        return {**result, "footage": footage, "added": added}

    def open_preview_scope(self):
        with self._lock:
            if self._closed:
                raise ValueError("The application is closing.")
            identifier = uuid4().hex
            self._preview_scopes[identifier] = set()
            return identifier

    def _preview_scope_open(self, identifier):
        return identifier is None or (isinstance(identifier, str) and identifier in self._preview_scopes)

    def _add_preview_consumer(self, job, scope):
        if job.status in {"queued", "running"}:
            job.preview_consumers.add(scope)
            if scope is not None:
                self._preview_scopes[scope].add(job.identifier)

    def _forget_preview_consumers(self, job):
        if self._jobs.get(job.identifier) is job:
            for scope in job.preview_consumers:
                if scope is not None and scope in self._preview_scopes:
                    self._preview_scopes[scope].discard(job.identifier)
        job.preview_consumers.clear()

    @staticmethod
    def _stop_workers(workers):
        for worker in workers:
            try:
                worker.close()
            except OSError as error:
                print(f"Could not stop a media worker: {error}", file=sys.stderr)

    def cancel_preview_scope(self, body):
        scope = body.get("id")
        if not isinstance(scope, str) or re.fullmatch(r"[0-9a-f]{32}", scope) is None:
            raise ValueError("Choose an open preview session.")
        workers = []
        with self._lock:
            jobs = self._preview_scopes.pop(scope, None)
            if jobs is None:
                return {"cancelled": False}
            for identifier in jobs:
                job = self._jobs.get(identifier)
                if (job is None or scope not in job.preview_consumers
                        or job.status not in {"queued", "running"}):
                    continue
                job.preview_consumers.remove(scope)
                if job.preview_consumers:
                    continue
                job.status, job.stage = "cancelled", "Preview closed"
                if job.task is not None:
                    job.task.cancel()
                if job.worker is not None:
                    workers.append(job.worker)
        if workers:
            threading.Thread(target=self._stop_workers, args=(workers,), daemon=True).start()
        return {"cancelled": True}

    def thumbnail(self, identifier, preview_scope=None):
        with self._lock:
            request = self._thumbnails.get(identifier)
            if self._closed or request is None or not self._preview_scope_open(preview_scope):
                return None
            job = self._jobs.get(identifier)
            if job is not None and job.status == "done" and job.output is not None and job.output.is_file():
                return job.output
            if job is None or job.status not in {"queued", "running"}:
                job = _Job(identifier, "thumbnail", request, stage_id=uuid4().hex)
                source = Path(request["source"])
                try:
                    current = source.resolve(strict=True) == source and _media_signature(source) == tuple(request["sourceSignature"])
                except OSError:
                    return None
                if not current:
                    return None
                if self._restore_playback(job, self._media_key("thumbnail", request)):
                    return job.output
                self._jobs[identifier] = job
                job.task = self._bin_executor.submit(self._run, job)
            self._add_preview_consumer(job, preview_scope)
        try:
            job.task.result(timeout=30)
        except (CancelledError, TimeoutError):
            return None
        return self.output(identifier, operation="thumbnail")

    def preview_clip(self, body):
        force_encode = body.get("forceEncode", False)
        if type(force_encode) is not bool:
            raise ValueError("Choose whether to encode the clip preview.")
        window_start = body.get("windowStart")
        if "windowStart" in body and (
            type(window_start) is not int or window_start < 0 or window_start % CLIP_WINDOW_STEP
        ):
            raise ValueError("Choose a clip preview start on a nonnegative eight-second boundary.")
        duration = None
        if "thumbnailId" in body:
            identifier = body["thumbnailId"]
            if "analysisId" in body or "file" in body:
                raise ValueError("Choose the thumbnail or the analyzed clip for preview.")
            with self._lock:
                thumbnail = self._thumbnails.get(identifier) if isinstance(identifier, str) else None
            if thumbnail is None:
                raise ValueError("Choose a registered footage thumbnail.")
            source = Path(thumbnail["source"])
            expected = thumbnail["sourceSignature"]
            duration = thumbnail["sourceDuration"]
            changed = "The footage changed after it was imported. Add the original clip again."
        else:
            analysis = self._completed_clip_source(body.get("analysisId"))
            file = body.get("file")
            footage = analysis.sources["footage"]
            if not isinstance(file, str) or file not in footage:
                raise ValueError("Choose a footage item from the completed analysis.")
            source = Path(footage[file])
            expected = analysis.sources.get("footageSignatures", {}).get(file)
            if window_start is not None and analysis.result is not None:
                duration = next(
                    (item["duration"] for item in analysis.result.get("footage", ()) if item["id"] == file), None,
                )
            changed = "The footage changed since the cut was prepared. Relink the original clip or regenerate video."
        try:
            if source.resolve(strict=True) != source or not source.is_file():
                raise ValueError("The analyzed footage is unavailable. Reopen its original file.")
            signature = _media_signature(source)
        except OSError as error:
            raise ValueError("The analyzed footage is unavailable. Reopen its original file.") from error
        if expected is not None and signature != tuple(expected):
            if "thumbnailId" in body or analysis.operation != "batch-preview":
                raise ValueError(changed)
            assets = {file: analysis.sources["projectAssets"][file]}
            match = restore_plan_assets(assets, [{"file": file}])[file]
            source, signature = Path(match["path"]), tuple(match["signature"])
            with self._lock:
                analysis.sources["footage"][file] = str(source)
                analysis.sources["footageSignatures"][file] = signature
        if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
            duration = None
        if window_start is not None and duration is not None:
            if duration <= CLIP_WINDOW_DURATION:
                window_start = None
            else:
                last_window = (math.ceil(duration / CLIP_WINDOW_STEP) - 1) * CLIP_WINDOW_STEP
                window_start = min(window_start, last_window)
        request = {
            "source": str(source), "sourceSignature": signature, "forceEncode": force_encode,
            "windowStart": window_start,
        }
        if expected is not None and duration is not None:
            request["sourceDuration"] = duration
        return self._enqueue("clip", request, clip_key=(source, signature, force_encode, window_start),
                             preview_scope=body.get("previewScope"))

    def _cached_clip(self, key):
        cached = self._clip_jobs.get(key)
        if cached is not None and (
            cached.status in {"queued", "running"}
            or (cached.status == "done" and cached.output is not None and cached.output.is_file())
        ):
            return cached
        return None

    @staticmethod
    def _media_key(operation, request, clip_key=None):
        if operation == "clip":
            source, signature, force_encode, window = clip_key
            identity = (str(source), signature, force_encode, window)
        elif operation == "original":
            identity = (request["source"], request["sourceSignature"], _ORIGINAL_PREVIEW_PROFILE)
        elif operation == "thumbnail":
            identity = (request["source"], request["sourceSignature"], request["sourceDuration"], request.get("sourceTime"))
        else:
            identity = (request["audio"], request["audioSignature"], _SONG_ANALYSIS_REVISION)
        return MediaCache.key(operation, identity)

    def _complete_playback(self, job, result, path):
        _, result_key, route = _PLAYBACK_STAGES[job.operation]
        result[result_key] = f"{route}/{job.identifier}"
        job.output = path
        if job.operation == "song":
            job.sources = result.pop("sources", None)
            if (section := job.request.get("section")) is not None and job.sources is not None:
                self._relink_section(section, job.sources)

    def _restore_playback(self, job, key, accept=None):
        name, _, _ = _PLAYBACK_STAGES[job.operation]
        stage = self.work_root / (job.stage_id or job.identifier)
        path = stage / name
        result = self._media_cache.restore(key, path, accept=accept)
        if result is None:
            return False
        try:
            self._complete_playback(job, result, path)
        except BaseException:
            self._remove_stage(stage)
            raise
        job.result = result
        job.status, job.stage = "done", "Complete"
        self._jobs[job.identifier] = job
        return True

    def _restore_original_preview(self, job):
        known = self._media_cache.restore(self._media_key("original", job.request))
        duration = known.get("duration") if known else None
        if (type(duration) not in (int, float) or not math.isfinite(duration) or not 0 < duration <= 30 * 60
                or duration != job.request.get("sourceDuration", duration)):
            return False
        try:
            path = self._direct_clip_source(job.request)
        except (OSError, ValueError):
            return False
        result = {"previewMode": "direct", "sourceStart": 0, "previewDuration": duration, "duration": duration}
        self._complete_playback(job, result, path)
        job.result = result
        job.status, job.stage = "done", "Complete"
        self._jobs[job.identifier] = job
        return True

    def _cached_song(self, request, *, preview_scope=None):
        try:
            path = _local_path(request["audio"])
            if not path.is_file():
                return None
            signature = _media_signature(path)
        except (ValueError, OSError, RuntimeError):
            return None
        expected = request.get("expectedFingerprint")
        key = self._media_key("song", {"audio": str(path), "audioSignature": signature})

        def matches(sources):
            return (isinstance(sources, dict) and sources.get("audio") == str(path)
                    and sources.get("audioSignature") in (signature, list(signature))
                    and isinstance(sources.get("fingerprint"), str)
                    and (not expected or sources["fingerprint"] == expected))

        with self._lock:
            if self._closed:
                raise ValueError("The application is closing.")
            if not self._preview_scope_open(preview_scope):
                raise ValueError("This preview has closed.")
            current = self._song_jobs.get(key)
            if current is not None and current.output.is_file() and matches(current.sources):
                if (section := request.get("section")) is not None:
                    self._relink_section(section, current.sources)
                return current
            job = _Job(uuid4().hex, "song", request)
            if self._restore_playback(job, key, lambda result: matches(result.get("sources"))):
                self._song_jobs[key] = job
                return job
        return None

    def _enqueue(self, operation, request, *, clip_key=None, export_token=None, export_destination=None,
                 preview_scope=None, preview_captions=False):
        if operation == "song" and (song := self._cached_song(request, preview_scope=preview_scope)) is not None:
            return {"id": song.identifier}
        with self._lock:
            if self._closed:
                raise ValueError("The application is closing.")
            if not self._preview_scope_open(preview_scope):
                raise ValueError("This preview has closed.")
            if clip_key is not None:
                cached = self._cached_clip((*clip_key[:-1], None)) or self._cached_clip(clip_key)
                if cached is not None:
                    self._add_preview_consumer(cached, preview_scope)
                    return {"id": cached.identifier}
            if operation == "model-setup":
                existing = self._model_setup_job
                if existing is not None and existing.status in {"queued", "running"}:
                    return {"id": existing.identifier}
            destination = export_destination
            if export_token is not None:
                destination = self._export_destination(export_token)
                self._export_destinations.pop(export_token)
            job = _Job(uuid4().hex, operation, request, clip_key=clip_key, export_destination=destination)
            if clip_key is not None:
                full_key = (*clip_key[:-1], None)
                if not request.get("forceEncode") and self._restore_original_preview(job):
                    self._clip_jobs[full_key] = job
                    return {"id": job.identifier}
                for candidate in dict.fromkeys((full_key, clip_key)):
                    if self._restore_playback(job, self._media_key("clip", request, candidate)):
                        self._clip_jobs[candidate] = job
                        return {"id": job.identifier}
                self._clip_jobs[clip_key] = job
            self._jobs[job.identifier] = job
            if operation in _PLAYBACK_STAGES:
                self._add_preview_consumer(job, preview_scope)
            if operation == "model-setup":
                self._model_setup_job = job
            if operation == "footage-bin":
                executor = self._bin_executor
            elif operation == "clip":
                executor = self._preview_executor
            elif operation == "render":
                if preview_captions and request["words"] and request["settings"]["captions"] != "off":
                    job.pending_caption_frames = []
                    job.stage = "Drawing lyrics from the preview"
                    return {"id": job.identifier}
                executor = self._render_executor
            else:
                executor = self._executor
            job.task = executor.submit(self._run, job)
        return {"id": job.identifier}

    def export_caption_source(self, identifier):
        with self._lock:
            job = self._jobs.get(identifier)
            if job is None or job.operation != "render" or self._closed:
                raise ValueError("This export is no longer available.")
            if job.pending_caption_frames is None:
                return {"frames": 0}
            duration = job.request["duration"]
            return {"words": job.request["words"], "settings": job.request["settings"], "duration": duration,
                    "frames": _frame_count(duration), "fps": FPS}

    def _pending_caption_job(self, identifier):
        job = self._jobs.get(identifier)
        if job is None or job.pending_caption_frames is None or self._closed:
            raise ValueError("This export is no longer waiting for lyric frames.")
        return job

    def store_export_caption(self, identifier, index, data):
        with self._lock:
            job = self._pending_caption_job(identifier)
            frames = job.pending_caption_frames
            if not 0 <= index < _frame_count(job.request["duration"]) or (frames and index <= frames[-1]) or (
                    not frames and index != 0):
                raise ValueError("Send export lyric frames in order, starting at frame zero.")
            if not 33 <= len(data) <= _MAX_CAPTION_PNG_BYTES or data[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
                raise ValueError("Send a PNG from the lyric preview.")
            if struct.unpack_from(">II", data, 16) != _DIMENSIONS[job.request["settings"]["aspect"]]:
                raise ValueError("The lyric image must match the video frame size.")
            if job.caption_stage is None:
                folder = self.work_root / f"captions-{identifier}"
                folder.mkdir()
                job.caption_stage = folder
            with (job.caption_stage / f"{index}.png").open("xb") as image:
                image.write(data)
            frames.append(index)
        return {}

    def finish_export_captions(self, identifier):
        with self._lock:
            job = self._pending_caption_job(identifier)
            if not job.pending_caption_frames:
                raise ValueError("Draw the first lyric frame before exporting.")
            job.request["captionFrames"] = [[index, str(job.caption_stage / f"{index}.png")]
                                             for index in job.pending_caption_frames]
            job.task = self._render_executor.submit(self._run, job)
            job.pending_caption_frames = None
            job.stage = "Waiting for the media worker"
        return {}

    def cancel_export_captions(self, identifier):
        with self._lock:
            job = self._jobs.get(identifier)
            if job is None or job.pending_caption_frames is None:
                return {}
            folder, job.caption_stage = job.caption_stage, None
            job.pending_caption_frames = None
            job.status, job.stage = "cancelled", "Lyric preparation canceled"
        if folder is not None:
            self._remove_stage(folder)
        return {}

    def job(self, identifier):
        with self._lock:
            job = self._jobs.get(identifier)
            return job.public() if job else None

    def output(self, identifier, *, include_preview=False, operation="render"):
        with self._lock:
            job = self._jobs.get(identifier)
            if job is None or job.operation != operation:
                return None
            if job.request.get("previewOnly") and not include_preview:
                return None
            path = job.output if job.status == "done" and not self._closed else None
            direct = operation == "clip" and job.result and job.result.get("previewMode") == "direct"
        try:
            if path and direct:
                return self._direct_clip_source(job.request)
            return path if path and path.resolve(strict=True) == path and path.is_file() else None
        except (OSError, ValueError):
            return None

    def _check_export_active(self):
        with self._lock:
            if self._closed:
                raise CancelledError

    @staticmethod
    def _direct_clip_source(request):
        path = _local_path(request["source"])
        if path != Path(request["source"]) or not path.is_file() or _media_signature(path) != tuple(request["sourceSignature"]):
            raise ValueError("The footage changed while preparing the preview. Open the original clip again.")
        return path

    def _run_thumbnail_command(self, job, command):
        with self._lock:
            if self._closed or job.status == "cancelled":
                raise CancelledError
            worker = job.worker = _WorkerProcess(command=[media_program(command[0]), *command[1:]])
        try:
            with worker.process.stdout as output:
                detail = output.read()
            if worker.process.wait() != 0:
                raise RuntimeError(f"FFmpeg failed: {detail.strip()[-1200:] or 'Could not prepare the preview frame.'}")
        finally:
            self._stop_workers((worker,))
            with self._lock:
                job.worker = None

    def _read_worker_result(self, job, worker):
        diagnostics = deque(maxlen=5)
        result = error = None
        with worker.process.stdout as output:
            for line in output:
                try:
                    event = json.loads(line)
                except ValueError:
                    diagnostics.append(line.strip())
                    continue
                if not isinstance(event, dict):
                    continue
                kind = event.get("event")
                if kind == "stage":
                    with self._lock:
                        if job.status != "cancelled":
                            job.stage = event["stage"]
                elif kind == "result":
                    result = event["result"]
                elif kind == "error":
                    error = event["error"]
        if worker.process.wait() != 0 or result is None:
            raise RuntimeError(error or (diagnostics[-1] if diagnostics else "The media worker stopped before it finished."))
        return result

    def _store_playback(self, job, result, media_path, full_clip_key):
        if job.operation == "song":
            source = result.get("sources") or {}
            if not source.get("audioSignature") or not source.get("audio"):
                return None
            key = self._media_key("song", source)
        elif job.operation == "clip":
            covers_source = result.get("sourceStart") == 0 and result.get("previewDuration") == result.get("duration")
            key = self._media_key("clip", job.request, full_clip_key if covers_source else job.clip_key)
        else:
            key = self._media_key("thumbnail", job.request)
        try:
            self._media_cache.store(key, media_path, result)
        except (OSError, ValueError):
            # A generated preview can still play if the persistent cache is unavailable.
            pass
        return key

    def _run(self, job):
        staging = None
        model_staging = None
        export_staging = ExitStack()
        playback = _PLAYBACK_STAGES.get(job.operation)
        full_clip_key = (*job.clip_key[:-1], None) if job.clip_key is not None else None
        try:
            request = {"operation": job.operation, **job.request}
            with self._lock:
                if self._closed or job.status == "cancelled":
                    return
                if full_clip_key is not None:
                    cached = self._cached_clip(full_clip_key)
                    # An earlier window may already have published a full fallback
                    # while this request waited in the media queue.
                    if cached is not None and cached is not job and cached.status == "done":
                        job.result = cached.result
                        job.status, job.stage = "done", "Complete"
                        return
                job.status = "running"
                job.stage = "Starting the media worker"
                if playback is not None or job.operation == "render":
                    stage_dir = self.work_root / (job.stage_id or job.identifier)
                    stage_dir.mkdir()
                    staging = stage_dir
                    name = playback[0] if playback is not None else "video.mp4"
                    request["output"] = str(staging / name)
                if job.operation == "model-setup":
                    self.model_dir.parent.mkdir(parents=True, exist_ok=True)
                    model_staging = TemporaryDirectory(prefix=".model-setup-", dir=self.model_dir.parent)
                    request["staging"] = model_staging.name
                if job.operation != "thumbnail":
                    worker = job.worker = _WorkerProcess(request)
            if job.operation == "thumbnail":
                result = _thumbnail(request, run=lambda command: self._run_thumbnail_command(job, command))
            else:
                result = self._read_worker_result(job, worker)
            with self._lock:
                if self._closed or job.status == "cancelled":
                    return
            media_key = None
            direct = job.operation == "clip" and result.get("previewMode") == "direct"
            if playback is not None:
                if direct:
                    media_path = self._direct_clip_source(job.request)
                    self._store_original_preview(job, result)
                else:
                    media_path = staging / playback[0]
                    if media_path.resolve() != media_path or not media_path.is_file():
                        raise RuntimeError("The worker did not create playable media.")
                    media_key = self._store_playback(job, result, media_path, full_clip_key)
            export = job.export_destination
            if export is not None:
                with self._lock:
                    if self._closed:
                        return
                    job.stage = "Saving MP4"
                temp_video = export_staging.enter_context(export.stage(staging / "video.mp4", self._check_export_active))
            with self._lock:
                if self._closed or job.status == "cancelled":
                    return
                if playback is not None:
                    self._complete_playback(job, result, media_path)
                    if job.operation == "song" and media_key is not None:
                        self._song_jobs[media_key] = job
                    # The active session, rather than the completed worker, now owns this stage.
                    if not direct:
                        staging = None
                elif staging is not None:
                    preview_only = job.request["previewOnly"]
                    if export is not None:
                        export.publish(temp_video)
                        destination = export.path
                    else:
                        directory = self.preview_dir if preview_only else self.output_dir
                        destination = directory / f"auto-content-{job.identifier}.mp4"
                        (staging / "video.mp4").rename(destination)
                    job.output = destination
                    preview_url = f"/preview/{job.identifier}"
                    if preview_only:
                        result = {"previewUrl": preview_url}
                    else:
                        result.update(previewUrl=preview_url, downloadUrl=f"/download/{job.identifier}",
                                      outputPath=str(destination), fileName=destination.name)
                elif job.operation == "footage-bin":
                    result = self._finish_footage_bin(job, result)
                elif job.operation != "model-setup":
                    job.sources = result.pop("sources")
                    result["footage"] = self._footage_thumbnails(result["footage"], job.sources)
                    if (section := job.request.get("section")) is not None:
                        self._relink_section(section, job.sources)
                job.result = result
                job.status, job.stage = "done", "Complete"
                if (full_clip_key is not None and result["sourceStart"] == 0
                        and result["previewDuration"] == result["duration"]):
                    self._clip_jobs[full_clip_key] = job
        except Exception as error:
            with self._lock:
                if not self._closed and job.status != "cancelled":
                    job.error = str(error)[:1200] or "The media job failed."
                    job.status, job.stage = "error", "Could not complete the job"
        finally:
            with self._lock:
                worker, job.worker = job.worker, None
                caption_stage, job.caption_stage = job.caption_stage, None
                self._forget_preview_consumers(job)
            if worker is not None:
                self._stop_workers((worker,))
            try:
                export_staging.close()
            except OSError as error:
                print(f"Could not clear the temporary export folder: {error}", file=sys.stderr)
            if staging is not None:
                self._remove_stage(staging)
            if caption_stage is not None:
                self._remove_stage(caption_stage)
            if model_staging is not None:
                model_staging.cleanup()

    def _store_original_preview(self, job, result):
        try:
            self._media_cache.store(self._media_key("original", job.request), None, {"duration": result["duration"]})
        except (OSError, ValueError):
            pass

    def _remove_stage(self, staging):
        try:
            if staging.resolve() == staging and staging.parent == self.work_root:
                for attempt in range(20):
                    try:
                        shutil.rmtree(staging)
                        break
                    except PermissionError:
                        if attempt == 19:
                            raise
                        time.sleep(0.05)
        except FileNotFoundError:
            pass
        except OSError as error:
            print(f"Could not clear the media job staging folder {staging.name}: {error}", file=sys.stderr)

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._export_destinations.clear()
            self._batch_export_folders.clear()
            self._preview_scopes.clear()
            workers = [job.worker for job in self._jobs.values() if job.worker is not None]
        self._stop_workers(workers)
        self._executor.shutdown(wait=True, cancel_futures=True)
        self._preview_executor.shutdown(wait=True, cancel_futures=True)
        self._render_executor.shutdown(wait=True, cancel_futures=True)
        self._bin_executor.shutdown(wait=True, cancel_futures=True)
        for job in self._jobs.values():
            if job.caption_stage is not None:
                self._remove_stage(job.caption_stage)
            stage = self.work_root / (job.stage_id or job.identifier)
            if job.operation in _PLAYBACK_STAGES and job.output is not None and job.output.parent == stage:
                self._remove_stage(stage)
        self._media_cache.prune()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _host_allowed(self):
        return self.headers.get("Host") == self.server.address

    def _headers(self, status, kind, length, **extra):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        policy = ("default-src 'self'; style-src 'self' 'unsafe-inline'; "
                  "img-src 'self' data: blob:; media-src 'self' blob:; object-src 'none'; "
                  "base-uri 'none'; frame-ancestors 'none'")
        if self.server.cocoa_bridge and kind.startswith("text/html"):
            # pywebview 6.2.1 creates its native API with Function and evaluates DOM calls with eval.
            policy += "; script-src 'self' 'unsafe-eval'"
        self.send_header("Content-Security-Policy", policy)
        for name, value in extra.items():
            self.send_header(name.replace("_", "-"), str(value))
        self.end_headers()
        self.close_connection = True

    def _json(self, status, data):
        content = json.dumps(data, allow_nan=False).encode("utf-8")
        try:
            self._headers(status, "application/json; charset=utf-8", len(content))
            if self.command != "HEAD":
                self.wfile.write(content)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            self.close_connection = True

    def _file(self, path, *, attachment=False, ranges=False, media_type=None, expected_signature=None):
        try:
            file = path.open("rb")
        except OSError:
            self._json(404, {"error": "That file is unavailable."})
            return
        with file:
            details = os.fstat(file.fileno())
            size = details.st_size
            if expected_signature is not None and (
                    details.st_dev, details.st_ino, size, details.st_mtime_ns) != expected_signature[:4]:
                self._json(404, {"error": "The preview source changed. Open the original media again."})
                return
            kind = media_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            start, end = 0, size - 1
            status, extra = 200, {}
            if ranges:
                extra["Accept_Ranges"] = "bytes"
                range_header = self.headers.get("Range")
                if range_header:
                    match = re.fullmatch(r"bytes=(\d{0,20})-(\d{0,20})", range_header)
                    if match and any(match.groups()):
                        first, last = match.groups()
                        start = int(first) if first else max(0, size - int(last))
                        if first and last:
                            end = min(end, int(last))
                    if not match or not any(match.groups()) or start > end or start >= size:
                        self._headers(416, kind, 0, Content_Range=f"bytes */{size}")
                        return
                    status = 206
                    extra["Content_Range"] = f"bytes {start}-{end}/{size}"
            if attachment:
                fallback = re.sub(r'[^ -~]|["\\]', "_", path.name)
                extra["Content_Disposition"] = f"""attachment; filename="{fallback}"; filename*=UTF-8''{quote(path.name, safe="")}"""
            length = end - start + 1
            try:
                self._headers(status, kind, length, **extra)
                if self.command == "HEAD":
                    return
                file.seek(start)
                while length > 0 and (block := file.read(min(length, 256 * 1024))):
                    self.wfile.write(block)
                    length -= len(block)
            except ConnectionError:
                return

    def do_GET(self):
        if not self._host_allowed():
            self._json(403, {"error": "Use the application’s loopback address."})
            return
        request_url = urlsplit(self.path)
        path = request_url.path
        session = self.server.session
        try:
            preview_scope = parse_qs(request_url.query, max_num_fields=8).get("previewScope", [None])[0]
        except ValueError:
            self._json(400, {"error": "The request contains too many fields."})
            return
        if path == "/api/state":
            ready = model_ready(session.model_dir)
            self._json(200, {"templates": session.templates(), "skin": session.skin(),
                             "videoLooks": session.video_looks(),
                             "modelReady": ready, "modelSetupPrompt": not ready and session.model_setup_prompt(),
                             "fonts": installed_families()})
        elif path == "/api/draft":
            try:
                song_id = parse_qs(request_url.query, max_num_fields=4).get("songId", [None])[0]
                self._json(200, session.draft(song_id, include_version=True))
            except (ValueError, OSError, sqlite3.Error):
                self._json(500, {"error": "The saved draft could not be opened. Keep the data folder to recover your edit."})
        elif path == "/api/lyric-groups":
            try:
                self._json(200, session.lyric_groups())
            except (ValueError, OSError, sqlite3.Error):
                self._json(500, {"error": "The saved lyric groups could not be opened."})
        elif path == "/api/versions":
            try:
                versions = session.versions()
                if preview_scope == "1":
                    versions["previewScope"] = session.open_preview_scope()
                self._json(200, versions)
            except (ValueError, OSError, sqlite3.Error):
                self._json(500, {"error": "The saved drafts could not be listed."})
        elif path == "/api/project-batch":
            try:
                self._json(200, session.project_batch(open_preview=preview_scope == "1"))
            except (ValueError, OSError, sqlite3.Error):
                self._json(500, {"error": "The project’s timelines could not be listed."})
        elif path == "/api/batch-draft":
            try:
                fields = parse_qs(request_url.query, max_num_fields=2)
                body = {"sectionId": fields.get("sectionId", [None])[0],
                        "sectionRevision": int(fields.get("sectionRevision", ["0"])[0])}
                self._json(200, session.batch_draft(body))
            except (_SectionConflict, DraftConflict) as error:
                self._json(409, {"error": str(error)})
            except ValueError as error:
                self._json(400, {"error": str(error)})
            except (OSError, sqlite3.Error):
                self._json(500, {"error": "The saved batch could not be opened. Keep the data folder to recover your drafts."})
        elif path == "/api/font-metrics":
            try:
                fields = parse_qs(request_url.query, max_num_fields=2)
                family = font_family(fields.get("family", [""])[0])
            except ValueError:
                self._json(400, {"error": "Choose an installed font family."})
                return
            self._json(200, {"scale": caption_font_scale(family)})
        elif path == "/api/templates":
            self._json(200, {"templates": session.templates()})
        elif match := re.fullmatch(r"/api/export-captions/([0-9a-f]{32})", path):
            try:
                self._json(200, session.export_caption_source(match[1]))
            except ValueError as error:
                self._json(404, {"error": str(error)})
        elif (match := re.fullmatch(r"/api/jobs/([0-9a-f]{32})", path)) and (job := session.job(match[1])):
            self._json(200, job)
        elif (match := re.fullmatch(r"/(preview|download)/([0-9a-f]{32})", path)) and (
            output := session.output(match[2], include_preview=match[1] == "preview")
        ):
            self._file(output, attachment=match[1] == "download", ranges=True)
        elif (match := re.fullmatch(r"/audio/([0-9a-f]{32})", path)) and (
            output := session.output(match[1], operation="song")
        ):
            self._file(output, ranges=True, media_type="audio/mp4")
        elif (match := re.fullmatch(r"/batch-audio/([0-9a-f]{32})", path)) and (
            output := session.batch_audio_source(match[1])
        ):
            source, signature = output
            self._file(source, ranges=True, expected_signature=signature)
        elif (match := re.fullmatch(r"/clip/([0-9a-f]{32})", path)) and (
            output := session.output(match[1], operation="clip")
        ):
            self._file(output, ranges=True, media_type="video/mp4", expected_signature=session.direct_clip_signature(match[1]))
        elif (match := re.fullmatch(r"/thumbnail/([0-9a-f]{32})", path)) and (
            output := session.thumbnail(match[1], preview_scope)
        ):
            self._file(output, media_type="image/jpeg")
        elif path == "/":
            self._file(WEB_DIR / "index.html")
        else:
            relative = unquote(path).lstrip("/")
            if relative and re.fullmatch(r"[A-Za-z0-9_./-]+", relative):
                static = (WEB_DIR / relative).resolve()
                if static.is_relative_to(WEB_DIR) and static.suffix in {".html", ".css", ".js", ".svg", ".png", ".ico", ".woff2"}:
                    self._file(static)
                    return
            self._json(404, {"error": "This resource is unavailable."})

    do_HEAD = do_GET

    def do_POST(self):
        origin = self.headers.get("Origin")
        if not self._host_allowed() or (origin is not None and origin != self.server.origin):
            self._json(403, {"error": "Use the embedded editor or the application’s loopback address."})
            return
        session = self.server.session
        request_url = urlsplit(self.path)
        if caption_route := re.fullmatch(r"/api/export-captions/([0-9a-f]{32})/(frame|finish|cancel)", request_url.path):
            self._post_export_caption(session, caption_route[1], caption_route[2], request_url.query)
            return
        actions = {"/api/song": (session.load_song, 202), "/api/clip": (session.preview_clip, 202),
                   "/api/footage-bin": (session.footage_bin, 202),
                   "/api/clipboard/prepare-video": (session.prepare_video_clipboard, 202),
                   "/api/preferences/skin": (session.save_skin, 200),
                   "/api/model/setup": (session.setup_model, 202),
                   "/api/analyze": (session.analyze, 202), "/api/render": (session.render, 202),
                   "/api/draft": (session.save_draft, 200), "/api/draft/resume": (session.resume_draft, 202),
                   "/api/lyric-groups": (session.save_lyric_group, 200),
                   "/api/lyric-groups/delete": (session.delete_lyric_group, 200),
                   "/api/versions/create": (session.create_version, 200), "/api/versions/open": (session.open_version, 200),
                   "/api/versions/rename": (session.rename_version, 200),
                   "/api/versions/delete": (session.delete_version, 200),
                   "/api/batch-draft": (session.save_batch_draft, 200),
                   "/api/batch-draft/resume": (session.resume_batch_draft, 202),
                   "/api/project-batch/timeline": (session.project_batch_timeline, 200),
                   "/api/project-batch/audio": (session.project_batch_audio, 202),
                   "/api/project-batch/filmstrip": (session.project_batch_filmstrip, 200),
                   "/api/previews/cancel": (session.close_preview, 200),
                   "/api/project-batch/export": (session.export_project_batch, 202),
                   "/api/video-looks": (session.save_video_look, 200),
                   "/api/templates": (session.save_template, 200), "/api/sections": (session.save_section, 200),
                   "/api/sections/activate": (session.activate_section, 200),
                   "/api/sections/delete": (session.delete_section, 200),
                   "/api/sections/rename": (session.rename_section, 200)}
        entry = actions.get(request_url.path)
        if entry is None:
            self._json(404, {"error": "This action is unavailable."})
            return
        action, success = entry
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 2 * 1024 * 1024:
                raise ValueError("Send a JSON request up to 2 MB.")
            try:
                body = json.loads(self.rfile.read(length))
            except (ValueError, UnicodeError) as error:
                raise ValueError("The request contains invalid JSON.") from error
            if not isinstance(body, dict):
                raise ValueError("The request must be a JSON object.")
            result = action(body)
        except (_SectionConflict, DraftConflict) as error:
            self._json(409, {"error": str(error)})
            return
        except ValueError as error:
            self._json(400, {"error": str(error)})
            return
        except (OSError, sqlite3.Error):
            self._json(500, {"error": "Local app state could not be opened or saved."})
            return
        self._json(success, result)

    def _post_export_caption(self, session, identifier, action, query):
        try:
            if action == "frame":
                length = int(self.headers.get("Content-Length", "0"))
                if self.headers.get_content_type() != "image/png" or not 33 <= length <= _MAX_CAPTION_PNG_BYTES:
                    raise ValueError("Send an export lyric PNG up to 10 MB.")
                frame = re.fullmatch(r"index=([0-9]{1,10})", query)
                if frame is None:
                    raise ValueError("Send the video frame index with the lyric image.")
                data = self.rfile.read(length)
                if len(data) != length:
                    raise ValueError("The lyric image upload did not finish.")
                result = session.store_export_caption(identifier, int(frame[1]), data)
            elif action == "finish":
                result = session.finish_export_captions(identifier)
            else:
                result = session.cancel_export_captions(identifier)
        except ValueError as error:
            self._json(400, {"error": str(error)})
            return
        except OSError:
            self._json(500, {"error": "The temporary lyric frames could not be saved."})
            return
        self._json(200, result)

    def log_message(self, *_):
        pass


class LocalServer(ThreadingHTTPServer):
    def __init__(self, session, port=0, *, cocoa_bridge=False):
        super().__init__(("127.0.0.1", port), _Handler)
        self.session = session
        self.cocoa_bridge = cocoa_bridge
        host, actual_port = self.server_address
        self.address = f"{host}:{actual_port}"
        self.origin = f"http://{self.address}"
