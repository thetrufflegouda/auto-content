"""Run one media operation in a process owned by the app session."""

import json
import math
import sys
from pathlib import Path

from .draft_media import media_fingerprint, media_signature as _media_signature
from .draft_media import require_footage_signatures, restore_plan_assets


AUDIO_SUFFIXES = frozenset({
    ".aac", ".aif", ".aiff", ".alac", ".amr", ".au", ".flac", ".m4a", ".m4b", ".mp2", ".mp3",
    ".oga", ".ogg", ".opus", ".wav", ".wma",
})
VIDEO_SUFFIXES = frozenset({
    ".3g2", ".3gp", ".asf", ".avi", ".flv", ".m2ts", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg",
    ".mts", ".mxf", ".ogv", ".ts", ".vob", ".webm", ".wmv",
})

MAX_BIN_CLIPS = 400
MAX_BIN_ROOTS = 400


def model_ready(directory):
    from .analysis import missing_model_files

    return not missing_model_files(directory)


def _emit(event, **payload):
    print(json.dumps({"event": event, **payload}, allow_nan=False), flush=True)


def _stage(message):
    _emit("stage", stage=message)


def _local_path(raw):
    if raw.startswith('"') and raw.endswith('"'):
        raw = raw[1:-1]
    path = Path(raw)
    if not path.is_absolute() or raw.startswith(("\\\\", "//")):
        raise ValueError("Use an absolute path to a local file or folder.")
    resolved = path.resolve(strict=True)
    if str(resolved).startswith(("\\\\", "//")):
        raise ValueError("Select a file stored on a local drive.")
    return resolved


def _media_paths(entries, warnings):
    paths = {}
    for raw in entries:
        try:
            path = _local_path(raw)
            if path.is_dir():
                candidates = sorted(path.iterdir(), key=lambda item: item.name.casefold())
                for candidate in candidates:
                    if not candidate.is_symlink() and candidate.is_file() and candidate.suffix.lower() in VIDEO_SUFFIXES:
                        paths[candidate] = None
            elif path.is_file():
                paths[path] = None
            else:
                warnings.append(f"Skipped {path.name}: expected a video file or footage folder.")
        except (OSError, ValueError) as error:
            if isinstance(error, ValueError):
                warnings.append(str(error))
            else:
                warnings.append(f"Could not open {Path(raw).name or 'a footage path'}.")
    return list(paths)


def _catalog_footage(request):
    from .render import probe

    _stage("Reading the footage bin")
    warnings, accepted = [], []
    roots, candidates = set(), {}
    known = request["knownFootage"]
    full = False
    for raw in request["footage"]:
        try:
            root = _local_path(raw)
        except (ValueError, OSError, RuntimeError):
            name = Path(raw.strip('"')).name or "a footage path"
            warnings.append(f"Could not open {name} as a local source.")
            continue
        if root in roots:
            continue
        roots.add(root)
        try:
            paths = _media_paths([str(root)], warnings)
        except RuntimeError:
            warnings.append(f"Could not read {root.name}.")
            continue
        playable = False
        for path in paths:
            if path not in candidates:
                if len(candidates) >= MAX_BIN_CLIPS:
                    full = True
                    continue
                candidates[path] = None
                try:
                    signature = _media_signature(path)
                    cached = known.get(str(path))
                    if cached is not None and signature == tuple(cached["signature"]):
                        duration = cached["duration"]
                    else:
                        media = probe(path)
                        duration = media["video_duration"] if media["video"] else 0
                    if not math.isfinite(duration) or duration <= 0:
                        raise ValueError("No playable video track.")
                    if signature != _media_signature(path):
                        raise ValueError("The clip changed during import.")
                except (ValueError, OSError, RuntimeError):
                    warnings.append(f"Skipped {path.name}: could not read a complete video track.")
                    continue
                candidates[path] = {"path": str(path), "name": path.name, "duration": duration, "signature": signature}
            playable = playable or candidates[path] is not None
        if playable:
            accepted.append(raw)
        elif root.is_dir() and not paths:
            warnings.append(f"No video clips found in {root.name}.")
    if full:
        warnings.append(f"The bin checks up to {MAX_BIN_CLIPS} source clips at a time.")
    return {"footage": [row for row in candidates.values() if row is not None],
            "acceptedPaths": accepted, "warnings": warnings}


def _thumbnail(request):
    from .render import _run

    clip = _local_path(request["source"])
    signature = tuple(request["sourceSignature"])
    if clip != Path(request["source"]) or _media_signature(clip) != signature:
        raise ValueError("The clip changed after it was imported.")
    output = Path(request["output"])
    seek = min(request["sourceDuration"] / 4, 1)
    for time in (seek, 0):
        _run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
            "-filter_threads", "1", "-protocol_whitelist", "file", "-threads", "1",
            "-ss", f"{time:.6f}", "-i", str(clip), "-map", "0:V:0", "-frames:v", "1",
            "-vf", "scale=256:160:force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1",
            "-c:v", "mjpeg", "-threads:v", "1", "-q:v", "4", "-f", "image2", "-update", "1", str(output),
        ])
        if output.is_file():
            break
    if not output.is_file() or output.stat().st_size == 0:
        raise ValueError("No preview frame was found for the clip.")
    if _media_signature(clip) != signature:
        raise ValueError("The clip changed while making its thumbnail.")
    return {}


def _fingerprint(audio):
    return media_fingerprint(audio, changed="The soundtrack changed while it was being read. Try again with a finished copy.")


def _load_song(request):
    from .analysis import analyze_rhythm, waveform_peaks, write_song_audition
    from .render import probe

    _stage("Reading the soundtrack recording")
    expected = request.get("expectedFingerprint")
    draft = request.get("draftRecording", False)
    try:
        audio = _local_path(request["audio"])
    except OSError as error:
        if draft:
            message = "The draft soundtrack could not be opened. Choose Browse to relink the original recording."
        elif expected:
            message = "The saved recording could not be opened. Choose Browse to relink it."
        else:
            message = "The soundtrack file could not be opened."
        raise ValueError(message) from error
    if not audio.is_file():
        raise ValueError("Select an audio file or a video with an audio track as the soundtrack.")
    fingerprint, signature = _fingerprint(audio)
    if expected and fingerprint != expected:
        if draft:
            raise ValueError("Choose the original recording to reopen this draft.")
        raise ValueError("Choose the original recording for this saved section, or choose New section.")
    source = probe(audio)
    duration = source["duration"]
    if not source["audio"] or duration <= 0:
        raise ValueError("The soundtrack needs a readable audio track with a positive duration.")

    _stage("Reading the full soundtrack waveform")
    waveform = waveform_peaks(audio, 0, duration)
    _stage("Finding beats in the full soundtrack")
    rhythm = analyze_rhythm(audio, 0, duration)
    beats = [time for time, _ in rhythm["beats"]]
    _stage("Preparing local audio playback")
    write_song_audition(audio, duration, Path(request["output"]))
    if _media_signature(audio) != signature:
        raise ValueError("The soundtrack changed while loading. Choose the finished recording again.")
    return {
        "audio": {"name": audio.name}, "duration": duration, "waveform": waveform, "beats": beats,
        "warnings": [] if beats else ["No reliable beats were found in this soundtrack."],
        "sources": {"audio": str(audio), "fingerprint": fingerprint, "audioSignature": signature,
                    "sourceDuration": duration, "rhythm": rhythm},
    }


def _preview_clip(request):
    from .clip_remux import encode_clip_preview, try_clip_remux, try_encode_clip_window
    from .render import probe

    _stage("Reading the selected footage")
    try:
        clip = _local_path(request["source"])
        if clip != Path(request["source"]):
            raise ValueError("The analyzed clip is unavailable.")
        signature = _media_signature(clip)
    except (ValueError, RuntimeError, OSError) as error:
        raise ValueError("The selected footage could not be read. Check that the original clip is still available.") from error
    if signature != tuple(request["sourceSignature"]):
        raise ValueError("The selected footage changed before playback preparation. Request its preview again.")
    # Reuse only the metadata associated with the same analyzed file version.
    duration = request.get("sourceDuration")
    if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
        try:
            media = probe(clip)
        except (ValueError, RuntimeError, OSError) as error:
            raise ValueError("The selected footage could not be read. Check that the original clip is still available.") from error
        duration = media["video_duration"]
        if not media["video"] or not math.isfinite(duration) or duration <= 0:
            raise ValueError("The selected footage needs a readable video track with a positive duration.")

    copied = False
    source_start, preview_duration = 0.0, duration
    try:
        output = Path(request["output"])
        window = None
        if (window_start := request.get("windowStart")) is not None:
            _stage("Preparing the current part of the clip")
            window = try_encode_clip_window(clip, output, duration, window_start)
        if window is not None:
            source_start, preview_duration = window
        else:
            if not request.get("forceEncode", False):
                _stage("Checking the clip for fast playback preparation")
                copied = try_clip_remux(clip, output, duration)
            if not copied:
                _stage("Preparing the clip for live playback")
                encode_clip_preview(clip, output, duration)
        current = _media_signature(clip)
    except (RuntimeError, OSError) as error:
        raise RuntimeError("The selected footage could not be prepared for browser playback.") from error
    if current != signature:
        raise ValueError("The selected footage changed during playback preparation. Request its preview again.")
    return {"duration": duration, "sourceStart": source_start, "previewDuration": preview_duration,
            "previewMode": "copy" if copied else "encoded"}


def _check_vocal_stem(path, song_duration, start):
    from .render import FPS, probe

    try:
        stem = _local_path(path)
        if not stem.is_file():
            raise ValueError("Choose an audio file for the vocal stem.")
        signature = _media_signature(stem)
        media = probe(stem)
    except (OSError, RuntimeError) as error:
        raise ValueError("The vocal stem could not be read. Choose a local audio file.") from error
    duration = media["audio_duration"]
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("The vocal stem needs a readable audio track.")
    tolerance = 1 / FPS + 1e-6
    if duration < song_duration - tolerance or start >= duration:
        raise ValueError("Export a full-length vocal stem from the same start time as the mix, including silence.")
    return stem, signature, duration > song_duration + tolerance


def _restore_draft_analysis(request):
    plan = request["draftPlan"]
    source = request["audioSource"]
    section = request.get("section")
    _stage("Checking the draft soundtrack recording")
    changed_audio = "The draft soundtrack changed or is missing. Relink the original recording."
    try:
        audio = _local_path(source["audio"])
        if not audio.is_file():
            raise ValueError(changed_audio)
        audio_signature = _media_signature(audio)
        if audio_signature != tuple(source["audioSignature"]):
            fingerprint, audio_signature = _fingerprint(audio)
            if fingerprint != source["fingerprint"]:
                raise ValueError(changed_audio)
    except OSError as error:
        raise ValueError(changed_audio) from error

    _stage("Checking the draft footage")
    warnings = []
    replacement = request.get("replacementFootage")
    candidates = _media_paths(replacement, warnings) if replacement else ()
    assets = restore_plan_assets(plan["assets"], plan["cuts"], candidates)
    footage = [
        {**item, "name": Path(assets[item["id"]]["path"]).name}
        for item in plan["footage"] if item["id"] in assets
    ]
    paths = {item["id"]: assets[item["id"]]["path"] for item in footage}
    signatures = {key: assets[key]["signature"] for key in paths}
    used = {cut["file"] for cut in plan["cuts"] if cut["file"] is not None}
    require_footage_signatures({paths[key]: signatures[key] for key in used}, changed=(
        "Draft footage '{name}' changed while opening. Try again with a finished copy of the original clip."
    ))
    try:
        if _media_signature(audio) != audio_signature:
            raise ValueError(changed_audio)
    except OSError as error:
        raise ValueError(changed_audio) from error
    if len(footage) < len(plan["footage"]):
        warnings.append("Unavailable footage outside the saved cuts was left out of this edit's footage choices.")

    result = {
        "audio": {"name": audio.name}, "footage": footage, "cuts": plan["cuts"],
        "start": plan["start"], "duration": plan["duration"], "cutStart": plan["cutStart"],
        "sectionId": section["id"] if section is not None else plan["sectionId"],
        "sectionRevision": section["revision"] if section is not None else plan["sectionRevision"],
        "beats": plan["beats"], "waveform": plan["waveform"],
        "words": section["words"] if section is not None else [],
        "lines": section["lines"] if section is not None else [], "warnings": warnings,
        "sources": {
            **source, "audio": str(audio), "audioSignature": audio_signature,
            "footage": paths, "footageSignatures": signatures,
            "footageFingerprints": {key: assets[key]["fingerprint"] for key in paths if "fingerprint" in assets[key]},
        },
    }
    if replacement:
        result["restoredFootage"] = list(dict.fromkeys(paths.values()))
    return result


def _analyze(request):
    if "draftPlan" in request:
        return _restore_draft_analysis(request)

    from .analysis import waveform_peaks
    from .render import FPS, _excerpt_frames, assign_cut_plan, build_cut_plan, cut_frames, probe

    _stage("Reading source media")
    section = request.get("section")
    try:
        audio = _local_path(request["audio"])
    except OSError as error:
        if section is not None:
            raise ValueError("The saved soundtrack could not be opened. Relink the original recording.") from error
        raise ValueError("The soundtrack file could not be opened.") from error
    if not audio.is_file():
        raise ValueError("Select an audio file or a video with an audio track as the soundtrack.")

    _stage("Checking the soundtrack recording")
    fingerprint, signature = _fingerprint(audio)
    if request.get("versionFingerprint", fingerprint) != fingerprint:
        raise ValueError("The soundtrack changed after this draft was saved. Reopen the original recording.")
    start = request["start"]
    duration = request["duration"]
    warnings = []
    if section is not None and fingerprint != section["fingerprint"]:
        raise ValueError("This file is a different recording. Choose the original soundtrack or analyze it as a new section.")
    rhythm_source = request.get("rhythmSource")
    if rhythm_source is not None and rhythm_source["fingerprint"] != fingerprint:
        raise ValueError("The soundtrack changed after its waveform loaded. Open it again before generating cuts.")
    source = probe(audio)
    source_duration = source["duration"]
    if not source["audio"]:
        raise ValueError("The soundtrack file has no audio track.")
    if section is None:
        available = source_duration - start
        if available <= 0:
            raise ValueError("The excerpt start must be before the end of the soundtrack.")
        duration = min(duration, available)
        if request["duration"] - duration > 0.01:
            warnings.append("The excerpt ends at the end of the soundtrack.")

    settings = request["settings"]
    manual_video = request.get("manualVideo", False)
    lyrics_mode = None if manual_video else request.get("lyricsMode")
    captions = not manual_video and settings["captions"] != "off"
    lyric_audio = audio
    vocal_signature = None
    if section is None and (voice := request.get("vocalAudio")) and (
        lyrics_mode == "paste" or captions
    ):
        _stage("Checking the separate vocal stem")
        lyric_audio, vocal_signature, longer = _check_vocal_stem(voice, source_duration, start)
        if longer:
            warnings.append("The vocal stem ends after the mix. Check that both files start together.")

    lyrics_only = request.get("lyricsOnly", False)
    footage = []
    footage_signatures = {}
    if not lyrics_only:
        for path in _media_paths(request["footage"], warnings):
            try:
                footage_signature = _media_signature(path)
                metadata = probe(path)
                if _media_signature(path) != footage_signature:
                    warnings.append(f"Skipped {path.name}: the file changed while it was being read.")
                    continue
            except (RuntimeError, ValueError, OSError):
                warnings.append(f"Skipped {path.name}: the video could not be read.")
                continue
            video_duration = metadata["video_duration"]
            if metadata["video"] and math.isfinite(video_duration) and video_duration > 0:
                footage.append((path, video_duration))
                footage_signatures[path] = footage_signature
            else:
                warnings.append(f"Skipped {path.name}: no usable video track was found.")
        if not footage and not manual_video:
            raise ValueError("Add at least one readable video file as footage.")

    _stage("Reading the soundtrack waveform")
    waveform = waveform_peaks(audio, start, duration)
    cuts = []
    rhythm = None
    if section is not None:
        beats, words, lines = section["beats"], section["words"], section["lines"]
        if not lyrics_only and not manual_video:
            _stage("Assigning new footage to the saved timeline")
            cuts = assign_cut_plan(footage, duration, [cut["start"] for cut in section["cuts"]], seed=settings["seed"])
    else:
        from .analysis import analyze_rhythm, slice_rhythm

        if rhythm_source is not None:
            rhythm = slice_rhythm(rhythm_source["rhythm"], start, duration)
        else:
            _stage("Finding beats in the excerpt")
            rhythm = analyze_rhythm(audio, start, duration)
        beats = [time for time, _ in rhythm["beats"]]
        if not beats and not manual_video:
            warnings.append("No reliable beats were found in this excerpt. Review the generated cut points.")
        words, lines = [], []
        if lyrics_mode == "paste":
            from .analysis import align_supplied_lyrics

            _stage("Aligning the supplied lyrics")
            aligned = align_supplied_lyrics(
                lyric_audio, start, duration, Path(request["model_dir"]), request["lyricsText"],
                song_duration=source_duration if vocal_signature is not None else None,
                excerpt_only=request.get("lyricsScope") == "excerpt",
            )
            words, lines = aligned["words"], aligned["lines"]
            warnings.extend(aligned["warnings"])
        elif captions:
            from .analysis import transcribe_lyrics
            from .render import assign_auto_lyric_lines

            _stage("Transcribing and timing lyrics")
            words = transcribe_lyrics(lyric_audio, start, duration, Path(request["model_dir"]))
            words = assign_auto_lyric_lines(words, duration, settings)
            if not words:
                warnings.append("No lyrics were detected in this excerpt.")

        if not lyrics_only and not manual_video:
            version_starts = request.get("versionCutStarts")
            if version_starts is not None:
                _stage("Assigning footage to the current cut timing")
                cuts = assign_cut_plan(footage, duration, version_starts, seed=settings["seed"])
            else:
                _stage("Building the editable cut sequence")
                previous_cuts = request.get("previousCuts")
                cuts = build_cut_plan(footage, duration, beats, settings["every"], seed=settings["seed"],
                                      cut_rhythm=settings.get("cutRhythm", "fixed"), rhythm=rhythm,
                                      previous_cuts=previous_cuts)
                if previous_cuts is not None and cut_frames(cuts) == cut_frames(previous_cuts):
                    warnings.append("The available footage and cut timing leave no different shot to use.")

    if manual_video:
        cuts = [{"file": None, "source_start": 0, "start": 0, "end": _excerpt_frames(duration) / FPS}]

    if _media_signature(audio) != signature:
        raise ValueError("The soundtrack changed during analysis. Run analysis again on a finished copy.")
    if vocal_signature is not None:
        try:
            unchanged = _media_signature(lyric_audio) == vocal_signature
        except OSError:
            unchanged = False
        if not unchanged:
            raise ValueError("The vocal stem changed during analysis. Try again with a finished copy.")
    asset_ids = {path: str(index) for index, (path, _) in enumerate(footage, 1)}
    return {
        "audio": {"name": audio.name},
        "sectionId": section["id"] if section is not None else None,
        "sectionRevision": section["revision"] if section is not None else None,
        "footage": [
            {"id": asset_ids[path], "name": path.name, "duration": seconds}
            for path, seconds in footage
        ],
        "duration": duration,
        "start": start,
        "beats": beats,
        "waveform": waveform,
        "words": words,
        "lines": lines,
        "cuts": [{**cut, "file": asset_ids[Path(cut["file"])] if cut["file"] is not None else None} for cut in cuts],
        "warnings": warnings,
        "sources": {
            "audio": str(audio), "fingerprint": fingerprint, "audioSignature": signature,
            "sourceDuration": source_duration,
            "rhythm": rhythm,
            "footage": {asset_ids[path]: str(path) for path, _ in footage},
            "footageSignatures": {asset_ids[path]: signature for path, signature in footage_signatures.items()},
        },
    }


def _render(request):
    from .render import render_video

    audio = _local_path(request["audio"])
    signature = _media_signature(audio)
    if signature != tuple(request["audioSignature"]):
        fingerprint, signature = _fingerprint(audio)
        if fingerprint != request["fingerprint"]:
            raise ValueError("The soundtrack changed after analysis. Reopen the original recording or analyze it again.")
    footage_signatures = request.get("footageSignatures")

    def verify_footage():
        if footage_signatures is not None:
            require_footage_signatures(
                {cut["file"]: footage_signatures.get(cut["file"], ()) for cut in request["cuts"]
                 if cut["file"] is not None},
                changed="The footage '{name}' is missing or changed. Reopen the draft or generate the cuts again.",
            )

    verify_footage()
    _stage("Rendering the edited timeline")
    render_video(
        audio, request["start"], request["duration"],
        request["cuts"], request["words"], request["settings"], Path(request["output"]),
    )
    if _media_signature(audio) != signature:
        raise ValueError("The soundtrack changed while rendering. Try again with a finished copy.")
    verify_footage()
    return {"duration": request["duration"]}


def _setup_model(request):
    from .portable import prepare_model

    prepare_model(Path(request["modelDir"]), staging=Path(request["staging"]), on_progress=_stage)
    return {"modelReady": True}


def main():
    # Keep native work behind this read so Windows can assign the job first.
    line = sys.stdin.readline()
    if not line:
        return 0
    try:
        request = json.loads(line)
        operations = {"analyze": _analyze, "render": _render, "song": _load_song, "clip": _preview_clip,
                      "footage-bin": _catalog_footage, "thumbnail": _thumbnail, "model-setup": _setup_model}
        operation = operations.get(request["operation"])
        if operation is None:
            raise ValueError("This media operation is unavailable.")
        _emit("result", result=operation(request))
    except (ValueError, RuntimeError, OSError) as error:
        _emit("error", error=str(error))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
