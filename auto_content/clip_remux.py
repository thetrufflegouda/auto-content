"""Keep compatible AVC video on its source clock for a fast browser preview."""

import csv
import json
import math
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from .render import _run


_MOV_SUFFIXES = {".mov", ".mp4", ".m4v"}
_MAX_SOURCE_BYTES = 2 * 1024 ** 3
_MAX_VIDEO_PACKETS = 108_000
_MAX_SCAN_PACKETS = 250_000
_MAX_KEYFRAME_SECONDS = 2
_SDR_COLORS = {None, "unknown", "bt709", "bt470bg", "smpte170m"}
CLIP_WINDOW_STEP = 8
CLIP_WINDOW_DURATION = 10
_STREAM_FIELDS = (
    "codec_name,codec_tag_string,profile,width,height,pix_fmt,field_order,sample_aspect_ratio,"
    "color_range,color_space,color_transfer,color_primaries,chroma_location,"
    "start_pts,start_time,duration_ts,duration,time_base,bit_rate,nb_frames"
)
_PROBE = ["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-select_streams", "V:0"]


def _video_stream(path: Path, *, include_frame_rates: bool = False, require_single_track: bool = False) -> dict:
    fields = _STREAM_FIELDS + (",r_frame_rate,avg_frame_rate" if include_frame_rates else "")
    probe = [*_PROBE[:-1], "V"] if require_single_track else _PROBE
    result = json.loads(_run([
        *probe, "-show_entries", f"format=format_name,start_time:stream={fields}:stream_side_data:stream_tags=rotate",
        "-of", "json", str(path),
    ]))
    container = result["format"]
    if not {"mov", "mp4"}.issubset(container["format_name"].split(",")) or float(container["start_time"]) != 0:
        raise ValueError("Preview stream copy requires a zero-based MOV or MP4.")
    stream, = result["streams"]
    return stream


def _compatible(stream: dict, duration: float) -> bool:
    width, height = sorted((int(stream["width"]), int(stream["height"])))
    return (
        stream["codec_name"] == "h264" and stream["codec_tag_string"] == "avc1"
        and stream["profile"] in {"Constrained Baseline", "Baseline", "Main", "High"}
        and stream["pix_fmt"] == "yuv420p" and stream["field_order"] == "progressive"
        and stream["sample_aspect_ratio"] == "1:1" and 0 < width <= 720 and 0 < height <= 1280
        and 0 < int(stream["bit_rate"]) <= 12_000_000
        and stream.get("color_range") in {None, "unknown", "tv"}
        and all(stream.get(field) in _SDR_COLORS for field in ("color_space", "color_transfer", "color_primaries"))
        and not stream.get("side_data_list") and "rotate" not in stream.get("tags", {})
        and int(stream["start_pts"]) == 0 and float(stream["start_time"]) == 0
        and 0 < int(stream["nb_frames"]) <= _MAX_VIDEO_PACKETS
        and 0 < duration <= 30 * 60 and float(stream["duration"]) == duration
    )


def can_play_original(source: Path, duration: float) -> bool:
    """Use browser decoding for small, zero-based AVC clips with a known source clock."""
    if source.suffix.lower() not in _MOV_SUFFIXES:
        return False
    try:
        if source.stat().st_size > _MAX_SOURCE_BYTES:
            return False
        stream = _video_stream(source, include_frame_rates=True, require_single_track=True)
        if not _compatible(stream, duration):
            return False
        rate = Fraction(stream["avg_frame_rate"])
        time_base = Fraction(stream["time_base"])
        if rate <= 0 or time_base <= 0 or rate != Fraction(stream["r_frame_rate"]):
            return False
        frame_ticks = 1 / (rate * time_base)
        return frame_ticks.denominator == 1 and int(stream["nb_frames"]) * frame_ticks == int(stream["duration_ts"])
    except (KeyError, OSError, RuntimeError, TypeError, ValueError, ZeroDivisionError):
        return False


def _packet_timeline(path: Path, stream: dict) -> list[tuple[int, int, bool]]:
    packet_output = _run([
        *_PROBE, "-read_intervals", f"%+#{_MAX_SCAN_PACKETS}",
        "-show_entries", "packet=pts,duration,flags", "-of", "csv=p=0", str(path),
    ])
    rows = csv.reader(packet_output.decode("ascii").splitlines())
    packets = []
    for pts, duration, flags in rows:
        if set(flags) - {"K", "_"}:
            raise ValueError("Preview stream copy requires complete video samples.")
        packets.append((int(pts), int(duration), "K" in flags))
    end = int(stream["duration_ts"])
    ticks = Fraction(stream["time_base"])
    if len(packets) != int(stream["nb_frames"]) or not packets or ticks <= 0:
        raise ValueError("Preview stream copy requires a complete video timeline.")
    ordered = sorted(packets)
    if ordered[0][0] != 0 or not ordered[0][2]:
        raise ValueError("Preview stream copy requires a starting keyframe.")
    keyframe_limit = int(_MAX_KEYFRAME_SECONDS / ticks)
    previous_end = keyframe = 0
    # AVC may contain B-frames, so test gaps in display order and retain decode order for comparison.
    for pts, duration, is_key in ordered:
        if pts != previous_end or duration <= 0 or pts - keyframe > keyframe_limit:
            raise ValueError("Preview stream copy requires continuous video and short keyframe intervals.")
        previous_end = pts + duration
        if is_key:
            keyframe = pts
    if previous_end != end or end - keyframe > keyframe_limit:
        raise ValueError("Preview stream copy requires a seekable ending.")
    return packets


def try_clip_remux(source: Path, output: Path, duration: float) -> bool:
    if source.suffix.lower() not in _MOV_SUFFIXES:
        return False
    try:
        if source.stat().st_size > _MAX_SOURCE_BYTES:
            return False
        original = _video_stream(source)
        if not _compatible(original, duration):
            return False
        timeline = _packet_timeline(source, original)
        with TemporaryDirectory(prefix=".clip-copy-", dir=output.parent) as scratch:
            candidate = Path(scratch) / "video.mp4"
            _run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
                "-protocol_whitelist", "file", "-i", str(source),
                "-map", "0:V:0", "-an", "-sn", "-dn", "-c:v", "copy",
                "-map_metadata", "-1", "-map_chapters", "-1", "-movflags", "+faststart", "-f", "mp4", str(candidate),
            ])
            copied = _video_stream(candidate)
            if copied != original or _packet_timeline(candidate, copied) != timeline:
                return False
            candidate.rename(output)
            return True
    except (KeyError, OSError, RuntimeError, TypeError, ValueError, ZeroDivisionError):
        # The established encoder handles sources that cannot be copied safely.
        return False


def encode_clip_preview(
    source: Path, output: Path, duration: float, *, window: tuple[int, int, Fraction] | None = None,
) -> None:
    scale = (
        "scale=w='if(gte(iw,ih),min(iw,960),min(iw,540))':"
        "h='if(gte(iw,ih),min(ih,540),min(ih,960))':"
        "force_original_aspect_ratio=decrease:force_divisible_by=2:reset_sar=1"
    )
    input_options = []
    output_options = []
    filters = ["setpts=PTS-STARTPTS", scale, "format=yuv420p"]
    if window is None:
        filters.append(f"tpad=stop_mode=clone:stop_duration={duration:.9f}")
    else:
        first, end, time_base = window
        # Decode from before the requested frame and retain the source PTS until trim.
        seek = max(0, float(first * time_base) - 1)
        # Bound input reads as well: trim can drop later frames before the
        # output duration limit sees their timestamps.
        read_span = float(end * time_base) - seek + 1
        input_options = ["-copyts", "-ss", f"{seek:.9f}", "-t", f"{read_span:.9f}"]
        output_options = ["-enc_time_base", str(time_base), "-video_track_timescale", str(time_base.denominator)]
        filters[:1] = [f"trim=start_pts={first}:end_pts={end}", f"setpts=PTS-{first}"]
    _run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
        "-protocol_whitelist", "file", "-threads", "2", *input_options, "-i", str(source),
        "-map", "0:V:0", "-an", "-sn", "-dn", "-vf", ",".join(filters),
        "-fps_mode", "passthrough", "-t", f"{duration:.9f}", "-map_metadata", "-1", "-map_chapters", "-1",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-threads:v", "3", *output_options,
        "-force_key_frames", "expr:gte(t,n_forced*1)", "-movflags", "+faststart", "-f", "mp4", str(output),
    ])


def try_encode_clip_window(
    source: Path, output: Path, duration: float, start: int,
) -> tuple[float, float] | None:
    """Publish a short video only if its encoded packet clock matches the source frames."""
    if duration <= CLIP_WINDOW_DURATION or start >= duration:
        return None
    try:
        stream = _video_stream(source, include_frame_rates=True)
        time_base = Fraction(stream["time_base"])
        frame_rate = Fraction(stream["avg_frame_rate"])
        if (stream["field_order"] != "progressive" or int(stream["start_pts"]) != 0
                or float(stream["start_time"]) != 0 or time_base <= 0 or frame_rate <= 0
                or frame_rate != Fraction(stream["r_frame_rate"])):
            return None
        frame_ticks = 1 / (frame_rate * time_base)
        frame_count = int(stream["nb_frames"])
        if frame_ticks.denominator != 1 or frame_count * frame_ticks != int(stream["duration_ts"]):
            return None
        first_frame = int(start * frame_rate)
        end_frame = min(frame_count, math.ceil((start + CLIP_WINDOW_DURATION) * frame_rate))
        frames = end_frame - first_frame
        if frames <= 0:
            return None
        start_time = first_frame / frame_rate
        span = frames / frame_rate
        window = int(first_frame * frame_ticks), int(end_frame * frame_ticks), time_base
        with TemporaryDirectory(prefix=".clip-window-", dir=output.parent) as scratch:
            candidate = Path(scratch) / "video.mp4"
            encode_clip_preview(source, candidate, float(span), window=window)
            encoded = _video_stream(candidate)
            packets = _packet_timeline(candidate, encoded)
            encoded_base = Fraction(encoded["time_base"])
            encoded_frame_ticks = 1 / (frame_rate * encoded_base)
            # Keeping the source PTS through the trim lets the finished packets
            # prove which source frames survived a seek and conversion.
            if len(packets) != frames or any(
                pts != index * encoded_frame_ticks or length != encoded_frame_ticks
                for index, (pts, length, _) in enumerate(sorted(packets))
            ):
                return None
            candidate.rename(output)
        return float(start_time), float(span)
    except (KeyError, OSError, RuntimeError, TypeError, ValueError, ZeroDivisionError):
        # The full encoder remains available for uncertain time bases and seek behavior.
        return None
