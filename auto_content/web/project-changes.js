function fingerprint(value) {
  return JSON.stringify(value, (_, item) => {
    if (!item || typeof item !== "object" || Array.isArray(item)) return item;
    return Object.fromEntries(Object.keys(item).sort().map((key) => [key, item[key]]));
  });
}

function cutPlan(plan) {
  if (!plan) return null;
  return {
    cutStart: plan.cutStart, footage: plan.footage,
    cuts: plan.cuts.map(({ file, start, end, source_start, footageLook }) => ({ file, start, end, source_start, footageLook })),
  };
}

export function editorProjectFingerprint(draft, retainedPlan = null) {
  if (!draft) return null;
  const { playhead, songId, audioBound, lyricsCurrent, plan, ...edit } = draft;
  return fingerprint({ ...edit, plan: cutPlan(plan ?? retainedPlan) });
}

export function batchProjectFingerprint({ rows }) {
  return fingerprint(rows.map(({ selected, plan, ...row }) => ({
    ...row, plan: plan ? cutPlan({ ...plan, cutStart: undefined }) : null,
  })));
}

export function projectHasChanges(editor, batch, baseline) {
  if (editor !== null && editor !== baseline.editor) return true;
  if (!batch) return false;
  const original = baseline.batch?.key === batch.key ? baseline.batch.current : batch.initial;
  return batch.current !== original;
}
