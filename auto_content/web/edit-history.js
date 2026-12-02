export function createEditHistory({ limit = 100, onChange = () => {} } = {}) {
  let past = [];
  let future = [];
  let applying = false;

  function labels() {
    return { undo: past.at(-1)?.label ?? null, redo: future.at(-1)?.label ?? null };
  }

  function record(lane, edit) {
    if (applying) return;
    past.push({ lane, ...edit });
    if (past.length > limit) past.shift();
    future = [];
    onChange();
  }

  function apply(from, to, direction) {
    const edit = from.at(-1);
    if (applying || !edit) return false;
    applying = true;
    try {
      if (edit[direction]() === false) return false;
      from.pop();
      to.push(edit);
    } finally {
      applying = false;
    }
    onChange();
    return true;
  }

  function discard(lane) {
    past = past.filter((edit) => edit.lane !== lane);
    future = future.filter((edit) => edit.lane !== lane);
    onChange();
  }

  function clear() {
    past = [];
    future = [];
    onChange();
  }

  return { labels, record, discard, clear,
    undo: () => apply(past, future, "undo"),
    redo: () => apply(future, past, "redo"),
  };
}
