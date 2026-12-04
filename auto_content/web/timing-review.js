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
  let playbackSince = null;
  let playbackRate = null;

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
      playbackSince = null;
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
    playbackSince = null;
    looping = false;
    auditionRange = null;
    update();
  }

  function resumeClock() {
    playbackSince = !audio.paused && !audio.seeking && audio.readyState >= 3 ? performance.now() : null;
    playbackRate = audio.playbackRate;
  }

  function inputTime(event) {
    const time = audio.readyState ? audio.currentTime : null;
    const stamp = event?.timeStamp;
    if (time === null || !Number.isFinite(stamp) || playbackSince === null || stamp < playbackSince || audio.paused
      || audio.ended || audio.seeking || audio.readyState < 3 || audio.playbackRate !== playbackRate) return time;
    const elapsed = performance.now() - stamp;
    // Use the time the input arrived while the soundtrack has a continuous clock.
    return elapsed < 0 ? time : Math.max(0, time - elapsed * playbackRate / 1000);
  }

  loopButton.title = "Loop from In to Out";
  loopButton.addEventListener("click", toggle);
  speedSelect.addEventListener("change", () => {
    const rate = Number(speedSelect.value);
    audio.defaultPlaybackRate = rate;
    audio.playbackRate = rate;
  });
  audio.addEventListener("play", () => { playbackStarted = true; });
  for (const event of ["playing", "seeked", "ratechange"]) audio.addEventListener(event, resumeClock);
  for (const event of ["waiting", "seeking", "pause", "ended", "emptied"]) {
    audio.addEventListener(event, () => { playbackSince = null; });
  }
  audio.addEventListener("pause", () => { if (!audio.ended) playbackStarted = false; });
  audio.addEventListener("ended", () => {
    // The final Out marker can coincide with the soundtrack's end.
    const range = playbackRange();
    if (!playbackStarted || !range || !getReady()) return;
    playbackStarted = false;
    audio.currentTime = range.start;
    void audio.play().catch(onError);
  });

  return { update, setAuditionRange, beforePlay, keepInLoop, reset, inputTime };
}
