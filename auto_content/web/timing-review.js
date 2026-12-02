import { clipFPS } from "./clip-edits.js";

export function createTimingReview({
  audio, loopButton, speedSelect, getRange, getReady,
  onLoopChange = () => {}, onError = () => {},
}) {
  let looping = false;
  let loopRange = null;
  let availableRange = null;
  let auditionRange = null;
  let playbackStarted = false;

  function update() {
    const ready = getReady();
    availableRange = ready ? getRange() : null;
    if (availableRange && availableRange.end - availableRange.start < 1 / clipFPS) availableRange = null;

    const active = looping ? availableRange : null;
    const changed = active?.start !== loopRange?.start || active?.end !== loopRange?.end;
    loopRange = active;
    loopButton.disabled = !availableRange;
    loopButton.setAttribute("aria-pressed", String(Boolean(loopRange)));
    speedSelect.disabled = !ready;
    if (changed) onLoopChange(loopRange);
    return loopRange;
  }

  function setAuditionRange(range) {
    auditionRange = range;
  }

  function playbackRange() {
    return auditionRange || loopRange;
  }

  function beforePlay() {
    const range = playbackRange();
    if (range && (audio.currentTime < range.start || audio.currentTime >= range.end)) {
      audio.currentTime = range.start;
    }
  }

  function keepInLoop() {
    if (!audio.paused && !audio.seeking) beforePlay();
    return Boolean(playbackRange());
  }

  function toggle() {
    if (!availableRange) return;
    looping = !looping;
    update();
    if (looping && audio.paused) beforePlay();
  }

  function reset() {
    playbackStarted = false;
    looping = false;
    auditionRange = null;
    update();
  }

  loopButton.title = "Loop from In to Out (L)";
  loopButton.addEventListener("click", toggle);
  speedSelect.addEventListener("change", () => {
    const rate = Number(speedSelect.value);
    audio.defaultPlaybackRate = rate;
    audio.playbackRate = rate;
  });
  audio.addEventListener("play", () => { playbackStarted = true; });
  audio.addEventListener("pause", () => { if (!audio.ended) playbackStarted = false; });
  audio.addEventListener("ended", () => {
    // The final Out marker can coincide with the soundtrack's end.
    const range = playbackRange();
    if (!playbackStarted || !range || !getReady()) return;
    playbackStarted = false;
    audio.currentTime = range.start;
    void audio.play().catch(onError);
  });

  return { update, setAuditionRange, beforePlay, keepInLoop, toggle, reset };
}
