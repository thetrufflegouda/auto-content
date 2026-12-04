import base64
import json
import math
import random
import re
import shutil
import subprocess
import unicodedata
from bisect import bisect_left, bisect_right
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from itertools import cycle, groupby, pairwise, permutations
from pathlib import Path
from tempfile import TemporaryDirectory

from .caption_style import CaptionAppearance, font_family as normalize_font_family
from .fonts import caption_font_files
from .media_tools import media_program
from .footage_style import footage_filters


FPS = 30
DEFAULT_LINE_SPACING = 1.25
_DIMENSIONS = {"9:16": (1080, 1920), "1:1": (1080, 1080), "16:9": (1920, 1080)}
_CAPTION_ALIGNMENT = {"bottom": 2, "middle": 5, "top": 8}
_CAPTION_LAYOUT = {"left": -1, "center": 0, "right": 1, "justify": 0}
_ASS_LITERAL = str.maketrans({"\\": "＼", "{": "｛", "}": "｝"})
_ADAPTIVE_INTERVALS = (2, 4, 3, 5)


def _local_path(path: Path) -> Path:
    path = Path(path).expanduser().resolve(strict=True)
    if not path.is_file():
        raise ValueError(f"Expected a media file: {path.name}")
    return path


def _run(command: list[str], input_data: bytes | None = None, *, cwd: Path | None = None) -> bytes:
    try:
        result = subprocess.run(
            [media_program(command[0]), *command[1:]],
            input=input_data,
            capture_output=True,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            cwd=cwd,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"{command[0]} is unavailable. Check the FFmpeg setup.") from exc
    except OSError as exc:
        if getattr(exc, "winerror", None) == 206:
            raise RuntimeError("This render has too many source entries for Windows. Shorten the excerpt or cut less often.") from exc
        raise
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        name = command[0]
        raise RuntimeError(f"{name} failed: {detail[-1400:] or result.returncode}")
    return result.stdout


def probe(path: Path) -> dict:
    media = json.loads(_run([
        "ffprobe", "-v", "error", "-protocol_whitelist", "file",
        "-show_entries", "format=duration:stream=codec_type,duration:stream_disposition=attached_pic",
        "-of", "json", str(_local_path(path)),
    ]))
    streams = [
        stream for stream in media.get("streams", [])
        if not stream.get("disposition", {}).get("attached_pic")
    ]
    format_metadata = media.get("format", {})
    durations = [
        float(value)
        for element in [format_metadata, *streams]
        if (value := element.get("duration")) not in (None, "N/A")
    ]

    def stream_duration(stream):
        if stream is None:
            return 0.0
        value = stream.get("duration")
        if value in (None, "N/A"):
            value = format_metadata.get("duration")
        return 0.0 if value in (None, "N/A") else float(value)

    video_stream = next((stream for stream in streams if stream["codec_type"] == "video"), None)
    audio_stream = next((stream for stream in streams if stream["codec_type"] == "audio"), None)
    return {
        "duration": max(durations, default=0.0),
        "video": video_stream is not None,
        "video_duration": stream_duration(video_stream),
        "audio": audio_stream is not None,
        "audio_duration": stream_duration(audio_stream),
    }


def _frame_count(seconds: float) -> int:
    return math.floor(seconds * FPS + 0.5)


def _excerpt_frames(duration: float) -> int:
    frames = _frame_count(duration) if math.isfinite(duration) and duration > 0 else 0
    if frames < 1:
        raise ValueError("The excerpt must be at least one video frame long.")
    return frames


def _adaptive_cut_starts(
    final_frame: int, beat_frames: list[int], rhythm: dict | None, intervals: tuple[int, ...],
) -> list[float]:
    """Vary shot lengths and prefer stronger accents near each intended cut."""
    accents = {}
    offbeats = {}
    if rhythm is not None:
        for time, strength in rhythm["beats"]:
            frame = _frame_count(time)
            accents[frame] = max(strength, accents.get(frame, 0))
        for time, strength in rhythm["offbeats"]:
            frame = _frame_count(time)
            offbeats[frame] = max(strength, offbeats.get(frame, 0))
    offbeat_frames = sorted(offbeats)
    minimum_frames = math.ceil(FPS / 3)
    starts = [0]
    for interval in cycle(intervals):
        first = bisect_right(beat_frames, starts[-1])
        goal = first + interval - 1
        if goal >= len(beat_frames):
            break
        target = beat_frames[goal]
        lower = max(beat_frames[max(first + 1, goal - 1)], starts[-1] + minimum_frames)
        upper = min(beat_frames[min(first + 4, goal + 1, len(beat_frames) - 1)], final_frame - minimum_frames)
        if upper < lower:
            break
        beats_near_goal = beat_frames[bisect_left(beat_frames, lower):bisect_right(beat_frames, upper)]
        offbeats_near_goal = offbeat_frames[bisect_left(offbeat_frames, lower):bisect_right(offbeat_frames, upper)]
        candidates = [(frame, accents.get(frame, 0)) for frame in beats_near_goal]
        candidates.extend((frame, offbeats[frame]) for frame in offbeats_near_goal)
        frame, strength = max(candidates, key=lambda cue: (cue[1], -abs(cue[0] - target)), default=(target, 0))
        if strength > max(0.1, accents.get(target, 0) * 1.35):
            target = frame
        if not lower <= target <= upper:
            break
        starts.append(target)
    return [frame / FPS for frame in starts]


def beat_cut_starts(
    duration: float, beats: list[float], every: int, *, cut_rhythm: str = "fixed", rhythm: dict | None = None,
    seed: int = 0, previous_starts: list[float] | None = None,
) -> list[float]:
    """Return the editable cut grid from excerpt-relative beats and accents."""
    if every < 1:
        raise ValueError("Cut pacing must be at least one beat.")
    final_frame = _excerpt_frames(duration)
    beat_frames = sorted({
        _frame_count(beat) for beat in beats
        if math.isfinite(beat) and 0 < _frame_count(beat) < final_frame
    })
    if cut_rhythm == "adaptive":
        if previous_starts is not None:
            cadences = list(permutations(_ADAPTIVE_INTERVALS))
            random.Random(seed).shuffle(cadences)
            for cadence in cadences:
                alternate = _adaptive_cut_starts(final_frame, beat_frames, rhythm, cadence)
                if len(alternate) > 1 and alternate != previous_starts:
                    return alternate
        return _adaptive_cut_starts(final_frame, beat_frames, rhythm, _ADAPTIVE_INTERVALS)
    return [0.0, *(frame / FPS for frame in beat_frames[every - 1::every])]


def build_cut_plan(
    footage: list[tuple[Path, float]],
    duration: float,
    beats: list[float],
    every: int,
    seed: int = 0,
    *,
    cut_rhythm: str = "fixed",
    rhythm: dict | None = None,
    previous_cuts: list[dict] | None = None,
) -> list[dict]:
    """Select source ranges and start them at the selected musical cues."""
    previous_starts = [cut["start"] for cut in previous_cuts] if previous_cuts is not None else None
    starts = beat_cut_starts(duration, beats, every, cut_rhythm=cut_rhythm, rhythm=rhythm,
                             seed=seed, previous_starts=previous_starts)
    return assign_cut_plan(footage, duration, starts, seed, previous_cuts=previous_cuts)


def assign_cut_plan(
    footage: list[tuple[Path, float]],
    duration: float,
    cut_starts: list[float],
    seed: int = 0,
    *,
    previous_cuts: list[dict] | None = None,
) -> list[dict]:
    """Choose footage for a previously authored timeline without changing its cut frames."""
    final_frame = _excerpt_frames(duration)
    if not cut_starts or any(not math.isfinite(start) or not 0 <= start < duration for start in cut_starts):
        raise ValueError("Use nonnegative times for all saved cuts, starting at zero.")
    boundaries = [*(_frame_count(start) for start in cut_starts), final_frame]
    if boundaries[0] != 0 or any(start >= end for start, end in zip(boundaries, boundaries[1:])):
        raise ValueError("Saved cuts must start at zero and occupy distinct frames inside the excerpt.")
    usable = [
        (str(path), length) for path, length in footage
        if math.isfinite(length) and length > 0
    ]
    if not usable:
        raise ValueError("Choose at least one video with a usable duration.")

    longest = max(length for _, length in usable)
    rng = random.Random(seed)
    cuts = []
    previous_by_start = {_frame_count(cut["start"]): cut for cut in previous_cuts or ()}
    previous_file = None
    for start, end in zip(boundaries, boundaries[1:]):
        length = (end - start) / FPS
        candidates = [item for item in usable if item[1] >= min(length, longest)]
        alternatives = [item for item in candidates if item[0] != previous_file] or candidates
        prior = previous_by_start.get(start)
        if prior is not None:
            alternatives = [item for item in alternatives if item[0] != prior["file"]] or alternatives
        file, source_length = rng.choice(alternatives)
        latest_start = max(0.0, source_length - length)
        source_start = math.floor(rng.uniform(0.0, latest_start) * 1000) / 1000
        if prior is not None and prior["file"] == file:
            prior_frame = _frame_count(prior["source_start"])
            if _frame_count(source_start) == prior_frame:
                # Pick the opposite feasible endpoint when the draw lands on the same frame.
                source_start = 0.0 if prior_frame else math.floor(latest_start * 1000) / 1000
        cuts.append({"file": file, "source_start": source_start, "start": start / FPS, "end": end / FPS})
        previous_file = file
    return cuts


def cut_frames(cuts: list[dict]) -> list[tuple[str, int, int, int]]:
    """Compare cuts at export frame precision, including their source positions."""
    return [
        (cut["file"], _frame_count(cut["start"]), _frame_count(cut["end"]), _frame_count(cut["source_start"]))
        for cut in cuts
    ]


@dataclass(frozen=True)
class _CaptionWord:
    index: int
    text: str
    start: float
    end: float
    break_before: bool = False


def _caption_case(text: str, letter_case: str | None) -> str:
    if letter_case == "lowercase":
        return text.lower()
    if letter_case == "uppercase":
        return text.upper()
    return text


def _caption_phrases(
    words: list[dict], duration: float, settings: dict
) -> list[list[_CaptionWord]]:
    max_characters = 22 if settings["aspect"] == "9:16" else 36
    letter_case = settings.get("letterCase")
    phrases = []
    authored_lines = {}
    phrase = []
    characters = 0
    for index, word in sorted(enumerate(words), key=lambda pair: pair[1]["start"]):
        text = " ".join(word["text"].split()).translate(_ASS_LITERAL)
        project_text = _caption_case(text, letter_case)
        override = word.get("styleOverride", {})
        display = _caption_case(text, override.get("letterCase", letter_case))
        start = max(0.0, word["start"])
        end = min(duration, word["end"])
        if not text or end <= start:
            continue
        break_before = word.get("breakBefore") is True and settings.get("captions") != "single"
        timed_word = _CaptionWord(index, display, start, end, break_before)
        line = word.get("line")
        if type(line) is int:
            if phrase:
                phrases.append(phrase)
                phrase = []
                characters = 0
            if line not in authored_lines:
                authored_lines[line] = []
                phrases.append(authored_lines[line])
            authored_lines[line].append(timed_word)
            continue
        if phrase and (
            len(phrase) >= 7
            or characters + len(project_text) + 1 > max_characters
            or start - phrase[-1].end > 0.45
            or end - phrase[0].start > 3.0
        ):
            phrases.append(phrase)
            phrase = []
            characters = 0
        phrase.append(timed_word)
        characters += len(project_text) + 1
    if phrase:
        phrases.append(phrase)
    return phrases


def assign_auto_lyric_lines(words: list[dict], duration: float, settings: dict) -> list[dict]:
    """Save the renderer's current phrase groups as stable line IDs on copied word records."""
    result = [dict(word) for word in words]
    occupied = {word["line"] for word in words if type(word.get("line")) is int}
    generated = 0
    for phrase in _caption_phrases(words, duration, settings):
        line = result[phrase[0].index].get("line")
        if type(line) is int:
            continue
        while generated in occupied:
            generated += 1
        for word in phrase:
            result[word.index]["line"] = generated
        generated += 1
    return result


def _ass_time(centiseconds: int) -> str:
    minutes, remainder = divmod(centiseconds, 6000)
    hours, minutes = divmod(minutes, 60)
    seconds, fraction = divmod(remainder, 100)
    return f"{hours}:{minutes:02}:{seconds:02}.{fraction:02}"


def _caption_frame(seconds: float) -> int:
    # A word begins and stops on the first displayed frame at or after its timing edge.
    return math.ceil(seconds * FPS - 1e-8)


def _ass_frame_time(frame: int) -> int:
    # FFmpeg can round a frame's PTS down when converting to libass milliseconds.
    # Put the ASS boundary strictly between this frame and the preceding frame.
    return max(0, (frame * 100 - 1) // FPS)


def _caption_timing(phrase, next_start, mode):
    cutoff = _caption_frame(next_start)
    starts = [_caption_frame(word.start) for word in phrase]
    ends = [min(cutoff, _caption_frame(word.end)) for word in phrase]
    boundaries = sorted({frame for frame in (*starts, *ends) if frame <= cutoff})
    intervals = []
    for first, stop in pairwise(boundaries):
        spoken = bisect_right(starts, first)
        active = spoken
        while active and ends[active - 1] <= first:
            active -= 1
        if not active:
            continue
        # Count words already introduced for Reveal and Karaoke. Single shows only the latest active word.
        count = spoken
        if mode == "single":
            count = active
        elif mode == "plain":
            count = len(phrase)
        if intervals and intervals[-1][1:] == (first, count):
            intervals[-1] = (intervals[-1][0], stop, count)
        else:
            intervals.append((first, stop, count))
    return starts, intervals


def _phrase_size(
    phrase: list[_CaptionWord], font_size: int, width: int, height: int, *, fit_box: bool = False
) -> int:
    # ASS wraps at spaces. Limit an unbroken token and reserve vertical room for long authored lines.
    tokens = [
        (sum(not unicodedata.combining(character) for character in token), word.break_before and index == 0)
        for word in phrase for index, token in enumerate(word.text.split())
    ]
    token_lengths = [length for length, _ in tokens]
    longest = max(1, max(token_lengths))
    total = max(1, sum(token_lengths) + len(token_lengths) - 1)
    height_size = math.isqrt(width * height * 2 // (5 * total))
    maximum = max(1, min(font_size, width // longest, height_size))
    if not fit_box:
        return maximum

    # Bound the wrapped block in short boxes as well as narrow ones.
    for size in range(min(maximum, height), 1, -1):
        rows = 1
        current_row = 0
        for length, explicit_break in tokens:
            token_width = length * size
            space = size if current_row else 0
            if (explicit_break and current_row) or current_row + space + token_width > width:
                rows += 1
                current_row = token_width
            else:
                current_row += space + token_width
        if rows * size * 1.25 <= height:
            return size
    return 1


def _dialogue(start: int, end: int, text: str, layer: int = 0, *, style: str = "Lyrics") -> str:
    return f"Dialogue: {layer},{_ass_time(start)},{_ass_time(end)},{style},,0,0,0,,{text}"


_JUSTIFY_MEASURE_SIZE = 40
_JUSTIFY_MEASURE_ORIGIN = 16


def _ass_script(width: int, height: int, *styles: str) -> list[str]:
    return [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 0",
        "",
        "[V4+ Styles]",
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,"
        "Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,"
        "Alignment,MarginL,MarginR,MarginV,Encoding",
        *styles,
        "",
        "[Events]",
        "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
    ]


@contextmanager
def _caption_font_directory(words, settings):
    paths = ()
    if words and settings["captions"] != "off":
        families = {settings.get("font", "default")}
        families.update(word.get("styleOverride", {}).get("font", "default") for word in words)
        paths = caption_font_files(families)
    if not paths:
        yield None
        return
    with TemporaryDirectory(prefix="auto-content-captions-") as scratch:
        directory = Path(scratch)
        for index, path in enumerate(paths):
            shutil.copyfile(path, directory / f"{index}{path.suffix}")
        yield directory


def _ass_filter(script: list[str], font_directory: Path | None = None) -> str:
    payload = base64.b64encode(("\n".join(script) + "\n").encode("utf-8")).decode("ascii")
    # Use FFmpeg's own data protocol so subtitles never need a temporary file.
    # Both FFmpeg calls run inside the staged font directory, so paths do not enter the filter syntax.
    fonts = ":fontsdir=." if font_directory is not None else ""
    return rf"subtitles='data\:text/plain;base64,{payload}'{fonts}"


def _measure_word_ink(
    phrases, font_family: str, bold: int, appearance: CaptionAppearance | None = None,
    *, font_directory: Path | None = None,
) -> dict[str, tuple[int, int, int, int]]:
    """Measure the chosen font through the same libass renderer as the output."""
    tokens = list(dict.fromkeys(token for phrase in phrases for word in phrase for token in word.text.split()))
    geometry = _ink_geometry(font_family, bold, appearance)
    measured = _measure_caption_samples(((token, geometry) for token in tokens), font_directory=font_directory)
    return {token: measured[token, geometry] for token in tokens}


def _ink_geometry(font_family: str, bold: int, appearance: CaptionAppearance | None):
    if appearance is None:
        return font_family, bold, 1, 1, 0
    return font_family, bold, appearance.stretch_x, appearance.stretch_y, appearance.tracking


def _measure_caption_samples(samples, *, font_directory: Path | None = None):
    samples = list(dict.fromkeys(samples))
    size, origin = _JUSTIFY_MEASURE_SIZE, _JUSTIFY_MEASURE_ORIGIN
    width = min(16_384, max(128, math.ceil(max((len(text) + 2) * size * 2 * g[2] for text, g in samples))))
    height = max(100, math.ceil(max(100 * g[3] for _, g in samples)))
    geometries = dict.fromkeys(geometry for _, geometry in samples)
    names = {geometry: f"Measure{index}" for index, geometry in enumerate(geometries)}
    styles = [
        f"Style: {names[geometry]},{family},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,"
        f"{bold},0,0,0,{100 * sx:.2f},{100 * sy:.2f},0,0,1,0,0,7,0,0,0,1"
        for geometry in geometries for family, bold, sx, sy, _ in (geometry,)
    ]
    script = _ass_script(width, height, *styles)
    for index, (token, geometry) in enumerate(samples):
        # ASS style spacing clamps negative values. Apply the same override used to draw captions.
        tracking = geometry[-1]
        tags = rf"{{\an7\q2\pos({origin},{origin}){_ass_tracking(size, tracking)}}}"
        script.append(_dialogue(index * 100, (index + 1) * 100, tags + token, style=names[geometry]))
    graph = f"[0:v]{_ass_filter(script, font_directory)},bbox=min_val=32,metadata=mode=print:file=-[bounds]"
    metadata = _run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
        "-i", f"color=black:s={width}x{height}:r=1:d={len(samples)}",
        "-/filter_complex", "pipe:0", "-map", "[bounds]", "-f", "null", "-",
    ], graph.encode("utf-8"), cwd=font_directory).decode("utf-8")
    ink = {}
    records = re.findall(
        r"frame:\d+\s+pts:(\d+)\s+pts_time:[^\n]+\s+"
        r"lavfi\.bbox\.x1=(\d+)\s+lavfi\.bbox\.x2=(\d+)\s+"
        r"lavfi\.bbox\.y1=(\d+)\s+lavfi\.bbox\.y2=(\d+)",
        metadata,
    )
    for index, x1, x2, y1, y2 in records:
        ink[samples[int(index)]] = (
            int(x1) - origin, int(y1) - origin, int(x2) + 1 - origin, int(y2) + 1 - origin,
        )
    return {
        (token, geometry): ink.get((token, geometry), (
            0, 0, max(1, round(len(token) * size * 0.6 * geometry[2])), round(size * geometry[3]),
        ))
        for token, geometry in samples
    }


def _justified_rows(phrase, ink, font_size: float, width: int, *, mixed: bool = False):
    scale = font_size / _JUSTIFY_MEASURE_SIZE
    rows = [[]]
    occupied = 0.0
    gap = font_size * 0.25
    for word in phrase:
        if word.break_before and rows[-1]:
            rows.append([])
            occupied = 0.0
        for text in word.text.split():
            left, _, right, _ = ink[(word.index, text) if mixed else text]
            word_width = (right - left) * scale
            if rows[-1] and occupied + gap + word_width > width:
                rows.append([])
                occupied = 0.0
            occupied += word_width + (gap if rows[-1] else 0.0)
            rows[-1].append((word, text, left * scale, word_width))
    return rows


def _caption_inset(box: tuple[int, int, int, int], padding: int = 5) -> int:
    left, top, right, bottom = box
    return min(padding, (right - left - 1) // 2, (bottom - top - 1) // 2)


def _caption_direction(phrase):
    return next((
        unicodedata.bidirectional(char) for word in phrase for char in word.text
        if unicodedata.bidirectional(char) in {"L", "R", "AL"}
    ), "L")


def _caption_row_positions(row, size, left, right, y, layout, *, first, direction):
    if direction != "L":
        row = row[::-1]
    remaining = max(0.0, right - left - sum(item[3] for item in row))
    if layout == "justify":
        gap = remaining / (len(row) - 1) if len(row) > 1 else 0.0
        x = left + remaining / 2 if first and len(row) == 1 else left
    else:
        gap = size * 0.25
        free = max(0.0, remaining - gap * (len(row) - 1))
        x = left + (_CAPTION_LAYOUT[layout] + 1) * free / 2
    for word, text, bearing, width in row:
        yield word, text, x - bearing, y
        x += width + gap


def _caption_baseline(top, bottom, size, vertical_ink, row_span, position):
    scale = size / _JUSTIFY_MEASURE_SIZE
    # Keep the full phrase's ink reserves as new words appear.
    min_y = vertical_ink[0] * scale
    max_y = row_span + vertical_ink[1] * scale
    return {"top": top - min_y, "middle": (top + bottom - min_y - max_y) / 2, "bottom": bottom - max_y}[position]


def _caption_positions(
    phrase, ink, size: float, box: tuple[int, int, int, int], position: str, vertical_ink: tuple[int, int],
    *, layout: str = "justify", line_spacing: float = DEFAULT_LINE_SPACING, padding: int = 5, mixed: bool = False,
):
    left, top, right, bottom = box
    # Leave room for the existing outline and shadow while keeping both ink edges flush.
    inset = _caption_inset(box, padding)
    left, right = left + inset, right - inset
    top, bottom = top + inset, bottom - inset
    rows = _justified_rows(phrase, ink, size, right - left, mixed=mixed)
    pitch = size * line_spacing
    y = _caption_baseline(top, bottom, size, vertical_ink, (len(rows) - 1) * pitch, position)
    direction = _caption_direction(phrase)
    for index, row in enumerate(rows):
        yield from _caption_row_positions(row, size, left, right, y, layout, first=index == 0, direction=direction)
        y += pitch


def _justified_event_texts(
    phrase, ink, size: float, box: tuple[int, int, int, int], position: str, vertical_ink: tuple[int, int],
    *, layout: str = "justify", line_spacing: float = DEFAULT_LINE_SPACING,
):
    clip = ",".join(str(edge) for edge in box)
    for word, text, x, y in _caption_positions(
        phrase, ink, size, box, position, vertical_ink, layout=layout, line_spacing=line_spacing,
    ):
        tags = rf"{{\an7\q2\fs{size}\pos({x:.2f},{y:.2f})\clip({clip})}}"
        yield word, tags, text


def _maximum_word_size(ink_bounds, width: int) -> int | float:
    widest = max(bounds[2] - bounds[0] for bounds in ink_bounds)
    scaled_width = width * _JUSTIFY_MEASURE_SIZE
    if scaled_width >= widest:
        return scaled_width // widest
    # Keep the whole word visible when even the smallest integer font size is too wide.
    return max(1, scaled_width * 1000 // widest) / 1000


def _fit_justified_phrase(
    phrase, ink, font_size: int, box: tuple[int, int, int, int],
    ink_bounds, vertical_ink: tuple[int, int], line_spacing: float, *, padding: int = 5, mixed: bool = False,
) -> int | float:
    left, top, right, bottom = box
    edge_pad = 2 * _caption_inset(box, padding)
    width, height = max(1, right - left - edge_pad), max(1, bottom - top - edge_pad)
    ink_height = (vertical_ink[1] - vertical_ink[0]) / _JUSTIFY_MEASURE_SIZE

    def fits(size):
        rows = _justified_rows(phrase, ink, size, width, mixed=mixed)
        return ((len(rows) - 1) * line_spacing + ink_height) * size <= height

    return _fit_caption_size(min(font_size, _maximum_word_size(ink_bounds, width)), fits)


def _fit_caption_size(size, fits):
    if fits(size):
        return size
    if size >= 1 and fits(1):
        low, high = 1, math.floor(size)
        while low < high:
            middle = (low + high + 1) // 2
            if fits(middle):
                low = middle
            else:
                high = middle - 1
        return low
    low, high = 1, min(1000, max(1, math.floor(size * 1000)))
    while low < high:
        middle = (low + high + 1) // 2
        if fits(middle / 1000):
            low = middle
        else:
            high = middle - 1
    return low / 1000


def _effect_inset(appearance: CaptionAppearance, size: int, box: tuple[int, int, int, int]) -> int:
    left, top, right, bottom = box
    outline = appearance.outline
    shadow = appearance.shadow + 2 * appearance.shadow_softness if appearance.shadow else 0
    motion = {"slide": 0.22, "blur": 0.18}.get(appearance.motion, 0)
    spill = outline + max(shadow, 2 * appearance.glow, motion)
    limit = (min(right - left, bottom - top) - 2) // 4
    return max(5, math.ceil(min(size * spill + 2, limit)))


def _ass_color(color: str) -> str:
    return f"&H{color[5:7]}{color[3:5]}{color[1:3]}&"


def _ass_tracking(size, tracking):
    return rf"\fsp{size * tracking:.2f}" if tracking else ""


def _styled_caption_layers(x, y, *, size, clip, appearance, age, fill, raster_limit=1920):
    progress = min(1, max(0, age / appearance.motion_duration))
    eased = 1 - (1 - progress) ** 3
    remaining = 1 - eased
    opacity = 1.0
    scale = 1.0
    softness = 0.0
    if appearance.motion != "none":
        opacity = eased
        if appearance.motion == "pop":
            scale = 1 - 0.22 * remaining
        elif appearance.motion == "slide":
            y += size * 0.22 * remaining
        elif appearance.motion == "blur":
            softness = size * 0.09 * remaining
    if opacity <= 0:
        return

    # libass applies the horizontal scale to both glyphs and spacing.
    glyph = (
        rf"\an7\q2\fs{size}\fscx{100 * appearance.stretch_x * scale:.2f}"
        rf"\fscy{100 * appearance.stretch_y * scale:.2f}{_ass_tracking(size, appearance.tracking)}\clip({clip})"
    )
    outline = min(raster_limit, size * appearance.outline * scale)

    def tags(at_x, at_y, color, edge, border, blur, alpha):
        opacity_hex = f"{round(255 * (1 - alpha)):02X}"
        return (
            rf"{{{glyph}\pos({at_x:.2f},{at_y:.2f})\1c{_ass_color(color)}\3c{_ass_color(edge)}"
            rf"\bord{min(border, raster_limit):.2f}\blur{min(blur, raster_limit):.2f}\alpha&H{opacity_hex}&}}"
        )

    if appearance.glow:
        width = size * appearance.glow
        yield 0, tags(x, y, appearance.glow_color, appearance.glow_color,
                      outline + 0.55 * width, softness + 0.75 * width, opacity * 0.75)
    if appearance.shadow:
        angle = math.radians(appearance.shadow_angle)
        distance = min(raster_limit, size * appearance.shadow)
        yield 1, tags(x + distance * math.cos(angle), y + distance * math.sin(angle),
                      appearance.shadow_color, appearance.shadow_color, outline,
                      softness + size * appearance.shadow_softness, opacity * 0.72)
    yield 2, tags(x, y, fill, appearance.outline_color, outline, softness, opacity)


def _animation_until(appearance, onset, stop):
    if appearance.motion == "none":
        return onset
    return onset + math.ceil(min(appearance.motion_duration, (stop - onset) / FPS) * FPS)


def _caption_raster_limit(box):
    return max(box[2] - box[0], box[3] - box[1])


def _caption_appearance_for_render(settings, width, height):
    appearance = CaptionAppearance.read(settings)
    if appearance is None:
        return None
    # Measured glyphs and styles ultimately occupy a finite raster. Keep the
    # authored values, but avoid producing an unbounded libass measurement canvas.
    extent = max(width, height)
    stretch_limit = max(1, extent / _JUSTIFY_MEASURE_SIZE)
    stretch_x = min(appearance.stretch_x, stretch_limit)
    return replace(
        appearance, size=min(appearance.size, extent * 100),
        tracking=min(appearance.tracking, extent / (_JUSTIFY_MEASURE_SIZE * stretch_x)),
        stretch_x=stretch_x, stretch_y=min(appearance.stretch_y, stretch_limit),
        shadow_angle=appearance.shadow_angle % 360,
    )


def _caption_line_spacing(settings, box, override=None):
    # Beyond this pitch even a one-thousandth-pixel font clears the raster.
    value = settings.get("lineSpacing", DEFAULT_LINE_SPACING) if override is None else override
    return min(value, _caption_raster_limit(box) * 1000)


def _styled_caption_events(phrase, next_start, settings, ink, font_size, box, appearance):
    mode = settings["captions"]
    layout = settings.get("layout", "center")
    position = settings.get("position", "bottom")
    spacing = _caption_line_spacing(settings, box) * appearance.stretch_y
    starts, intervals = _caption_timing(phrase, next_start, mode)
    if not intervals:
        return
    ink_bounds = [ink[text] for word in phrase for text in word.text.split()]
    vertical_ink = min(bounds[1] for bounds in ink_bounds), max(bounds[3] for bounds in ink_bounds)
    padding = _effect_inset(appearance, font_size, box)
    size = _fit_justified_phrase(phrase, ink, font_size, box, ink_bounds, vertical_ink, spacing, padding=padding)
    clip = ",".join(str(edge) for edge in box)
    onsets = dict(zip((word.index for word in phrase), starts))
    raster_limit = _caption_raster_limit(box)
    for first, stop, count in intervals:
        if mode == "single":
            visible = phrase[count - 1:count]
        elif mode == "reveal" and layout == "justify":
            visible = phrase[:count]
        else:
            visible = phrase
        glyphs = _caption_positions(
            visible, ink, size, box, position, vertical_ink, layout=layout,
            line_spacing=spacing, padding=padding,
        )
        for word, text, x, y in glyphs:
            onset = onsets[word.index]
            if mode == "reveal" and onset > first:
                continue
            fill = "#ffffff" if mode == "karaoke" and onset > first else settings["accent"]
            motion_start = onset if mode in {"single", "reveal"} else starts[0]
            settled = max(first, min(stop, _animation_until(appearance, motion_start, stop)))
            animation_intervals = [(frame, frame + 1) for frame in range(first, settled)]
            if settled < stop:
                animation_intervals.append((settled, stop))
            for frame, delay in animation_intervals:
                age = (frame - motion_start) / FPS
                for layer, tags in _styled_caption_layers(
                    x, y, size=size, clip=clip, appearance=appearance, age=age, fill=fill, raster_limit=raster_limit,
                ):
                    yield _dialogue(_ass_frame_time(frame), _ass_frame_time(delay), tags + text, layer)


def _default_caption_viewport(width: int, height: int, vertical: bool) -> tuple[int, int, int, int]:
    if vertical:
        return 230, 490, 850, 1430
    margin_x, margin_y = round(width * 0.09), round(height * 0.13)
    return margin_x, margin_y, width - margin_x, height - margin_y


def _subtitle_box(width, height, vertical, canvas, canvas_origin, padding):
    if canvas is not None and canvas_origin is None:
        return padding, padding, canvas[0] - padding, canvas[1] - padding
    origin_x, origin_y = canvas_origin or (0, 0)
    left, top, right, bottom = _default_caption_viewport(width, height, vertical)
    return left - origin_x, top - origin_y, right - origin_x, bottom - origin_y


@dataclass(frozen=True)
class _WordLook:
    font: str
    bold: int
    accent: str
    appearance: CaptionAppearance | None
    size_ratio: float
    texture: tuple[int, int]
    paragraph: tuple[str | None, float | None]

    @property
    def ink_geometry(self):
        return _ink_geometry(self.font, self.bold, self.appearance)


_ADDITIONAL_WORD_STYLE_DEFAULTS = {
    "font": "default", "letterCase": "original", "accent": "#FDE047", "textBlur": 0, "textGrain": 0,
}


def _word_appearance_fields(settings):
    # Resolve defaults even for a legacy project that still uses simple rendering.
    return CaptionAppearance.read({**settings, "captions": "single"})


def _has_word_style_change(settings, words):
    base = _word_appearance_fields(settings)
    for word in words:
        override = word.get("styleOverride")
        if not override:
            continue
        if "layout" in override or "lineSpacing" in override:
            # An explicit value can start a block even when it equals the project value.
            return True
        if any(name in override and override[name] != settings.get(name, default)
               for name, default in _ADDITIONAL_WORD_STYLE_DEFAULTS.items()):
            return True
        if _word_appearance_fields({**settings, **override}) != base:
            return True
    return False


def _read_word_look(settings, override, project_appearance, project_size, width, height):
    effective = {**settings, **override}
    font = normalize_font_family(effective.get("font") or "default")
    appearance = _caption_appearance_for_render(effective, width, height)
    if project_appearance is None and _word_appearance_fields(effective) == _word_appearance_fields(settings):
        appearance = None
    return _WordLook(
        "Arial" if font == "default" else font, -1 if font == "default" else 0,
        effective["accent"], appearance, (appearance.size if appearance else 1) / project_size,
        (effective.get("textBlur", 0), effective.get("textGrain", 0)),
        (override.get("layout"), override.get("lineSpacing")),
    )


@dataclass(frozen=True)
class _CaptionParagraph:
    words: list[_CaptionWord]
    layout: str
    spacing: float


def _paragraph_caption_blocks(phrase, looks, settings, box, mode):
    def paragraph(word):
        return looks[word.index].paragraph

    if not any(paragraph(word) != (None, None) for word in phrase):
        return None
    groups = ((paragraph(word), [word]) for word in phrase) if mode == "single" else groupby(phrase, paragraph)
    blocks = []
    for (layout, spacing), run in groups:
        words = list(run)
        scale = max(
            look.size_ratio * (look.appearance.stretch_y if look.appearance else 1)
            for look in (looks[word.index] for word in words)
        )
        blocks.append(_CaptionParagraph(
            words, layout or settings.get("layout", "center"), _caption_line_spacing(settings, box, spacing) * scale,
        ))
    return blocks


def _visible_caption_blocks(blocks, mode, count):
    if mode == "single":
        return blocks[count - 1:count]
    if mode != "reveal":
        return blocks
    visible = []
    for block in blocks:
        if count <= 0:
            break
        visible.append(replace(block, words=block.words[:count]) if block.layout == "justify" else block)
        count -= len(block.words)
    return visible


def _caption_block_rows(blocks, ink, size, width):
    return [(block, _justified_rows(block.words, ink, size, width, mixed=True)) for block in blocks]


def _caption_block_row_span(wrapped):
    # The preceding row's spacing determines each transition, including between blocks.
    last_block, last_rows = wrapped[-1]
    return sum(len(rows) * block.spacing for block, rows in wrapped[:-1]) + (len(last_rows) - 1) * last_block.spacing


def _fit_caption_blocks(blocks, ink, font_size, box, ink_bounds, vertical_ink, padding, mode):
    left, top, right, bottom = box
    edge_pad = 2 * _caption_inset(box, padding)
    width, height = max(1, right - left - edge_pad), max(1, bottom - top - edge_pad)
    ink_height = (vertical_ink[1] - vertical_ink[0]) / _JUSTIFY_MEASURE_SIZE

    def fits(size):
        wrapped = _caption_block_rows(blocks, ink, size, width)
        span = (max((len(rows) - 1) * block.spacing for block, rows in wrapped) if mode == "single"
                else _caption_block_row_span(wrapped))
        return (span + ink_height) * size <= height

    return _fit_caption_size(min(font_size, _maximum_word_size(ink_bounds, width)), fits)


def _caption_block_positions(blocks, ink, size, box, position, vertical_ink, padding):
    left, top, right, bottom = box
    inset = _caption_inset(box, padding)
    left, right = left + inset, right - inset
    wrapped = _caption_block_rows(blocks, ink, size, right - left)
    y = _caption_baseline(top + inset, bottom - inset, size, vertical_ink, _caption_block_row_span(wrapped) * size, position)
    for block, rows in wrapped:
        direction = _caption_direction(block.words)
        for index, row in enumerate(rows):
            yield from _caption_row_positions(row, size, left, right, y, block.layout, first=index == 0, direction=direction)
            y += block.spacing * size


def _mixed_caption_events(phrase, next_start, settings, ink, font_size, box, looks, font_styles):
    mode = settings["captions"]
    starts, intervals = _caption_timing(phrase, next_start, mode)
    if not intervals:
        return
    layout = settings.get("layout", "center")
    position = settings.get("position", "bottom")
    phrase_looks = [looks[word.index] for word in phrase]
    ink_bounds = [ink[word.index, text] for word in phrase for text in word.text.split()]
    vertical_ink = min(bounds[1] for bounds in ink_bounds), max(bounds[3] for bounds in ink_bounds)
    padding = max(
        _effect_inset(look.appearance, font_size * look.size_ratio, box) if look.appearance else 5
        for look in phrase_looks
    )
    blocks = _paragraph_caption_blocks(phrase, looks, settings, box, mode)
    if blocks:
        size = _fit_caption_blocks(blocks, ink, font_size, box, ink_bounds, vertical_ink, padding, mode)
    else:
        spacing = _caption_line_spacing(settings, box) * max(
            look.size_ratio * (look.appearance.stretch_y if look.appearance else 1) for look in phrase_looks
        )
        size = _fit_justified_phrase(
            phrase, ink, font_size, box, ink_bounds, vertical_ink, spacing, mixed=True, padding=padding,
        )
    clip = ",".join(str(edge) for edge in box)
    raster_limit = _caption_raster_limit(box)
    onsets = dict(zip((word.index for word in phrase), starts))
    for first, stop, count in intervals:
        if blocks:
            visible_blocks = _visible_caption_blocks(blocks, mode, count)
            glyphs = _caption_block_positions(visible_blocks, ink, size, box, position, vertical_ink, padding)
        else:
            if mode == "single":
                visible = phrase[count - 1:count]
            elif mode == "reveal" and layout == "justify":
                visible = phrase[:count]
            else:
                visible = phrase
            glyphs = _caption_positions(
                visible, ink, size, box, position, vertical_ink, layout=layout,
                line_spacing=spacing, mixed=True, padding=padding,
            )
        for word, text, x, y in glyphs:
            onset = onsets[word.index]
            if mode == "reveal" and onset > first:
                continue
            look = looks[word.index]
            style = font_styles[look.font, look.bold]
            fill = "#ffffff" if mode == "karaoke" and onset > first else look.accent
            word_size = max(0.001, round(size * look.size_ratio, 3))
            appearance = look.appearance
            if not appearance:
                tags = rf"{{\an7\q2\fs{word_size}\pos({x:.2f},{y:.2f})\clip({clip})\1c{_ass_color(fill)}}}"
                yield look.texture, _dialogue(_ass_frame_time(first), _ass_frame_time(stop), tags + text, 2, style=style)
                continue
            motion_start = onset if mode in {"single", "reveal"} else starts[0]
            settled = max(first, min(stop, _animation_until(appearance, motion_start, stop)))
            animation_intervals = [(frame, frame + 1) for frame in range(first, settled)]
            if settled < stop:
                animation_intervals.append((settled, stop))
            for frame, end in animation_intervals:
                for layer, tags in _styled_caption_layers(
                    x, y, size=word_size, clip=clip, appearance=appearance, age=(frame - motion_start) / FPS,
                    fill=fill, raster_limit=raster_limit,
                ):
                    yield look.texture, _dialogue(
                        _ass_frame_time(frame), _ass_frame_time(end), tags + text, layer, style=style,
                    )


def _mixed_subtitle_layers(
    words, duration, settings, width, height, *, canvas=None, canvas_origin=None, padding=0, font_directory=None,
):
    phrases = _caption_phrases(words, duration, settings)
    if not phrases:
        return {}
    base = _caption_appearance_for_render(settings, width, height)
    project_size = base.size if base else 1
    font_size = round(min(width, height) * (0.082 if settings["captions"] in {"reveal", "single"} else 0.056)
                      * project_size)
    box = _subtitle_box(width, height, settings["aspect"] == "9:16", canvas, canvas_origin, padding)
    looks = {
        word.index: _read_word_look(settings, words[word.index].get("styleOverride", {}), base, project_size, width, height)
        for phrase in phrases for word in phrase
    }
    # A separated word should leave unrelated phrases on their usual renderer.
    project_indices = {
        index for index, phrase in enumerate(phrases)
        if not _has_word_style_change(settings, (words[word.index] for word in phrase))
    }
    project_subtitles = _subtitle_style_and_events(
        phrases, duration, settings, width, height, canvas=canvas, canvas_origin=canvas_origin, padding=padding,
        indices=project_indices, font_directory=font_directory,
    ) if project_indices else None
    width, height = canvas or (width, height)
    samples = {
        (word.index, text): (text, looks[word.index].ink_geometry)
        for index, phrase in enumerate(phrases) if index not in project_indices
        for word in phrase for text in word.text.split()
    }
    measured = _measure_caption_samples(samples.values(), font_directory=font_directory) if samples else {}
    ink = {key: tuple(edge * looks[key[0]].size_ratio for edge in measured[sample])
           for key, sample in samples.items()}

    fonts = dict.fromkeys((look.font, look.bold) for look in looks.values())
    font_styles = {font: f"Lyrics{index}" for index, font in enumerate(fonts)}
    styles = [
        f"Style: {name},{font},{font_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,"
        f"{bold},0,0,0,100,100,0,0,1,4,1,7,0,0,0,1"
        for (font, bold), name in font_styles.items()
    ]
    # The texture filters operate on complete alpha layers. Draw each distinct pair
    # in the order it first appears without repeating caption layout or timing.
    events = {look.texture: [] for look in looks.values()}
    if project_subtitles:
        style, lines = project_subtitles
        styles.append(style)
        texture = settings.get("textBlur", 0), settings.get("textGrain", 0)
        events.setdefault(texture, []).extend(lines)
    for index, phrase in enumerate(phrases):
        if index in project_indices:
            continue
        next_start = phrases[index + 1][0].start if index + 1 < len(phrases) else duration
        if phrase[-1].start > next_start:
            raise ValueError("A word starts after the next lyric line begins. Check its timing.")
        for texture, event in _mixed_caption_events(phrase, next_start, settings, ink, font_size, box, looks, font_styles):
            events[texture].append(event)
    return {
        texture: _ass_filter(_ass_script(width, height, *styles) + lines, font_directory)
        for texture, lines in events.items() if lines
    }


def _subtitle_filter(
    words: list[dict],
    duration: float,
    settings: dict,
    width: int,
    height: int,
    *,
    canvas: tuple[int, int] | None = None,
    canvas_origin: tuple[int, int] | None = None,
    padding: int = 0,
    font_directory: Path | None = None,
) -> str:
    mode = settings["captions"]
    if mode == "off":
        return ""
    phrases = _caption_phrases(words, duration, settings)
    if not phrases:
        return ""
    style, lines = _subtitle_style_and_events(
        phrases, duration, settings, width, height, canvas=canvas, canvas_origin=canvas_origin, padding=padding,
        font_directory=font_directory,
    )
    play_width, play_height = canvas or (width, height)
    return _ass_filter(_ass_script(play_width, play_height, style) + lines, font_directory)


def _subtitle_style_and_events(
    phrases, duration, settings, width, height, *, canvas=None, canvas_origin=None, padding=0, indices=None,
    font_directory=None,
):
    mode = settings["captions"]
    vertical = settings["aspect"] == "9:16"
    karaoke = mode == "karaoke"
    reveal = mode == "reveal"
    appearance = _caption_appearance_for_render(settings, width, height)
    layout = settings.get("layout", "center")
    justify = layout == "justify"
    line_spacing = settings.get("lineSpacing")
    positioned = justify or line_spacing is not None
    if line_spacing is None:
        line_spacing = DEFAULT_LINE_SPACING
    accent = settings["accent"]
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", accent):
        raise ValueError("Choose a caption accent in the form #RRGGBB.")
    red, green, blue = accent[1:3], accent[3:5], accent[5:7]
    primary = f"&H00{blue}{green}{red}"
    secondary = "&H00FFFFFF"
    position = settings.get("position", "bottom")
    horizontal = _CAPTION_LAYOUT[layout]
    alignment = _CAPTION_ALIGNMENT[position] + horizontal
    custom_font = normalize_font_family(settings.get("font") or "default")
    if custom_font == "default":
        custom_font = ""
    font_family = custom_font or "Arial"
    bold = 0 if custom_font else -1
    font_size = round(min(width, height) * (0.082 if reveal or mode == "single" else 0.056)
                      * (appearance.size if appearance else 1))
    box = _subtitle_box(width, height, vertical, canvas, canvas_origin, padding)
    line_spacing = _caption_line_spacing(settings, box)
    if canvas:
        width, height = canvas
    custom_canvas = canvas is not None and canvas_origin is None
    placement = ""
    left, caption_top, right, caption_bottom = box
    if custom_canvas:
        margin_left = margin_right = vertical_margin = padding
    else:
        margin_left, margin_right = left, width - right
        vertical_margin = caption_top
        if position == "bottom":
            vertical_margin = height - caption_bottom
        if vertical and position == "middle":
            vertical_margin = 0
            anchor = (left, (right + left) // 2, right)[horizontal + 1]
            placement = rf"{{\pos({anchor},{(caption_top + caption_bottom) // 2})}}"
    available_height = caption_bottom - caption_top
    style = (
        f"Style: Lyrics,{font_family},{font_size},{primary},{secondary},&H00000000,&H00000000,"
        f"{bold},0,0,0,100,100,0,0,1,4,1,{alignment},{margin_left},"
        f"{margin_right},{vertical_margin},1"
    )
    selected = [(index, phrase) for index, phrase in enumerate(phrases) if indices is None or index in indices]
    ink = (_measure_word_ink([phrase for _, phrase in selected], font_family, bold, appearance,
                             font_directory=font_directory)
           if positioned or reveal or appearance else {})
    events = []
    for index, phrase in selected:
        next_start = phrases[index + 1][0].start if index + 1 < len(phrases) else duration
        if phrase[-1].start > next_start:
            raise ValueError("A word starts after the next lyric line begins. Check its timing.")
        if appearance:
            events.extend(_styled_caption_events(
                phrase, next_start, settings, ink, font_size, box, appearance,
            ))
            continue
        starts, intervals = _caption_timing(phrase, next_start, mode)
        if not intervals:
            continue
        if positioned:
            ink_bounds = [ink[text] for word in phrase for text in word.text.split()]
            vertical_ink = (min(bounds[1] for bounds in ink_bounds), max(bounds[3] for bounds in ink_bounds))
            fitted_size = _fit_justified_phrase(phrase, ink, font_size, box, ink_bounds, vertical_ink, line_spacing)
            fixed_texts = None if justify and reveal else list(_justified_event_texts(
                phrase, ink, fitted_size, box, position, vertical_ink, layout=layout, line_spacing=line_spacing,
            ))
            onsets = dict(zip((word.index for word in phrase), starts))
            for first, stop, count in intervals:
                start, end = _ass_frame_time(first), _ass_frame_time(stop)
                texts = fixed_texts
                if texts is None:
                    texts = _justified_event_texts(
                        phrase[:count], ink, fitted_size, box, position, vertical_ink, line_spacing=line_spacing,
                    )
                for word, tags, text in texts:
                    if onsets[word.index] > first:
                        if reveal:
                            continue
                        if karaoke:
                            tags += r"{\1c&HFFFFFF&}"
                    events.append(_dialogue(start, end, tags + text))
            continue
        event_style = placement
        has_row_break = any(word.break_before for word in phrase[1:])
        if vertical or reveal or custom_canvas or has_row_break:
            inset = 4 if custom_canvas else 24
            inner_width = max(1, width - margin_left - margin_right - inset)
            fitted_size = _phrase_size(
                phrase, font_size,
                inner_width,
                max(1, available_height - inset),
                fit_box=custom_canvas or has_row_break,
            )
            if reveal:
                ink_bounds = [ink[text] for word in phrase for text in word.text.split()]
                fitted_size = min(fitted_size, _maximum_word_size(ink_bounds, inner_width))
            if fitted_size != font_size:
                event_style += rf"{{\fs{fitted_size}}}"
        tokens = [
            ("" if index == 0 else r"\N" if word.break_before else " ", word.text)
            for index, word in enumerate(phrase)
        ]
        # Keep the full line's wrapping, with future words hidden or in the karaoke color.
        pending = r"{\alpha&HFF&}" if reveal else r"{\1c&HFFFFFF&}"
        for first, stop, count in intervals:
            text = "".join(
                separator + (pending if index == count else "") + token
                for index, (separator, token) in enumerate(tokens)
            )
            events.append(_dialogue(_ass_frame_time(first), _ass_frame_time(stop), event_style + text))
    return style, events


def _texture_sigma(width, height, strength):
    unit = min(8, min(width, height) / 24) / 100
    return min(strength, 1024 / unit) * unit


def _caption_box(
    lyric_box: dict | None, width: int, height: int, *, blur=0,
) -> tuple[int, int, int, int]:
    if lyric_box is not None:
        x, y = lyric_box["x"], lyric_box["y"]
        box_width, box_height = lyric_box["width"], lyric_box["height"]
        if not (
            0 <= x < x + box_width <= 1 + 1e-9
            and 0 <= y < y + box_height <= 1 + 1e-9
        ):
            raise ValueError("Keep the lyric box inside the video frame.")
        left, top = x * width, y * height
        right, bottom = (x + box_width) * width, (y + box_height) * height
        # Keep the composited pixels inside the authored box when fitting the chroma grid.
        left, top = math.ceil((left - 1e-8) / 2) * 2, math.ceil((top - 1e-8) / 2) * 2
        right, bottom = math.floor((right + 1e-8) / 2) * 2, math.floor((bottom + 1e-8) / 2) * 2
    else:
        left, top, right, bottom = _default_caption_viewport(width, height, (width, height) == _DIMENSIONS["9:16"])
        # Leave room for blur outside the canonical viewport. Only the outer layer is chroma-aligned.
        sigma = _texture_sigma(right - left, bottom - top, max(blur, 100))
        padding = math.ceil(3 * sigma) + 6
        left, top = max(0, (left - padding) // 2 * 2), max(0, (top - padding) // 2 * 2)
        right, bottom = min(width, (right + padding + 1) // 2 * 2), min(height, (bottom + padding + 1) // 2 * 2)

    box_width, box_height = right - left, bottom - top
    if min(box_width, box_height) < 2:
        raise ValueError("The lyric box must cover at least two video pixels in each direction.")
    return left, top, box_width, box_height


def _caption_filters(
    video_filter: str, words: list[dict], duration: float, settings: dict, width: int, height: int,
    *, font_directory: Path | None = None,
) -> list[str]:
    if settings["captions"] == "off" or not words:
        return [f"{video_filter}[picture]"]
    if any(word.get("styleOverride") for word in words) and _has_word_style_change(settings, words):
        return _mixed_caption_filters(video_filter, words, duration, settings, width, height, font_directory=font_directory)
    lyric_box = settings.get("lyricBox")
    blur, grain = settings.get("textBlur", 0), settings.get("textGrain", 0)
    if lyric_box is None and not blur and not grain:
        subtitles = _subtitle_filter(words, duration, settings, width, height, font_directory=font_directory)
        if subtitles:
            video_filter += f",{subtitles}"
        return [f"{video_filter}[picture]"]

    left, top, box_width, box_height = _caption_box(lyric_box, width, height, blur=blur)
    short_side = min(box_width, box_height)
    blur_limit = min(8, short_side / 24)
    padding = min(max(10, math.ceil(3 * blur_limit) + 6), (short_side - 2) // 4) if lyric_box is not None else 0
    subtitles = _subtitle_filter(
        words, duration, settings, width, height, canvas=(box_width, box_height),
        canvas_origin=(left, top) if lyric_box is None else None, padding=padding, font_directory=font_directory,
    )
    if not subtitles:
        return [f"{video_filter}[picture]"]

    layer = _caption_layer(subtitles, box_width, box_height, duration, blur, grain)
    return [
        f"{video_filter}[footage]", f"{layer}[lyrics]",
        f"[footage][lyrics]overlay=x={left}:y={top}:format=yuv420:"
        "alpha=straight:eof_action=pass:repeatlast=0[picture]",
    ]


def _caption_layer(subtitles, width, height, duration, blur, grain):
    layer = [
        f"color=black@0:s={width}x{height}:r={FPS}:d={duration:.9f}",
        "format=rgba", f"{subtitles}:alpha=1", "format=gbrap",
    ]
    if blur:
        # Blur the premultiplied glyph color and its alpha together for soft, clean edges.
        sigma = _texture_sigma(width, height, blur)
        layer.append(f"gblur=sigma={sigma:.3f}:steps=2")
    layer.extend(["unpremultiply=inplace=1:planes=7", "format=yuva420p"])
    if grain:
        # Grain on luma leaves the text mask intact and cannot add noise to the original picture.
        strength = max(1, round(min(grain, 100 / 0.6) * 0.6))
        layer.append(f"noise=c0s={strength}:c0f=t+u:c0_seed=420")
    return ",".join(layer)


def _mixed_caption_filters(video_filter, words, duration, settings, width, height, *, font_directory=None):
    lyric_box = settings.get("lyricBox")
    overrides = [word.get("styleOverride", {}) for word in words]
    blur = max(override.get("textBlur", settings.get("textBlur", 0)) for override in overrides)
    grain = any(override.get("textGrain", settings.get("textGrain", 0)) for override in overrides)
    if lyric_box is None and not blur and not grain:
        subtitles = _mixed_subtitle_layers(
            words, duration, settings, width, height, font_directory=font_directory,
        ).get((0, 0))
        return [f"{video_filter},{subtitles}[picture]" if subtitles else f"{video_filter}[picture]"]

    left, top, box_width, box_height = _caption_box(lyric_box, width, height, blur=blur)
    short_side = min(box_width, box_height)
    blur_limit = min(8, short_side / 24)
    padding = min(max(10, math.ceil(3 * blur_limit) + 6), (short_side - 2) // 4) if lyric_box is not None else 0
    subtitles = _mixed_subtitle_layers(
        words, duration, settings, width, height, canvas=(box_width, box_height),
        canvas_origin=(left, top) if lyric_box is None else None, padding=padding, font_directory=font_directory,
    )
    if not subtitles:
        return [f"{video_filter}[picture]"]

    graph = [f"{video_filter}[footage]"]
    picture = "footage"
    for index, ((blur, grain), text) in enumerate(subtitles.items()):
        lyrics = f"wordLyrics{index}"
        result = "picture" if index + 1 == len(subtitles) else f"styledPicture{index}"
        graph.append(f"{_caption_layer(text, box_width, box_height, duration, blur, grain)}[{lyrics}]")
        graph.append(f"[{picture}][{lyrics}]overlay=x={left}:y={top}:format=yuv420:"
                     f"alpha=straight:eof_action=pass:repeatlast=0[{result}]")
        picture = result
    return graph


def _gap_frame_expression(gaps):
    # Use the sorted starts to keep FFmpeg's expression depth logarithmic.
    if len(gaps) == 1:
        first, last = gaps[0]
        return f"between(n,{first},{last - 1})"
    split = len(gaps) // 2
    left, right = _gap_frame_expression(gaps[:split]), _gap_frame_expression(gaps[split:])
    return f"if(lt(n,{gaps[split][0]}),{left},{right})"


def _write_caption_manifest(manifest, frames, target_frames, width, height):
    if not isinstance(frames, list) or not 1 <= len(frames) <= target_frames:
        raise ValueError("Send at least the first preview caption frame for this export.")
    states = []
    previous = -1
    signature = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    dimensions = width.to_bytes(4, "big") + height.to_bytes(4, "big")
    # A single alpha-enabled, 8-bit PNG is expected per state.
    expected_header = signature + dimensions + b"\x08\x06"
    for state in frames:
        if not isinstance(state, (list, tuple)) or len(state) != 2:
            raise ValueError("Each preview caption state needs a frame number and an image.")
        frame, filename = state
        if (type(frame) is not int or not previous < frame < target_frames
                or (previous == -1 and frame != 0)):
            raise ValueError("Preview caption frames must start at zero and increase within the export.")
        if not isinstance(filename, (str, Path)):
            raise ValueError("Choose a local PNG image for each preview caption frame.")
        source = Path(filename)
        if not source.is_absolute() or source.suffix.lower() != ".png":
            raise ValueError("Choose a local PNG image for each preview caption frame.")
        source = _local_path(source)
        with source.open("rb") as file:
            if file.read(len(expected_header)) != expected_header:
                raise ValueError("Preview caption images must be RGBA PNGs at the export frame size.")
        path = source.as_posix()
        if "\r" in path or "\n" in path:
            raise ValueError("Preview caption image paths cannot contain newlines.")
        quoted = path.replace("'", "'\\''")
        # Measure each absolute position once so concat's microsecond clock cannot accumulate rounding errors.
        timestamp = (frame * 1_000_000 + FPS // 2) // FPS
        states.append((timestamp, quoted))
        previous = frame

    end = (target_frames * 1_000_000 + FPS // 2) // FPS
    lines = ["ffconcat version 1.0"]
    for (timestamp, path), (following, _) in pairwise([*states, (end, None)]):
        seconds, microseconds = divmod(following - timestamp, 1_000_000)
        lines.extend((f"file '{path}'", f"option framerate {FPS}", f"duration {seconds}.{microseconds:06d}"))
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def render_video(
    audio: Path,
    audio_start: float,
    duration: float,
    cuts: list[dict],
    words: list[dict],
    settings: dict,
    output: Path,
    *,
    caption_frames: list | None = None,
) -> None:
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("The excerpt needs a positive duration.")
    target_frames = _frame_count(duration)
    if not cuts or target_frames < 1:
        raise ValueError("Add at least one cut covering the excerpt.")
    audio_duration = duration
    duration = target_frames / FPS
    width, height = _DIMENSIONS[settings["aspect"]]
    fill = settings["framing"] == "fill"
    scale_mode = "increase" if fill else "decrease"
    resize = (
        f"crop={width}:{height}" if fill
        else f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2"
    )
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
        "-filter_complex_threads", "2", "-progress", "pipe:1",
    ]
    filters = []
    gaps = []
    media_inputs = 0
    current_frame = 0
    project_look = settings.get("footageLook", {})
    has_clip_looks = any("footageLook" in cut for cut in cuts)
    for index, cut in enumerate(cuts):
        start_frame = _frame_count(cut["start"])
        end_frame = _frame_count(cut["end"])
        source_start = cut["source_start"]
        if start_frame != current_frame or not start_frame < end_frame <= target_frames:
            raise ValueError(f"Cut {index + 1} must join the previous cut and stay inside the excerpt.")
        if not math.isfinite(source_start) or source_start < 0:
            raise ValueError(f"Cut {index + 1} needs a nonnegative source in-point.")
        frames = end_frame - start_frame
        current_frame = end_frame
        if cut["file"] is None:
            if source_start:
                raise ValueError(f"Gap {index + 1} cannot have a source in-point.")
            filters.append(f"color=black:s={width}x{height}:r={FPS},format=yuv420p,trim=end_frame={frames}[cut{index}]")
            gaps.append((start_frame, end_frame))
            continue
        command.extend([
            "-protocol_whitelist", "file", "-threads", "2", "-ss", f"{source_start:.9f}",
            "-noaccurate_seek", "-i", str(_local_path(Path(cut["file"]))),
        ])
        # Keep keyframe preroll long enough for a last-frame clone to seed a tail seek.
        # Dropping negative timestamps still selects the same in-point for ordinary cuts.
        grade = ""
        if has_clip_looks:
            look = cut.get("footageLook", project_look)
            # Match the limited-range black gaps even when source clips use full range.
            grade = "," + ",".join([*footage_filters(look, width, height), "scale=iw:ih:out_range=tv"])
        filters.append(
            f"[{media_inputs}:V:0]tpad=stop_mode=clone:stop=1,trim=start_pts=0,setpts=PTS-STARTPTS,fps={FPS},"
            f"scale={width}:{height}:force_original_aspect_ratio={scale_mode}:"
            f"force_divisible_by=2:reset_sar=1,{resize},format=yuv420p,"
            f"tpad=stop_mode=clone:stop_duration={frames / FPS:.9f},"
            f"trim=end_frame={frames}{grade}[cut{index}]"
        )
        media_inputs += 1
    if current_frame != target_frames:
        raise ValueError("The last cut must reach the end of the excerpt.")
    if not math.isfinite(audio_start) or audio_start < 0:
        raise ValueError("The song needs a nonnegative source in-point.")
    command.extend([
        "-protocol_whitelist", "file", "-ss", f"{audio_start:.9f}",
        "-i", str(_local_path(audio)),
    ])
    video_inputs = "".join(f"[cut{index}]" for index in range(len(cuts)))
    # Concat can give a one-frame cut and its successor the same timestamp.
    # Each cut already supplied its frames, so index them on the output grid.
    video_filter = f"{video_inputs}concat=n={len(cuts)}:v=1:a=0,settb=1/{FPS},setpts=N"
    look_filters = footage_filters(project_look, width, height) if media_inputs and not has_clip_looks else []
    if look_filters:
        video_filter += "," + ",".join(look_filters)
        if gaps:
            # Keep the same effect clock and match drawbox's black to the output color range.
            video_filter += (",scale=iw:ih:out_range=tv,"
                             f"drawbox=color=black:t=fill:enable='{_gap_frame_expression(gaps)}'")
    # A rounded-up picture can outlast Out. Fill that tail with silence rather than the next beat.
    trim_source = f"atrim=end={audio_duration:.9f}," if audio_duration < duration else ""
    audio_filter = (f"[{media_inputs}:a:0]{trim_source}aresample=48000:async=1:first_pts=0,"
                    f"apad,atrim=duration={duration:.9f}[sound]")
    output = Path(output).resolve()
    with ExitStack() as resources:
        font_directory = None
        if caption_frames is None:
            font_directory = resources.enter_context(_caption_font_directory(words, settings))
            filters.extend(_caption_filters(
                video_filter, words, duration, settings, width, height, font_directory=font_directory,
            ))
        else:
            folder = resources.enter_context(TemporaryDirectory(prefix="preview-captions-", dir=output.parent))
            manifest = Path(folder) / "captions.ffconcat"
            _write_caption_manifest(manifest, caption_frames, target_frames, width, height)
            command.extend([
                "-protocol_whitelist", "file", "-threads", "2", "-f", "concat", "-safe", "0", "-i", str(manifest),
            ])
            filters.extend((
                f"{video_filter}[footage]",
                f"[footage][{media_inputs + 1}:v:0]overlay=format=yuv420:alpha=straight:"
                "eof_action=repeat:repeatlast=1[picture]",
            ))
        filters.append(audio_filter)
        command.extend([
            "-/filter_complex", "pipe:0", "-map", "[picture]", "-map", "[sound]",
            "-map_metadata", "-1", "-map_chapters", "-1",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-threads:v", "4",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
            "-fps_mode", "passthrough", "-t", f"{duration:.9f}", "-movflags", "+faststart",
            "-f", "mp4", str(output),
        ])
        progress = _run(command, ";\n".join(filters).encode("utf-8"), cwd=font_directory)
    counts = re.findall(rb"(?m)^frame=(\d+)\r?$", progress)
    if not counts or int(counts[-1]) != target_frames:
        raise RuntimeError("The export is missing picture frames. Check that each clip plays at its selected source in-point.")
