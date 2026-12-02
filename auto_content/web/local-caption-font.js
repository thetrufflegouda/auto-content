const defaultFace = { family: "Arial, sans-serif", weight: 700, pending: null };
const faces = new Map();

export function localCaptionFace(name) {
  if (!name || name === "default") return defaultFace;
  if (faces.has(name)) return faces.get(name);

  const quoted = '"' + name.replace(/["\\]/g, "\\$&") + '"';
  const face = { family: quoted + ", Arial, sans-serif", weight: 400, pending: null };
  faces.set(name, face);
  if (typeof FontFace !== "function" || !globalThis.document?.fonts) return face;

  // Windows exposes some installed styles by full font name without exposing a CSS family.
  const alias = "AutoContentCaptionFont" + faces.size;
  face.pending = (async () => {
    try {
      const exact = await new FontFace(alias, "local(" + quoted + ")").load();
      document.fonts.add(exact);
      face.family = alias + ", " + face.family;
      return true;
    } catch {
      return false;
    }
  })().finally(() => { face.pending = null; });
  return face;
}
