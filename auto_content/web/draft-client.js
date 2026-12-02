export function createDraftClient({ api, snapshot, onStatus, acknowledge = null, delay = 350 }) {
  let revision = null;
  let saved = null;
  let pending = null;
  let timer = 0;
  let changeVersion = 0;
  let savedVersion = 0;
  let attempt = null;

  function start(initialRevision) {
    revision = initialRevision;
    saved = JSON.stringify(snapshot());
    if (revision) onStatus("Draft saved locally.");
  }

  function queue() {
    if (revision === null) return;
    changeVersion += 1;
    clearTimeout(timer);
    timer = setTimeout(() => void flush(), delay);
  }

  function flush() {
    clearTimeout(timer);
    if (revision === null) return Promise.resolve(true);
    changeVersion += 1;
    if (pending) return pending;
    pending = Promise.resolve().then(async () => {
      while (attempt || savedVersion !== changeVersion) {
        if (!attempt) {
          const draft = snapshot();
          const serialized = JSON.stringify(draft);
          if (draft === null || serialized === saved) {
            savedVersion = changeVersion;
            continue;
          }
          attempt = { body: { revision, draft: JSON.parse(serialized), writeId: crypto.randomUUID() },
            serialized, version: changeVersion };
        }
        onStatus("Saving draft…");
        const result = await api("/api/draft", attempt.body);
        revision = result.revision;
        saved = acknowledge ? JSON.stringify(acknowledge(attempt.body.draft)) : attempt.serialized;
        savedVersion = attempt.version;
        attempt = null;
      }
      if (revision) onStatus("Draft saved locally.");
      return true;
    }).catch((error) => {
      // A lost response may have committed the snapshot. Retry the same write before sending new edits.
      if (error.status >= 400 && error.status < 500) attempt = null;
      onStatus(error.message || "The draft could not be saved.", true);
      return false;
    }).finally(() => { pending = null; });
    return pending;
  }

  return { start, queue, flush, revision: () => revision };
}
