import { clipFPS } from "./clip-edits.js";
import { createLiveLyrics } from "./live-lyrics.js";

const jsonPost = { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" };

async function request(path, options) {
  const response = await fetch(path, options);
  if (response.ok) return response;
  const result = await response.json().catch(() => null);
  throw new Error(result?.error || "The local app could not prepare export captions.");
}

function encodeFrame(canvas) {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (blob) resolve(blob);
      else reject(new Error("The caption frame could not be encoded."));
    }, "image/png");
  });
}

function sameFrame(previous, next) {
  return previous && previous.length === next.length && next.every((byte, index) => byte === previous[index]);
}

export async function prepareExportCaptions(id, { onProgress, signal } = {}) {
  const base = "/api/export-captions/" + encodeURIComponent(id);
  let canvas;
  let canceling = false;
  const cancel = () => {
    if (canceling) return;
    canceling = true;
    void fetch(base + "/cancel", { ...jsonPost, keepalive: true }).catch(() => {});
  };
  const checkAbort = () => {
    if (signal?.aborted) throw new DOMException("The export was canceled.", "AbortError");
  };
  signal?.addEventListener("abort", cancel, { once: true });

  try {
    checkAbort();
    const response = await request(base, { signal });
    const { words, settings, duration, frames, fps } = await response.json();
    if (frames === 0) return;
    if (!Number.isInteger(frames) || frames < 1 || fps !== clipFPS || !Number.isFinite(duration)
      || duration <= 0 || !Array.isArray(words) || !settings) {
      throw new Error("The caption export timeline is unavailable.");
    }
    onProgress?.("Preparing captions…");
    canvas = document.createElement("canvas");
    const captions = createLiveLyrics(canvas);
    await captions.set({ words, settings, duration });

    let previous;
    let lastPercent = 0;
    for (let index = 0; index < frames; index += 1) {
      checkAbort();
      const percent = Math.floor(index * 10 / frames) * 10;
      if (percent !== lastPercent) {
        lastPercent = percent;
        onProgress?.("Preparing captions · " + percent + "%");
      }
      const changed = captions.render(index / fps);
      if (!changed && index !== 0) continue;
      const blob = await encodeFrame(canvas);
      const bytes = new Uint8Array(await blob.arrayBuffer());
      if (sameFrame(previous, bytes)) continue;
      await request(base + "/frame?index=" + index, {
        method: "POST", headers: { "Content-Type": "image/png" }, body: blob, signal,
      });
      previous = bytes;
    }
    await request(base + "/finish", { ...jsonPost, signal });
  } catch (error) {
    cancel();
    throw error;
  } finally {
    signal?.removeEventListener("abort", cancel);
    if (canvas) canvas.width = canvas.height = 1;
  }
}
