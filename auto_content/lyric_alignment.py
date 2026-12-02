"""Locate supplied lyric lines, then align their words to local audio."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

from .analysis import SILENCE_PEAK, WHISPER_SAMPLE_RATE, _draft_lyrics, _lyric_key as _key

_RETRY_BODY_START_TOLERANCE = 0.55


@dataclass(frozen=True)
class LyricLine:
    id: int
    text: str
    words: tuple[str, ...]


def parse_lyrics(lyrics: str) -> list[LyricLine]:
    lines = []
    for line_id, raw in enumerate(lyrics.splitlines(), 1):
        line = raw.strip()
        if not line or (line.startswith("[") and line.endswith("]")):
            continue
        words = tuple(word for word in line.split() if _key(word))
        if words:
            lines.append(LyricLine(line_id, line, words))
    if not lines:
        raise ValueError("Paste at least one line of lyrics.")
    return lines


_MATCH = 1
_SKIP_AUDIO = 2
_SKIP_TEXT = 3


def _ordered_matches(audio_keys: list[str], lyric_keys: list[str]) -> tuple[list[tuple[int, int]], bool]:
    """Match the whole audio draft to an ordered portion of the supplied text."""
    width = len(lyric_keys) + 1
    if len(audio_keys) * width > 5_000_000:
        raise ValueError("The excerpt and lyric sheet are too long to align together. Try a shorter excerpt.")
    trace = bytearray((len(audio_keys) + 1) * width)
    previous = [0] * width
    for row, audio_key in enumerate(audio_keys, 1):
        offset = row * width
        current = [-2 * row] + [0] * (width - 1)
        trace[offset] = _SKIP_AUDIO
        for column, lyric_key in enumerate(lyric_keys, 1):
            score, direction = previous[column] - 2, _SKIP_AUDIO
            if current[column - 1] - 3 > score:
                score, direction = current[column - 1] - 3, _SKIP_TEXT
            if audio_key and audio_key == lyric_key and previous[column - 1] + 5 >= score:
                score, direction = previous[column - 1] + 5, _MATCH
            current[column] = score
            trace[offset + column] = direction
        previous = current

    def backtrack(column: int) -> list[tuple[int, int]]:
        pairs = []
        row = len(audio_keys)
        while row and column:
            direction = trace[row * width + column]
            if direction == _MATCH:
                pairs.append((row - 1, column - 1))
                row, column = row - 1, column - 1
            elif direction == _SKIP_AUDIO:
                row -= 1
            else:
                column -= 1
        return pairs[::-1]

    end = max(range(width), key=previous.__getitem__)
    best = backtrack(end)
    if not best:
        return [], False
    best_audio = {index for index, _ in best}
    for endpoint, score in enumerate(previous):
        if endpoint == end or score < previous[end] - 1:
            continue
        alternate = backtrack(endpoint)
        if not alternate:
            continue
        disjoint = alternate[-1][1] < best[0][1] or alternate[0][1] > best[-1][1]
        alternate_audio = {index for index, _ in alternate}
        if disjoint and len(best_audio & alternate_audio) >= 0.8 * len(best_audio):
            return best, True
    return best, False


def _word(line_id: int, text: str, start=None, end=None, *, review=False) -> dict:
    return {"line": line_id, "text": text, "start": start, "end": end, "review": review}


def _manual_result(lines: list[LyricLine], warning: str) -> dict:
    return {
        "words": [_word(line.id, word, review=True) for line in lines for word in line.words],
        "lines": [{"id": line.id, "text": line.text, "status": "untimed"} for line in lines],
        "warnings": [warning],
    }


def _spoken_surface(text: str) -> str:
    # Display keeps the supplied text. The acoustic model receives only spoken characters.
    cleaned = "".join(
        char for char in unicodedata.normalize("NFKC", text).replace("’", "'")
        if char.isalnum() or char in "'-"
    )
    return cleaned.strip("'-")


def _force_line(model, tokenizer, samples, window_start, window_end, words, anchors):
    """Use Whisper's token-to-audio alignment on a bounded local window."""
    from faster_whisper.audio import pad_or_trim

    rate = WHISPER_SAMPLE_RATE
    extractor = model.feature_extractor
    start_sample = round(window_start * rate)
    wave = samples[start_sample:round(window_end * rate)]
    frames = min(extractor.nb_max_frames, wave.size // extractor.hop_length)
    if frames < 4 or max(wave.max(), -wave.min()) <= SILENCE_PEAK:
        return []
    groups = [
        tokenizer.encode(" " + _spoken_surface((anchors.get(i) or {}).get("text", text)))
        for i, text in enumerate(words)
    ]
    token_list = [token for group in groups for token in group]
    if not all(groups) or len(token_list) >= model.max_length - len(tokenizer.sot_sequence):
        return []
    features = pad_or_trim(extractor(wave), length=extractor.nb_max_frames)
    result = model.model.align(model.encode(features), tokenizer.sot_sequence, [token_list], frames)[0]
    times = {}
    for token_index, frame_index in result.alignments:
        times.setdefault(token_index, start_sample / rate + frame_index / model.tokens_per_second)
    timed = []
    begin = 0
    for group in groups:
        finish = begin + len(group)
        probabilities = result.text_token_probs[begin:finish]
        score = sum(probabilities) / len(probabilities) if probabilities else 0.0
        timed.append((times.get(begin), times.get(finish), score))
        begin = finish
    return timed


def _line_anchors(anchors):
    """Discard isolated draft words around a better-supported lyric phrase."""
    if not anchors:
        return {}
    groups = [[]]
    previous = None
    for position, word in sorted(anchors.items()):
        if previous is not None and word["start"] - previous["end"] > 1.65:
            groups.append([])
        groups[-1].append((position, word))
        previous = word
    stronger = [index for index, group in enumerate(groups) if len(group) > 1]
    if not stronger:
        return dict(groups[0])
    return dict(pair for group in groups[stronger[0]:stronger[-1] + 1] for pair in group)


def _retry_line_leader(model, samples, language, line, anchors, prior, following):
    """Re-listen without VAD when draft anchors leave a line's opening uncertain."""
    if not anchors or len(line.words) < 2:
        return anchors, set(), False
    first, last = min(anchors), max(anchors)
    opening = anchors[first]
    following_anchor = min((word["start"] for index, word in anchors.items() if index > first), default=None)
    opening_length = opening["end"] - opening["start"]
    # A decoder can stretch a leading word back to the end of the previous
    # phrase while placing the rest of its own phrase correctly.
    stretched = (
        first == 0 and opening_length >= 1.8 and following_anchor is not None and prior is not None
        and abs(opening["start"] - prior["end"]) <= 0.30
        and abs(following_anchor - opening["end"]) <= 0.12
    )
    isolated = first == 0 and (
        stretched or (opening_length < 1.4 and (
            following_anchor is None
            or (len(_key(line.words[0])) <= 2 and following_anchor - opening["end"] > 0.75)
        ))
    )
    if first == 0 and not isolated:
        return anchors, set(), False

    rate = WHISPER_SAMPLE_RATE
    begin = opening["start"]
    start = max(0.0, begin - 2.8)
    end = anchors[last]["end"] + 0.30
    if stretched:
        start = max(0.0, prior["end"] - 0.12)
    elif prior is not None and begin - prior["end"] <= 4.3:
        # A missing prefix benefits from a preceding audio cue. An isolated pickup
        # needs the repeat localized after the preceding line.
        start = max(0.0, prior["end"] - 0.05 if isolated else prior["start"] - 0.12)
    if isolated and not stretched:
        end = max(end, opening["end"] + 2.9)
    if following is not None:
        end = min(end, max(anchors[last]["end"], following["start"] - 0.02))
    end = min(end, samples.size / rate)

    def listen(window_start):
        window_start = max(window_start, end - 7.5)
        if end - window_start < 0.45:
            return {}
        start_sample = round(window_start * rate)
        original_start = start_sample / rate
        retry, _ = _draft_lyrics(
            samples[start_sample:round(end * rate)], end - original_start, model,
            # A stretched opener must agree with the known phrase body below.
            language=language, vad_filter=False, minimum_probability=0.40 if stretched else 0.48,
        )
        earliest = max(original_start + 0.12, prior["end"] - 0.06 if prior else 0.0)
        candidates = []
        for word in retry:
            placed = {**word, "start": word["start"] + original_start, "end": word["end"] + original_start}
            if placed["start"] >= earliest and placed["end"] <= end - 0.02:
                candidates.append(placed)
        pairs, ambiguous = _ordered_matches(
            [_key(word["text"]) for word in candidates], [_key(word) for word in line.words],
        )
        return {} if ambiguous else {index: candidates[audio_index] for audio_index, index in pairs}

    if isolated:
        matched = listen(start)
        body = {index: word for index, word in anchors.items() if index != 0}
        body_drift = [abs(matched[index]["start"] - word["start"]) for index, word in body.items() if index in matched]
        same_body = not body or (bool(body_drift) and max(body_drift) <= _RETRY_BODY_START_TOLERANCE)
        if (0 in matched and len(matched) >= min(3, len(line.words))
                and any(index > 0 and len(_key(line.words[index])) >= 3 for index in matched) and same_body):
            if stretched:
                replacement = matched[0]
                if (abs(replacement["start"] - opening["start"]) <= 0.30
                        and abs(replacement["end"] - opening["end"]) <= 0.18):
                    return anchors, set(), False
                if (replacement["start"] < opening["start"] + 0.35
                        or replacement["end"] - replacement["start"] > 1.35
                        or abs(replacement["end"] - following_anchor) > 0.18
                        or len(body_drift) < min(2, len(body))):
                    return body, set(), True
            recovered = {index: word for index, word in matched.items() if index not in body}
            return {**body, **recovered}, set(recovered), False
        # An isolated, unconfirmed pickup is weaker than the recognizable words after it.
        return body, set(), True

    starts = [start]
    short_start = max(0.0, begin - 2.44, prior["end"] + 0.30 if prior else 0.0)
    if short_start > start + 0.16:
        starts.insert(0, short_start)
    best = {}
    for window_start in starts:
        matched = listen(window_start)
        confirmed_body = any(
            index in anchors and abs(word["start"] - anchors[index]["start"]) <= _RETRY_BODY_START_TOLERANCE
            for index, word in matched.items()
        )
        if not confirmed_body:
            continue
        leaders = {
            index: word for index, word in matched.items()
            if (index < first and word["start"] < begin and word["end"] <= begin + 0.13
                and word["end"] - word["start"] <= 1.35)
        }
        if len(leaders) > len(best):
            best = leaders
        if len(best) == first:
            break
    return {**anchors, **best}, set(best), False


def _line_timings(model, tokenizer, samples, line, anchors, prior, following, recovered, rejected_leader):
    if not anchors:
        return [(None, None, True)] * len(line.words)

    first, last = min(anchors), max(anchors)
    begin, end = anchors[first]["start"], anchors[last]["end"]
    window_start = max(0.0, begin - min(1.8, 0.35 + 0.55 * first))
    window_end = min(
        samples.size / WHISPER_SAMPLE_RATE,
        end + min(2.2, 0.35 + 0.85 * (len(line.words) - 1 - last)),
    )
    if prior is not None:
        window_start = max(window_start, min(begin, prior["end"]))
    if following is not None:
        window_end = min(window_end, max(end, following["start"]))

    # A rejected opening stays in the output for manual review and out of DTW's token sequence.
    first_forced = int(rejected_leader)
    forced = []
    if (len(anchors) >= 2 or len(line.words) <= 4) and 0.04 < window_end - window_start <= 18.0:
        force_anchors = {index - first_forced: word for index, word in anchors.items()}
        forced = _force_line(model, tokenizer, samples, window_start, window_end, line.words[first_forced:], force_anchors)

    timings = [(None, None, True)] * first_forced
    ordered_anchors = sorted(anchors.items())
    for index in range(first_forced, len(line.words)):
        force_index = index - first_forced
        anchor = anchors.get(index)
        start, end, score = forced[force_index] if force_index < len(forced) else (None, None, 0.0)
        if start is not None and end is not None:
            start, end = max(window_start, start), min(window_end, end)
            # DTW begins at its window edge. Use the audible word anchor there.
            if anchor and force_index == 0 and start <= window_start + 0.041:
                start = anchor["start"]
            if anchor and index == len(line.words) - 1 and end >= window_end - 0.041:
                end = anchor["end"]
        valid = start is not None and end is not None and end - start >= 0.03
        if anchor:
            start_drift = 0.14 if index in recovered else 0.55
            end_drift = 0.25 if index in recovered else 0.65
            next_anchor = anchors.get(index + 1)
            if (not valid or score < 0.05 or abs(start - anchor["start"]) > start_drift
                    or abs(end - anchor["end"]) > end_drift
                    or (next_anchor is not None and start >= next_anchor["start"])):
                timings.append((anchor["start"], anchor["end"], True))
            else:
                timings.append((start, end, False))
            continue
        previous = next((word for i, word in reversed(ordered_anchors) if i < index), None)
        following_word = next((word for i, word in ordered_anchors if i > index), None)
        if not valid or score < 0.15:
            timings.append((None, None, True))
            continue
        if previous is not None:
            start = max(start, previous["end"])
        if following_word is not None:
            end = min(end, following_word["start"])
        if start <= window_start + 0.041 or not 0.03 <= end - start <= 1.8:
            timings.append((None, None, True))
            continue
        wave = samples[round(start * WHISPER_SAMPLE_RATE):round(end * WHISPER_SAMPLE_RATE)]
        if wave.size and max(wave.max(), -wave.min()) > SILENCE_PEAK:
            timings.append((start, end, True))
        else:
            timings.append((None, None, True))
    return timings


def align_excerpt(
    samples, offset: float, duration: float, model, lines: list[LyricLine], *, excerpt_only: bool = False,
) -> dict:
    """Return supplied words with timing evidence, clipped to the selected range."""
    from faster_whisper.tokenizer import Tokenizer

    source_end = samples.size / WHISPER_SAMPLE_RATE
    excerpt_end = min(source_end, offset + duration)
    if excerpt_end <= offset:
        raise ValueError("The selected excerpt contains no audio samples.")

    reference = [(line.id, index, _key(word)) for line in lines for index, word in enumerate(line.words)]
    # Provided excerpt words supply the match evidence. A speech activity gate
    # can discard quiet sung pickups and refrains before there is a chance to match them.
    draft, language = _draft_lyrics(samples, source_end, model, vad_filter=not excerpt_only)
    if excerpt_only:
        # Audio outside the selection helps Whisper listen at its edges but
        # cannot claim words the user supplied specifically for this excerpt.
        draft = [word for word in draft if word["end"] > offset and word["start"] < excerpt_end]
    pairs, ambiguous = _ordered_matches(
        [_key(word["text"]) for word in draft],
        [key for _, _, key in reference],
    )
    selected_audio = {
        index for index, word in enumerate(draft) if word["end"] > offset and word["start"] < excerpt_end
    }
    selected = [(i, j) for i, j in pairs if i in selected_audio]
    keys = {reference[j][2] for _, j in selected}
    enough_words = len(selected) >= min(3, len(reference))
    enough_evidence = len(keys) >= min(2, len(reference)) and any(len(key) >= 3 for key in keys)
    if not enough_words or not enough_evidence or len(selected) * 4 < len(selected_audio):
        return _manual_result(lines, "The supplied lyrics did not match this excerpt closely enough for automatic timing. Check the lyric sheet or set timings manually.")

    first_id, last_id = reference[selected[0][1]][0], reference[selected[-1][1]][0]
    selected_lines = lines if excerpt_only else [line for line in lines if first_id <= line.id <= last_id]
    anchors_by_line = {}
    for audio_index, lyric_index in pairs:
        line_id, word_index, _ = reference[lyric_index]
        anchors_by_line.setdefault(line_id, {})[word_index] = draft[audio_index]
    anchors_by_line = {line_id: _line_anchors(anchors) for line_id, anchors in anchors_by_line.items()}
    duplicate_keys = {}
    for line in selected_lines:
        line_key = tuple(_key(word) for word in line.words)
        duplicate_keys.setdefault(line_key, []).append(line.id)
    uncertain_lines = {
        line_id
        for group in duplicate_keys.values()
        if len(group) > 1 and any(line_id not in anchors_by_line for line_id in group)
        for line_id in group
    }
    if ambiguous:
        uncertain_lines.update(line.id for line in selected_lines)

    tokenizer = Tokenizer(model.hf_tokenizer, model.model.is_multilingual, task="transcribe", language=language)
    words, line_groups = [], []
    for line in selected_lines:
        prior = next((group[max(group)] for line_id, group in reversed(anchors_by_line.items()) if line_id < line.id), None)
        following = next((group[min(group)] for line_id, group in anchors_by_line.items() if line_id > line.id), None)
        anchors = anchors_by_line.get(line.id, {})
        anchors, recovered, rejected_leader = _retry_line_leader(model, samples, language, line, anchors, prior, following)
        timings = _line_timings(model, tokenizer, samples, line, anchors, prior, following, recovered, rejected_leader)
        line_words = []
        for index, (text, timing) in enumerate(zip(line.words, timings)):
            start, end, review = timing
            if start is None and not excerpt_only:
                preceding = next((entry for entry in reversed(timings[:index]) if entry[0] is not None), None)
                following_word = next((entry for entry in timings[index + 1:] if entry[0] is not None), None)
                if (preceding and preceding[1] >= excerpt_end) or (following_word and following_word[0] <= offset):
                    continue
            if start is not None:
                if end <= offset or start >= excerpt_end:
                    if not excerpt_only:
                        continue
                    start, end, review = None, None, True
                else:
                    start, end = float(max(offset, start) - offset), float(min(excerpt_end, end) - offset)
            line_words.append(_word(
                line.id, text, start, end, review=review or index in recovered or line.id in uncertain_lines,
            ))
        if line_words:
            line_groups.append((line, line_words))
            words.extend(line_words)

    # Forced spans and draft fallback words can overlap at a boundary.
    previous = None
    for word in words:
        if word["start"] is None:
            continue
        if previous and previous["end"] > word["start"]:
            if previous["start"] >= word["start"]:
                word.update(start=None, end=None, review=True)
                continue
            previous.update(end=word["start"], review=True)
        previous = word
    output_lines = []
    for line, line_words in line_groups:
        if excerpt_only and len(line_words) >= 2:
            pickup, next_word = line_words[:2]
            # A long lead from a short opening word can come from Whisper
            # stretching it to reach the phrase's uncertain next word.
            if (len(_key(pickup["text"])) <= 2 and pickup["start"] is not None
                    and next_word["start"] is not None and next_word["review"]
                    and next_word["start"] - pickup["start"] >= 0.75):
                pickup["review"] = True
        if all(word["start"] is None for word in line_words):
            status = "untimed"
        elif any(word["review"] for word in line_words):
            status = "review"
        else:
            status = "aligned"
        output_lines.append({"id": line.id, "text": line.text, "status": status})

    warnings = []
    if uncertain_lines:
        warnings.append("Repeated lyrics had more than one plausible position. Check the highlighted lines.")
    if any(line["status"] != "aligned" for line in output_lines):
        warnings.append("Review flagged words and set timings for any words the recording could not place.")
    if not words:
        return _manual_result(selected_lines, "No supplied lyrics could be timed inside this excerpt.")
    return {"words": words, "lines": output_lines, "warnings": warnings}
