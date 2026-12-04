"""Local audio analysis for the selected song excerpt."""

from __future__ import annotations

import math
import stat
import subprocess
import unicodedata
from itertools import groupby
from pathlib import Path
from typing import TYPE_CHECKING

from .media_tools import media_program

if TYPE_CHECKING:
    import numpy as np


BEAT_SAMPLE_RATE = 22_050
BEAT_HOP_LENGTH = 220
BEAT_FFT_SIZE = 1_024
BEAT_CONTEXT_SECONDS = 4.0
BEAT_SUPPORT_SECONDS = 0.040
BEAT_ATTACK_MAX_LEAD = 0.050
WHISPER_SAMPLE_RATE = 16_000
WAVEFORM_PEAKS_PER_SECOND = 120
MAX_WAVEFORM_PEAKS = 4_096
SILENCE_PEAK = 1e-5
_LYRIC_VAD_THRESHOLD = 0.35
_AUTO_TAIL_MIN_VOICE_SECONDS = 1.0
_AUTO_TAIL_REPLAY_SECONDS = 7.5


def _validate_excerpt(start: float, duration: float) -> None:
    if not math.isfinite(start) or start < 0:
        raise ValueError("Excerpt start must be a finite, nonnegative time.")
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Excerpt duration must be a finite, positive time.")


def _decode_excerpt(
    audio: Path, start: float, duration: float, sample_rate: int, *,
    channels: int = 1, allow_empty: bool = False,
) -> np.ndarray:
    import numpy as np

    source = audio.resolve(strict=False)
    if not source.is_file():
        raise ValueError(f"Audio source does not exist or is not a file: {source}")

    try:
        result = subprocess.run(
            [
                media_program("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error",
                "-ss", f"{start:.9f}", "-protocol_whitelist", "file", "-i", str(source),
                "-t", f"{duration:.9f}", "-map", "0:a:0",
                "-af", "aresample=async=1:first_pts=0", "-ac", str(channels),
                "-ar", str(sample_rate), "-f", "f32le", "pipe:1",
            ],
            capture_output=True,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError as exc:
        raise RuntimeError("FFmpeg is required to analyze local audio.") from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode("utf-8", errors="replace").strip()
        message = "FFmpeg could not read audio from the selected file."
        raise ValueError(f"{message} {detail}" if detail else message) from exc

    samples = np.frombuffer(result.stdout, dtype="<f4")
    if not samples.size and not allow_empty:
        raise ValueError("The selected excerpt contains no audio samples.")
    if not np.isfinite(samples).all():
        raise ValueError("The selected excerpt contains invalid audio samples.")
    return samples


def waveform_peaks(audio: Path, start: float, duration: float) -> list[float]:
    """Return one normalized peak per equal interval of the reviewed excerpt."""
    import numpy as np

    _validate_excerpt(start, duration)
    samples = _decode_excerpt(audio, start, duration, BEAT_SAMPLE_RATE, channels=2, allow_empty=True)
    frame_count = max(1, round(duration * BEAT_SAMPLE_RATE))
    peak_count = max(1, min(frame_count, MAX_WAVEFORM_PEAKS, round(duration * WAVEFORM_PEAKS_PER_SECOND)))
    # Measure both channels before summing can cancel peaks from out-of-phase audio.
    magnitudes = np.abs(samples.reshape(-1, 2)[:frame_count]).max(axis=1)
    peak_starts = np.arange(peak_count, dtype=np.int64) * frame_count // peak_count
    # Keep any silence after the audio stream ends in its place on the excerpt clock.
    filled = int(np.searchsorted(peak_starts, magnitudes.size))
    peaks = np.zeros(peak_count, dtype=np.float64)
    if filled:
        peaks[:filled] = np.maximum.reduceat(magnitudes, peak_starts[:filled])
    loudest = peaks.max()
    return (peaks / loudest).round(4).tolist() if loudest > SILENCE_PEAK else [0.0] * peak_count


def write_song_audition(audio: Path, duration: float, output: Path) -> None:
    """Prepare a seekable audio-only copy on the editor's source clock."""
    from .render import _run

    _validate_excerpt(0, duration)
    _run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
        "-protocol_whitelist", "file", "-i", str(audio), "-map", "0:a:0",
        "-af", "aresample=async=1:first_pts=0,apad", "-ac", "2", "-ar", "48000",
        "-t", f"{duration:.9f}", "-map_metadata", "-1", "-map_chapters", "-1",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-f", "mp4", str(output),
    ])


def _rhythm_events(onsets: np.ndarray, beat_frames: list[int]) -> dict:
    beat_scores = [
        float(onsets[max(0, frame - 2):frame + 3].max()) for frame in beat_frames
    ]
    seconds_per_frame = BEAT_HOP_LENGTH / BEAT_SAMPLE_RATE
    offbeats = []
    for index, (left, right) in enumerate(zip(beat_frames, beat_frames[1:])):
        # Sample the strongest transient between the beats, away from both onsets.
        margin = max(round(0.07 / seconds_per_frame), round((right - left) * 0.15))
        begin, end = left + margin, right - margin + 1
        if end <= begin:
            continue
        middle = onsets[begin:end]
        peak = int(middle.argmax())
        strength = float(middle[peak])
        adjacent = max(beat_scores[index], beat_scores[index + 1])
        if strength > max(0.1, adjacent * 1.4):
            offbeats.append([(begin + peak) * BEAT_HOP_LENGTH / BEAT_SAMPLE_RATE, strength])
    beats = [
        [frame * BEAT_HOP_LENGTH / BEAT_SAMPLE_RATE, strength]
        for frame, strength in zip(beat_frames, beat_scores, strict=True)
    ]
    return {"beats": beats, "offbeats": offbeats}


def _refine_rhythm_attacks(samples: np.ndarray, rhythm: dict) -> dict:
    """Find the leading edge of tracked cues with a nearby audible rise."""
    import numpy as np

    block = round(0.002 * BEAT_SAMPLE_RATE)
    seconds_per_block = block / BEAT_SAMPLE_RATE
    count = samples.size // block
    if count <= 15 or not (rhythm["beats"] or rhythm["offbeats"]):
        return rhythm
    blocks = samples[:count * block].reshape(count, block)
    power = np.einsum("ij,ij->i", blocks, blocks, dtype=np.float64) / block
    cumulative = np.concatenate(([0.0], np.cumsum(power)))

    # Comparing 14 ms before with 16 ms after makes the rise insensitive to
    # single zero crossings and to most fluctuations in a sustained note.
    before_bins, after_bins = 7, 8
    centers = np.arange(before_bins, count - after_bins)
    before = np.sqrt(np.maximum(0, (cumulative[centers] - cumulative[centers - before_bins]) / before_bins))
    after = np.sqrt(np.maximum(0, (cumulative[centers + after_bins] - cumulative[centers]) / after_bins))
    rise = after - before
    search_back = round(BEAT_ATTACK_MAX_LEAD / seconds_per_block)
    search_ahead = round(0.010 / seconds_per_block)

    refined = {}
    for name, events in rhythm.items():
        aligned = []
        for time, strength in events:
            anchor = round(time / seconds_per_block) - before_bins
            first = max(0, anchor - search_back)
            last = min(rise.size, anchor + search_ahead + 1)
            if first < last:
                candidates = np.arange(first, last)
                proximity = 1 - 0.45 * np.abs(candidates - anchor) / search_back
                peak = first + int(np.argmax(rise[first:last] * proximity))
                floor, lift = before[peak], rise[peak]
                if lift > max(SILENCE_PEAK * 12, floor * 0.47, 0.20 * after[first:last].max()):
                    peak_block = peak + before_bins
                    begin = peak_block - 6
                    levels = np.sqrt(power[begin:peak_block + 7])
                    # Rule out a normal peak of sustained backing audio.
                    background = np.sqrt(power[max(0, begin - 10):begin].max())
                    threshold = max(floor + 0.15 * lift, background * 1.04)
                    crossings = np.flatnonzero((levels[:-1] <= threshold) & (levels[1:] > threshold))
                    if crossings.size:
                        # Use the preceding bins as a safety margin on a confirmed
                        # rise, so a cut at the cue does not catch the first lobe.
                        edge = max(0.0, (begin + int(crossings[0]) - 1) * seconds_per_block)
                        if 0 < time - edge <= BEAT_ATTACK_MAX_LEAD and (not aligned or edge > aligned[-1][0]):
                            time = edge
            aligned.append([time, strength])
        refined[name] = aligned
    return refined


def slice_rhythm(rhythm: dict, start: float, duration: float) -> dict:
    """Place the loaded soundtrack's rhythm cues on the marked excerpt clock."""
    end = start + duration
    return {
        name: [[time - start, strength] for time, strength in rhythm[name] if start < time < end]
        for name in ("beats", "offbeats")
    }


def analyze_rhythm(audio: Path, start: float, duration: float) -> dict:
    """Detect musical beats and strong syncopated transients on the excerpt clock."""
    import librosa

    _validate_excerpt(start, duration)
    excerpt_offset = min(start, BEAT_CONTEXT_SECONDS)
    # The tracker needs preceding and following beats to keep its phase at cut edges.
    samples = _decode_excerpt(
        audio,
        start - excerpt_offset,
        duration + excerpt_offset + BEAT_CONTEXT_SECONDS,
        BEAT_SAMPLE_RATE,
    )
    excerpt_end = min(excerpt_offset + duration, samples.size / BEAT_SAMPLE_RATE)
    if excerpt_end <= excerpt_offset:
        raise ValueError("The selected excerpt contains no audio samples.")
    if samples.size < BEAT_FFT_SIZE or max(samples.max(), -samples.min()) <= SILENCE_PEAK:
        return {"beats": [], "offbeats": []}

    onset_envelope = librosa.onset.onset_strength(
        y=samples,
        sr=BEAT_SAMPLE_RATE,
        hop_length=BEAT_HOP_LENGTH,
        n_fft=BEAT_FFT_SIZE,
    )
    _, beat_frames = librosa.beat.beat_track(
        onset_envelope=onset_envelope,
        sr=BEAT_SAMPLE_RATE,
        hop_length=BEAT_HOP_LENGTH,
        units="frames",
    )
    support_radius = round(BEAT_SUPPORT_SECONDS * BEAT_SAMPLE_RATE)
    supported = []
    for frame in beat_frames:
        index = int(frame) * BEAT_HOP_LENGTH
        if index >= samples.size:
            continue
        nearby = samples[max(0, index - support_radius):index + support_radius]
        # The tracker can extend its grid into silence near an excerpt boundary.
        if max(nearby.max(), -nearby.min()) > SILENCE_PEAK:
            supported.append(int(frame))
    rhythm = _refine_rhythm_attacks(samples, _rhythm_events(onset_envelope, supported))
    return slice_rhythm(rhythm, excerpt_offset, excerpt_end - excerpt_offset)


def missing_model_files(model_path: Path) -> list[str]:
    """Return the model assets required to start transcription offline."""
    def has_data(name):
        try:
            metadata = (model_path / name).stat()
        except OSError:
            return False
        return stat.S_ISREG(metadata.st_mode) and metadata.st_size > 0

    missing = [
        name
        for name in ("config.json", "model.bin", "tokenizer.json", "preprocessor_config.json")
        if not has_data(name)
    ]
    if not any(has_data(name) for name in ("vocabulary.json", "vocabulary.txt")):
        missing.append("vocabulary.json or vocabulary.txt")
    return missing


def _require_lyric_model(model_dir: Path) -> Path:
    model_path = model_dir.resolve(strict=False)
    missing = missing_model_files(model_path)
    if missing:
        raise RuntimeError(
            f"The local lyric model is incomplete at {model_path}. Missing {', '.join(missing)}. "
            "Run the model setup before transcribing."
        )
    return model_path


def _load_lyric_model(model_path: Path):
    from faster_whisper import WhisperModel

    # A local model with its tokenizer avoids both model and tokenizer downloads.
    try:
        return WhisperModel(str(model_path), device="cpu", compute_type="int8", local_files_only=True)
    except (OSError, RuntimeError, ValueError) as error:
        raise RuntimeError(
            f"The local lyric model could not be loaded. Check the model files at {model_path}."
        ) from error


def _lyric_key(text: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFKC", text).casefold() if char.isalnum())


def _has_reviewable_phrase(words: list[dict]) -> bool:
    # Instrumental mixes can produce a few confident guesses in a short burst.
    unique = {_lyric_key(word["text"]) for word in words} - {""}
    return len(unique) >= 3 and words[-1]["end"] - words[0]["start"] >= 0.75


def _draft_lyrics(
    samples: np.ndarray,
    duration: float,
    model,
    *,
    language: str | None = None,
    vad_filter: bool = True,
    minimum_probability: float = 0.0,
    review_unfiltered: bool = False,
) -> tuple[list[dict], str]:
    if not vad_filter:
        # An incomplete timestamp step at EOF can leave Whisper with a single
        # Mel frame and no alignment for that frame's tokens.
        step = model.feature_extractor.hop_length * model.input_stride
        padding = -samples.size % step
        if padding:
            import numpy as np

            samples = np.pad(samples, (0, padding))
    audible = (samples > SILENCE_PEAK) | (samples < -SILENCE_PEAK)
    if not audible.any():
        return [], ""
    # Padded voice activity can put a first or last word into digital silence.
    audible_start = int(audible.argmax()) / WHISPER_SAMPLE_RATE
    audible_end = (audible.size - int(audible[::-1].argmax())) / WHISPER_SAMPLE_RATE

    segments, info = model.transcribe(
        samples,
        language=language,
        word_timestamps=True,
        vad_filter=vad_filter,
        vad_parameters={"threshold": _LYRIC_VAD_THRESHOLD},
        condition_on_previous_text=False,
        hallucination_silence_threshold=2.0 if vad_filter else None,
    )
    if review_unfiltered and info.language_probability < 0.65:
        return [], info.language

    excerpt_end = min(duration, audible_end)
    words = []
    for segment in segments:
        if review_unfiltered and (
            segment.no_speech_prob > 0.35 or segment.avg_logprob < -0.65
            or segment.compression_ratio > 2.4
        ):
            continue
        for word in segment.words or []:
            text = word.word.strip()
            if (not text or (minimum_probability and word.probability < minimum_probability)
                    or not math.isfinite(word.start) or not math.isfinite(word.end)):
                continue
            word_start = max(audible_start, word.start)
            word_end = min(excerpt_end, word.end)
            if word_start < word_end:
                words.append({"text": text, "start": float(word_start), "end": float(word_end)})
    words.sort(key=lambda word: (word["start"], word["end"]))
    if review_unfiltered:
        if not _has_reviewable_phrase(words):
            return [], info.language
        for word in words:
            word["review"] = True
    return words, info.language


def _recover_lyric_tail(samples: np.ndarray, duration: float, model, words: list[dict], language: str) -> list[dict]:
    """Find an untranscribed ending while keeping the first pass intact."""
    if not words:
        return []
    rate = WHISPER_SAMPLE_RATE
    end_sample = min(samples.size, round(duration * rate))
    end = end_sample / rate
    last_end = max(word["end"] for word in words)
    if end - last_end > _AUTO_TAIL_REPLAY_SECONDS:
        # Voice activity can discard an entire later phrase in a dense mix.
        # Keep a short lead-in and require confidence in the newly heard words.
        start_sample = round(max(0, last_end - 0.8) * rate)
        start = start_sample / rate
        try:
            replay, _ = _draft_lyrics(
                samples[start_sample:end_sample], end - start, model,
                vad_filter=False, minimum_probability=0.55, review_unfiltered=True,
            )
        except (IndexError, RuntimeError):
            return []
        recovered = [{**word, "start": word["start"] + start, "end": word["end"] + start}
                     for word in replay if word["start"] + start >= last_end]
        return recovered if _has_reviewable_phrase(recovered) else []

    if len(words) < 2 or not language:
        return []
    # For a shorter ending, match the two preceding words to corroborate the timing.
    start_sample = round(max(0, last_end - 0.8, end - _AUTO_TAIL_REPLAY_SECONDS) * rate)
    start = start_sample / rate
    if end - last_end < _AUTO_TAIL_MIN_VOICE_SECONDS or words[-2]["start"] < start:
        return []

    from faster_whisper.vad import VadOptions, get_speech_timestamps

    selected = samples[:end_sample]
    stock_voice = get_speech_timestamps(selected, VadOptions(threshold=_LYRIC_VAD_THRESHOLD))
    if not stock_voice:
        return []
    stock_end = max(last_end, stock_voice[-1]["end"] / rate)
    if end - stock_end < _AUTO_TAIL_MIN_VOICE_SECONDS:
        return []
    quiet_voice = get_speech_timestamps(selected, VadOptions(threshold=0.30))
    if not quiet_voice:
        return []

    new_start = max(stock_end, quiet_voice[-1]["start"] / rate)
    new_end = quiet_voice[-1]["end"] / rate
    # Ignore a small change in the VAD padding around the previous phrase.
    if new_end - new_start < _AUTO_TAIL_MIN_VOICE_SECONDS:
        return []

    try:
        replay, _ = _draft_lyrics(
            selected[start_sample:], end - start, model, language=language, vad_filter=False,
        )
    except (IndexError, RuntimeError):
        # A crop that fails word alignment must leave the completed first pass available.
        return []
    replay = [{**word, "start": word["start"] + start, "end": word["end"] + start} for word in replay]
    first_new = next((index for index, word in enumerate(replay) if word["start"] >= new_start), len(replay))
    if first_new < 2:
        return []
    # Both preceding words must match the existing phrase in position and text.
    for existing, heard in zip(words[-2:], replay[first_new - 2:first_new], strict=True):
        text = _lyric_key(existing["text"])
        if (
            not text or text != _lyric_key(heard["text"])
            or abs(heard["start"] - existing["start"]) > 0.20
            or abs(heard["end"] - existing["end"]) > 0.20
        ):
            return []

    recovered = []
    previous_end = last_end
    for word in replay[first_new:]:
        # A word can run just past the last speech frame. Do not carry the
        # replay farther into the track once speech support ends.
        if word["start"] >= new_end or word["end"] > min(end, new_end + 0.15):
            break
        if word["start"] < previous_end or not _lyric_key(word["text"]):
            return []
        recovered.append({**word, "review": True})
        previous_end = word["end"]
    return recovered if len(recovered) >= 2 else []


def _refine_auto_lyric_openers(
    samples: np.ndarray, duration: float, model, words: list[dict], language: str,
) -> list[dict]:
    from .lyric_alignment import _ordered_matches

    result = [dict(word) for word in words]
    lines = [list(group) for _, group in groupby(result, key=lambda word: word.get("line"))]
    rate = WHISPER_SAMPLE_RATE
    for index, line in enumerate(lines[1:], 1):
        previous, opening = lines[index - 1][-1], line[0]
        # On a sung phrase, the aligner may stretch its first word backwards
        # over the instrumental gap until it touches the previous phrase.
        if opening["end"] - opening["start"] < 1.4 or abs(opening["start"] - previous["end"]) > 0.12:
            continue
        next_line = lines[index + 1] if index + 1 < len(lines) else []
        support = (line + next_line[:2])[:5]
        if len(support) < 3 or abs(support[1]["start"] - opening["end"]) > 0.20:
            continue
        start_sample = round((previous["end"] + 0.08) * rate)
        start = start_sample / rate
        end = min(duration, samples.size / rate, support[-1]["end"] + 0.45, previous["end"] + 6.0)
        try:
            replay, _ = _draft_lyrics(
                samples[start_sample:round(end * rate)], end - start, model,
                language=language, vad_filter=False, minimum_probability=0.40,
            )
        except (IndexError, RuntimeError):
            continue
        pairs, ambiguous = _ordered_matches(
            [_lyric_key(word["text"]) for word in replay], [_lyric_key(word["text"]) for word in support],
        )
        if ambiguous or not pairs or pairs[0][1] != 0:
            continue
        reopened = replay[pairs[0][0]]
        corrected_start = reopened["start"] + start
        if (corrected_start < opening["start"] + 0.35 or corrected_start > opening["end"] - 0.08
                or abs(reopened["end"] + start - opening["end"]) > 0.20):
            continue
        # Two nearby words must still agree in both position and text.
        confirmed = sum(
            abs(replay[heard]["start"] + start - support[expected]["start"]) <= 0.25
            and abs(replay[heard]["end"] + start - support[expected]["end"]) <= 0.25
            for heard, expected in pairs[1:]
        )
        if confirmed >= 2:
            opening.update(start=corrected_start, review=True)
    return result


def transcribe_lyrics(
    audio: Path, start: float, duration: float, model_dir: Path, *, settings: dict | None = None,
) -> list[dict]:
    """Draft word-timed lyrics with the installed local model."""
    _validate_excerpt(start, duration)
    model_path = _require_lyric_model(model_dir)
    samples = _decode_excerpt(audio, start, duration, WHISPER_SAMPLE_RATE)
    if max(samples.max(), -samples.min()) <= SILENCE_PEAK:
        return []
    model = _load_lyric_model(model_path)
    words, language = _draft_lyrics(samples, duration, model)
    if not words:
        # Voice activity can miss sung vocals in a dense mix. Require a
        # confident phrase and flag it before presenting an unfiltered pass.
        words, language = _draft_lyrics(samples, duration, model, vad_filter=False,
                                       minimum_probability=0.55, review_unfiltered=True)
    else:
        words = words + _recover_lyric_tail(samples, duration, model, words, language)

    plain_words = []
    for word in words:
        text = "".join(char for char in word["text"] if not unicodedata.category(char).startswith("P")).strip()
        if text:
            plain_words.append({**word, "text": text.lower()})
    if settings is None or not plain_words:
        return plain_words

    from .render import assign_auto_lyric_lines

    grouped = assign_auto_lyric_lines(plain_words, duration, settings)
    return _refine_auto_lyric_openers(samples, duration, model, grouped, language)


def align_supplied_lyrics(
    audio: Path, start: float, duration: float, model_dir: Path, lyrics: str, *,
    song_duration: float | None = None, excerpt_only: bool = False,
) -> dict:
    """Align supplied lyrics to the recording and return the selected excerpt."""
    from .lyric_alignment import align_excerpt, parse_lyrics

    _validate_excerpt(start, duration)
    lines = parse_lyrics(lyrics)
    model_path = _require_lyric_model(model_dir)
    if excerpt_only:
        samples = _decode_excerpt(audio, start, duration, WHISPER_SAMPLE_RATE)
        return align_excerpt(samples, 0, duration, _load_lyric_model(model_path), lines, excerpt_only=True)

    # Carry adjacent vocals when available to distinguish repeated lyrics at clip edges.
    offset = min(start, 8.0)
    context_end = start + duration + 8.0
    if song_duration is not None:
        context_end = min(context_end, song_duration)
    context_start = start - offset
    samples = _decode_excerpt(audio, context_start, context_end - context_start, WHISPER_SAMPLE_RATE)
    return align_excerpt(samples, offset, duration, _load_lyric_model(model_path), lines)
