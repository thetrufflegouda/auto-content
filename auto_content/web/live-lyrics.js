import { clipFPS as framesPerSecond } from "./clip-edits.js";
import { captionOnsetFrame, captionWordText, groupLyricPhrases } from "./lyric-phrases.js";
import { localCaptionFace } from "./local-caption-font.js";

const frameSizes = { "9:16": [1080, 1920], "1:1": [1080, 1080], "16:9": [1920, 1080] };
const measureSize = 40;
const faceScales = new Map();
const appearanceDefaults = {
  textSize: 100, textTracking: 0, textStretchX: 100, textStretchY: 100,
  textOutline: 4, textOutlineColor: "#000000", textShadow: 2, textShadowAngle: 45,
  textShadowSoftness: 4, textShadowColor: "#000000", textGlow: 0, textGlowColor: "#f5f7fa",
  textMotion: "none", textMotionDuration: .22,
};
const wordDefaults = {
  font: "default", accent: "#f5f7fa", letterCase: "original", textBlur: 0, textGrain: 0,
  ...appearanceDefaults,
};

function captionAppearance(settings) {
  const overrides = Object.entries(appearanceDefaults).filter(([key]) => settings[key] != null);
  if (settings.captions !== "single" && !overrides.length) return null;
  const look = { ...appearanceDefaults, ...Object.fromEntries(overrides.map(([key]) => [key, settings[key]])) };
  return {
    size: look.textSize / 100, tracking: look.textTracking, stretchX: look.textStretchX / 100,
    stretchY: look.textStretchY / 100, outline: look.textOutline / 100, outlineColor: look.textOutlineColor,
    shadow: look.textShadow / 100, shadowSoftness: look.textShadowSoftness / 100,
    shadowAngle: look.textShadowAngle * Math.PI / 180, shadowColor: look.textShadowColor,
    glow: look.textGlow / 100, glowColor: look.textGlowColor,
    motion: look.textMotion, motionDuration: look.textMotionDuration,
  };
}

function captionFont(context, name) {
  const face = localCaptionFace(name);
  let metrics = faceScales.get(name);
  if (!metrics) {
    metrics = { native: null, provisional: 1, family: null };
    faceScales.set(name, metrics);
    // The browser's measured height is a usable fallback for pages without the Windows font service.
    metrics.pending = (async () => {
      try {
        const response = await fetch(`/api/font-metrics?${new URLSearchParams({ family: name })}`);
        if (!response.ok) {
          if (response.status >= 500) faceScales.delete(name);
          return false;
        }
        const { scale } = await response.json();
        if (!Number.isFinite(scale) || scale <= 0) return false;
        metrics.native = scale;
        return Math.abs(metrics.provisional - scale) >= .0001;
      } catch {
        faceScales.delete(name);
        return false;
      } finally {
        metrics.pending = null;
      }
    })();
  }
  function measureProvisionalScale() {
    if (metrics.native !== null || metrics.family === face.family) return;
    const sampleSize = 512;
    context.font = `${face.weight} ${sampleSize}px ${face.family}`;
    const { fontBoundingBoxAscent, fontBoundingBoxDescent } = context.measureText("Hg");
    const faceHeight = fontBoundingBoxAscent + fontBoundingBoxDescent;
    metrics.family = face.family;
    metrics.provisional = faceHeight > 0 && Number.isFinite(faceHeight) ? sampleSize / faceHeight : 1;
  }
  measureProvisionalScale();
  return {
    font: (size) => `${face.weight} ${size * (metrics.native ?? metrics.provisional)}px ${face.family}`,
    measureProvisionalScale,
    pending: [face.pending, metrics.pending].filter(Boolean),
  };
}

function captionPhrases(words, duration, settings, overrideLook) {
  const phrases = groupLyricPhrases(words, duration, settings.aspect,
    (text) => captionWordText(text, settings.letterCase));
  return phrases.map((line, index) => {
    const nextStart = phrases[index + 1]?.[0].start ?? duration;
    const timed = line.map(({ text, start, end, source }) => {
      const look = source.styleOverride && overrideLook(source.styleOverride);
      return {
        text: look ? captionWordText(source.text, look.letterCase) : text,
        breakBefore: source.breakBefore === true, look,
        paragraphLayout: source.styleOverride?.layout, paragraphSpacing: source.styleOverride?.lineSpacing,
        start, end: Math.min(nextStart, end), frame: captionOnsetFrame(start),
      };
    });
    const start = timed[0].start;
    const end = timed.reduce((last, word) => Math.max(last, word.end), start);
    return { words: timed, start, end, startFrame: timed[0].frame, mixed: timed.some((word) => word.look) };
  });
}

function captionLayerMetrics(box, blur) {
  const shortSide = Math.min(box[2] - box[0], box[3] - box[1]);
  const blurLimit = Math.min(8, shortSide / 24);
  const sigma = Math.min(shortSide, (blur || 0) / 100 * blurLimit);
  return {
    sigma,
    padding: Math.max(0, Math.min(Math.max(10, Math.ceil(3 * Math.max(blurLimit, sigma)) + 6),
      Math.floor((shortSide - 2) / 4))),
  };
}

function defaultCaptionBounds(aspect, width, height) {
  if (aspect === "9:16") return [230, 490, 850, 1430];
  const marginX = Math.round(width * .09);
  const marginY = Math.round(height * .13);
  return [marginX, marginY, width - marginX, height - marginY];
}

function captionBounds(settings, width, height) {
  const custom = settings.lyricBox;
  if (custom) {
    const raw = [custom.x * width, custom.y * height, (custom.x + custom.width) * width, (custom.y + custom.height) * height];
    const outer = raw.map((edge, index) => (index < 2 ? Math.ceil((edge - 1e-8) / 2) : Math.floor((edge + 1e-8) / 2)) * 2);
    const { padding, sigma } = captionLayerMetrics(outer, settings.textBlur);
    return { outer, content: outer.map((edge, index) => edge + (index < 2 ? padding : -padding)), sigma };
  }
  const content = defaultCaptionBounds(settings.aspect, width, height);
  if (!settings.textBlur && !settings.textGrain) return { outer: content, content, sigma: 0 };
  const { padding, sigma } = captionLayerMetrics(content, settings.textBlur);
  // Only the texture layer needs room beyond the text and chroma-aligned edges.
  const outer = content.map((edge, index) => index < 2
    ? Math.floor((edge - padding) / 2) * 2 : Math.ceil((edge + padding) / 2) * 2);
  return { outer, content, sigma };
}

export function defaultLyricBox(settings) {
  const [width, height] = frameSizes[settings.aspect] || frameSizes["9:16"];
  const content = defaultCaptionBounds(settings.aspect, width, height);
  // An authored box reserves an effect margin. Include it on the starting box so a move keeps the usable area.
  const { padding } = captionLayerMetrics(content, 0);
  const [left, top, right, bottom] = content;
  return { x: (left - padding) / width, y: (top - padding) / height,
    width: (right - left + 2 * padding) / width, height: (bottom - top + 2 * padding) / height };
}

function captionSpill(appearance, size) {
  if (!appearance) return 0;
  const shadow = appearance.shadow ? appearance.shadow + 2 * appearance.shadowSoftness : 0;
  const motion = { slide: .22, blur: .18 }[appearance.motion] || 0;
  return size * (appearance.outline + Math.max(shadow, 2 * appearance.glow, motion));
}

function captionArea(settings, width, height, spill) {
  const { outer, content, sigma } = captionBounds(settings, width, height);
  const [left, top, right, bottom] = content;
  const innerSide = Math.min(right - left, bottom - top);
  const rasterLimit = Math.max(right - left, bottom - top);
  const wantedInset = Math.max(5, Math.min(Math.ceil(spill) + 2, Math.floor((innerSide - 2) / 4)));
  const inset = Math.max(0, Math.min(wantedInset, Math.floor((innerSide - 1) / 2)));
  return { outer, left: left + inset, top: top + inset, right: right - inset, bottom: bottom - inset, rasterLimit, sigma };
}

function wrappedRows(tokens, size, width, useInk) {
  const scale = size / measureSize;
  const gap = size * .25;
  const rows = [{ tokens: [], width: 0 }];
  for (const token of tokens) {
    const tokenWidth = (useInk ? token.ink : token.advance) * scale;
    let row = rows.at(-1);
    if (row.tokens.length && (token.breakBefore || row.width + gap + tokenWidth > width)) {
      row = { tokens: [], width: 0 };
      rows.push(row);
    }
    if (row.tokens.length) row.width += gap;
    row.tokens.push({ ...token, width: tokenWidth });
    row.width += tokenWidth;
  }
  return rows;
}

function blockHeight(rowCount, pitch, ascent, descent) {
  return (rowCount > 1 ? (rowCount - 1) * pitch : 0) + ascent + descent;
}

function measurePhrase(context, phrase, style) {
  context.textBaseline = "alphabetic";
  context.textAlign = "left";
  const measurements = new Map();
  let measuring = null;
  return phrase.words.flatMap((word, index) => {
    const look = word.look || style.wordLook;
    const { appearance, ratio } = look;
    const stretchX = appearance?.stretchX || 1;
    const stretchY = appearance?.stretchY || 1;
    if (look !== measuring) {
      measuring = look;
      context.font = look.font(measureSize);
      context.letterSpacing = (appearance?.tracking || 0) * measureSize + "px";
    }
    if (!measurements.has(look)) measurements.set(look, new Map());
    const metrics = measurements.get(look);
    return word.text.split(" ").map((text, part) => {
      if (!metrics.has(text)) {
        const measured = context.measureText(text);
        const left = measured.actualBoundingBoxLeft || 0;
        const ink = Math.max(1, left + (measured.actualBoundingBoxRight ?? measured.width));
        metrics.set(text, {
          left: left * stretchX,
          ink: ink * stretchX * ratio,
          advance: Math.max(ink, measured.width) * stretchX * ratio,
          ascent: (measured.actualBoundingBoxAscent ?? measureSize * .8) * stretchY * ratio,
          descent: (measured.actualBoundingBoxDescent ?? measureSize * .2) * stretchY * ratio,
        });
      }
      const breakBefore = part === 0 && style.mode !== "single" && word.breakBefore;
      return { text, index, breakBefore, look, ...metrics.get(text) };
    });
  });
}

function fittedSize(sizeLimit, fits) {
  let low = 1;
  let high = Math.floor(sizeLimit);
  if (high < 1 || !fits(1)) {
    // Subpixel sizes are useful for extremely wide words and tall authored blocks.
    low = 0;
    high = Math.min(1, sizeLimit);
    for (let step = 0; step < 20; step += 1) {
      const candidate = low + (high - low) / 2;
      if (fits(candidate)) low = candidate;
      else high = candidate;
    }
    return Math.max(Number.MIN_VALUE, low);
  }
  while (low < high) {
    const candidate = low + Math.ceil((high - low) / 2);
    if (fits(candidate)) low = candidate;
    else high = candidate - 1;
  }
  return low;
}

function paragraphRuns(phrase, tokens, style) {
  if (!phrase.words.some(({ paragraphLayout, paragraphSpacing }) =>
    paragraphLayout !== undefined || paragraphSpacing !== undefined)) return null;
  const runs = [];
  for (const token of tokens) {
    const { paragraphLayout, paragraphSpacing } = phrase.words[token.index];
    let run = runs.at(-1);
    if (!run || run.explicitLayout !== paragraphLayout || run.explicitSpacing !== paragraphSpacing) {
      run = {
        explicitLayout: paragraphLayout, explicitSpacing: paragraphSpacing,
        layout: paragraphLayout ?? style.layout, scale: 0, tokens: [],
      };
      runs.push(run);
    }
    run.tokens.push(token);
    run.scale = Math.max(run.scale, token.look.ratio * (token.look.appearance?.stretchY || 1));
  }
  const limit = style.area.rasterLimit * 1000;
  for (const run of runs) {
    run.lineSpacing = Math.min(limit, run.explicitSpacing ?? style.lineSpacing);
    run.spacing = run.lineSpacing * run.scale;
  }
  return runs;
}

function singleWordRuns(runs) {
  const byWord = new Map();
  for (const { layout, lineSpacing, tokens } of runs) {
    for (const token of tokens) {
      if (!byWord.has(token.index)) {
        const scale = token.look.ratio * (token.look.appearance?.stretchY || 1);
        byWord.set(token.index, { layout, spacing: lineSpacing * scale, tokens: [] });
      }
      byWord.get(token.index).tokens.push(token);
    }
  }
  return byWord;
}

function rightToLeft(tokens) {
  const script = tokens.map((token) => token.text).join("").match(/\p{L}/u)?.[0] || "";
  return /[\p{Script=Arabic}\p{Script=Hebrew}\p{Script=Syriac}\p{Script=Thaana}]/u.test(script);
}

function separateRows(runs, size, width, mode, count = Infinity) {
  return runs.flatMap(({ layout, spacing, tokens }) => {
    if (mode === "reveal" && tokens[0].index >= count) return [];
    const visible = mode === "reveal" && layout === "justify" ? tokens.filter((token) => token.index < count) : tokens;
    const rtl = count === Infinity ? undefined : rightToLeft(visible);
    return wrappedRows(visible, size, width, true).map((row, index) => ({
      ...row, layout, spacing, rtl, first: index === 0,
    }));
  });
}

function rowAdvance(rows, size) {
  return rows.slice(0, -1).reduce((total, row) => total + row.spacing * size, 0);
}

function fitPhrase(context, phrase, style) {
  const tokens = measurePhrase(context, phrase, style);
  const { area, spacing, positioned, justify } = style;
  const ascent = Math.max(...tokens.map((token) => token.ascent));
  const descent = Math.max(...tokens.map((token) => token.descent));
  const width = Math.max(1, area.right - area.left);
  const height = Math.max(1, area.bottom - area.top);
  const runs = paragraphRuns(phrase, tokens, style);
  const singles = runs && style.mode === "single" ? singleWordRuns(runs) : null;
  const stacks = singles ? [...singles.values()].map((run) => [run]) : runs ? [runs] : [];
  const widest = Math.max(...tokens.map((token) => positioned || runs ? token.ink : token.advance));
  const widthLimit = width * measureSize / widest;
  const requiredRows = 1 + tokens.slice(1).filter((token) => token.breakBefore).length;
  const minimumHeight = runs ? (ascent + descent) / measureSize
    : blockHeight(requiredRows, spacing, ascent / measureSize, descent / measureSize);
  const sizeLimit = Math.min(widthLimit, height / minimumHeight, style.nominalSize);
  function fits(candidate) {
    const scale = candidate / measureSize;
    if (runs) {
      return stacks.every((stack) => {
        const rows = separateRows(stack, candidate, width, style.mode);
        return rowAdvance(rows, candidate) + (ascent + descent) * scale <= height
          && rows.every((row) => row.width <= width);
      });
    }
    const rows = wrappedRows(tokens, candidate, width, positioned);
    return blockHeight(rows.length, spacing * candidate, ascent * scale, descent * scale) <= height
      && rows.every((row) => row.width <= width);
  }
  const size = fittedSize(sizeLimit, fits);
  return {
    tokens, size, width, runs, singles,
    ascent: ascent * size / measureSize, descent: descent * size / measureSize,
    rtl: rightToLeft(tokens),
    rows: runs || justify || style.mode === "single" ? null : wrappedRows(tokens, size, width, positioned),
  };
}

function noisePattern(context, strength) {
  const tile = document.createElement("canvas");
  tile.width = tile.height = 64;
  const tileContext = tile.getContext("2d");
  const data = tileContext.createImageData(tile.width, tile.height);
  let seed = 421;
  for (let offset = 0; offset < data.data.length; offset += 4) {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    const tone = seed & 0x100 ? 0 : 255;
    data.data[offset] = data.data[offset + 1] = data.data[offset + 2] = tone;
    data.data[offset + 3] = Math.round((seed >>> 24) * strength * .0035);
  }
  tileContext.putImageData(data, 0, 0);
  return context.createPattern(tile, "repeat");
}

function clipArea(context, area) {
  const [left, top, right, bottom] = area.outer;
  context.beginPath();
  context.rect(left, top, right - left, bottom - top);
  context.clip();
}

function drawStyledGlyphs(context, glyphs, size, ascent, look, mode, frame, phrase) {
  const shadowDistance = size * look.shadow;
  const shadowX = Math.cos(look.shadowAngle) * shadowDistance;
  const shadowY = Math.sin(look.shadowAngle) * shadowDistance;
  const glowWidth = size * look.glow;
  const animatedWord = mode === "single" || mode === "reveal";
  const layers = [];
  if (look.glow) layers.push({ tint: look.glowColor, opacity: .75, size: glowWidth * .55, blur: glowWidth * .75, x: 0, y: 0 });
  if (look.shadow) layers.push({ tint: look.shadowColor, opacity: .72, size: 0, blur: size * look.shadowSoftness, x: shadowX, y: shadowY });
  layers.push({ tint: null, opacity: 1, size: 0, blur: 0, x: 0, y: 0 });
  context.letterSpacing = look.tracking * size + "px";
  const poses = glyphs.map(({ token, x, y, fill, rtl }) => {
    const onset = animatedWord ? phrase.words[token.index].frame : phrase.startFrame;
    const time = (frame - onset) / framesPerSecond;
    const u = look.motion === "none" ? 1 : Math.max(0, Math.min(1, time / look.motionDuration));
    const opacity = 1 - (1 - u) ** 3;
    const remaining = 1 - opacity;
    const scale = look.motion === "pop" ? 1 - .22 * remaining : 1;
    return {
      token, x: x + (scale - 1) * token.left * size / measureSize, y: y + (scale - 1) * ascent +
        (look.motion === "slide" ? size * .22 * remaining : 0), fill, opacity, scale, rtl,
      blur: look.motion === "blur" ? size * .09 * remaining : 0,
    };
  });
  const averageStretch = Math.sqrt(look.stretchX * look.stretchY);
  for (const layer of layers) {
    for (const pose of poses) {
      if (!pose.opacity) continue;
      context.save();
      context.globalAlpha = pose.opacity * layer.opacity;
      if (pose.rtl !== undefined) context.direction = pose.rtl ? "rtl" : "ltr";
      const extraBlur = layer.blur + pose.blur;
      if (extraBlur) context.filter = `blur(${extraBlur}px)`;
      context.translate(pose.x + layer.x, pose.y + layer.y);
      context.scale(look.stretchX * pose.scale, look.stretchY * pose.scale);
      const outlineWidth = size * look.outline * pose.scale + layer.size;
      if (outlineWidth) {
        context.strokeStyle = layer.tint || look.outlineColor;
        context.lineWidth = 2 * outlineWidth / (averageStretch * pose.scale);
        context.strokeText(pose.token.text, 0, 0);
      }
      context.fillStyle = layer.tint || pose.fill;
      context.fillText(pose.token.text, 0, 0);
      context.restore();
    }
  }
}

function phraseGlyphs(phrase, count, style) {
  const { size, width, ascent, descent, rtl, runs, singles } = phrase.fitted;
  const { area, position, justify, spacing, mode } = style;
  const positioned = style.positioned || Boolean(runs);
  let rows = phrase.fitted.rows;
  if (runs) {
    rows = separateRows(singles ? [singles.get(count - 1)] : runs, size, width, mode, count);
  } else if (justify || mode === "single") {
    const visible = phrase.fitted.tokens.filter((token) => mode === "single" ? token.index === count - 1
      : mode !== "reveal" || token.index < count);
    rows = wrappedRows(visible, size, width, positioned);
  }
  const pitch = size * spacing;
  const height = runs ? rowAdvance(rows, size) + ascent + descent : blockHeight(rows.length, pitch, ascent, descent);
  let baseline = area.top + ascent;
  if (position === "bottom") baseline = area.bottom - height + ascent;
  else if (position === "middle") baseline += (area.bottom - area.top - height) / 2;
  const glyphs = [];

  for (const row of rows) {
    const tokens = (row.rtl ?? rtl) ? [...row.tokens].reverse() : row.tokens;
    const layout = row.layout ?? style.layout;
    let gap = size * .25;
    let x = area.left;
    if (layout === "justify") {
      const available = width - tokens.reduce((sum, token) => sum + token.width, 0);
      if (tokens.length > 1) gap = Math.max(0, available) / (tokens.length - 1);
      else if (row.first ?? (row === rows[0])) x += available / 2;
    } else if (layout === "right") {
      x += width - row.width;
    } else if (layout === "center") {
      x += (width - row.width) / 2;
    }
    for (const token of tokens) {
      if (mode !== "reveal" || token.index < count) {
        const drawX = positioned ? x + token.left * size * token.look.ratio / measureSize : x;
        const fill = mode === "karaoke" && token.index >= count ? "#fff" : token.look.accent;
        glyphs.push({ token, x: drawX, y: baseline, fill, rtl: row.rtl });
      }
      x += token.width + gap;
    }
    baseline += row.spacing === undefined ? pitch : row.spacing * size;
  }
  return glyphs;
}

function paintGlyphs(context, glyphs, phrase, look, ascent, mode, frame) {
  const size = phrase.fitted.size * look.ratio;
  context.font = look.font(size);
  context.direction = phrase.fitted.rtl ? "rtl" : "ltr";
  context.textBaseline = "alphabetic";
  context.textAlign = "left";
  context.strokeStyle = "#000";
  context.lineWidth = 8;
  context.lineJoin = "round";
  context.letterSpacing = "0px";
  if (look.appearance) {
    drawStyledGlyphs(context, glyphs, size, ascent, look.appearance, mode, frame, phrase);
  } else {
    for (const { token, x, y, fill, rtl } of glyphs) {
      if (rtl !== undefined) context.direction = rtl ? "rtl" : "ltr";
      context.fillStyle = fill;
      context.strokeText(token.text, x, y);
      context.fillText(token.text, x, y);
    }
  }
}

function mixedCaptionStyle(style, phrase, settings, width, height) {
  let spill = 0;
  let spacingScale = 0;
  let blur = 0;
  let grain = 0;
  for (const word of phrase.words) {
    const look = word.look || style.wordLook;
    spill = Math.max(spill, captionSpill(look.appearance, style.nominalSize * look.ratio));
    spacingScale = Math.max(spacingScale, look.ratio * (look.appearance?.stretchY || 1));
    blur = Math.max(blur, look.blur);
    grain = Math.max(grain, look.grain);
  }
  // Reserve the common box for the largest effect. Each layer still uses its own blur amount.
  const area = captionArea({ ...settings, textBlur: blur, textGrain: grain }, width, height, spill);
  return { ...style, positioned: true, area, maxBlur: blur, spacing: style.lineSpacing * spacingScale };
}

export function createLiveLyrics(canvas) {
  const context = canvas.getContext("2d");
  const buffer = document.createElement("canvas");
  const buffered = buffer.getContext("2d");
  let phrases = [];
  let duration = 0;
  let style = null;
  let phase = "";
  let playhead = null;
  let grain = null;
  let grainFrame = -1;
  let grainLayer = null;
  let mixedLayer = null;
  const mixedGrain = new Map();

  function resizeLayer(target, width, height) {
    if (target.canvas.width !== width || target.canvas.height !== height) {
      target.canvas.width = width;
      target.canvas.height = height;
    }
  }

  function drawCaption(target, phrase, count, frame) {
    phrase.fitted ??= fitPhrase(context, phrase, style);
    const glyphs = phraseGlyphs(phrase, count, style);
    target.save();
    clipArea(target, style.area);
    if (style.area.sigma > 0) {
      resizeLayer(buffered, canvas.width, canvas.height);
      buffered.clearRect(0, 0, buffer.width, buffer.height);
      paintGlyphs(buffered, glyphs, phrase, style.wordLook, phrase.fitted.ascent, style.mode, frame);
      target.filter = "blur(" + style.area.sigma + "px)";
      target.drawImage(buffer, 0, 0);
    } else {
      paintGlyphs(target, glyphs, phrase, style.wordLook, phrase.fitted.ascent, style.mode, frame);
    }
    target.restore();
  }

  function texturePhase(pattern, frame) {
    const noisePhase = Math.imul(frame, 0x9e3779b9) >>> 0;
    pattern.setTransform({ e: (noisePhase >>> 12) & 63, f: noisePhase >>> 26 });
  }

  function drawMixedCaption(phrase, count, frame) {
    const layout = phrase.layout;
    phrase.fitted ??= fitPhrase(context, phrase, layout);
    const layers = new Map();
    for (const glyph of phraseGlyphs(phrase, count, layout)) {
      const { blur, grain: strength } = glyph.token.look;
      const key = `${blur}:${strength}`;
      if (!layers.has(key)) layers.set(key, { blur, strength, glyphs: [] });
      layers.get(key).glyphs.push(glyph);
    }

    const [left, top, right, bottom] = layout.area.outer;
    const width = right - left;
    const height = bottom - top;
    function paintLayer(target, glyphs) {
      for (const glyph of glyphs) {
        paintGlyphs(target, [glyph], phrase, glyph.token.look,
          glyph.token.ascent * phrase.fitted.size / measureSize, style.mode, frame);
      }
    }

    context.save();
    clipArea(context, layout.area);
    for (const { blur, strength, glyphs } of layers.values()) {
      if (!blur && !strength) {
        paintLayer(context, glyphs);
        continue;
      }
      resizeLayer(buffered, width, height);
      buffered.clearRect(0, 0, width, height);
      buffered.save();
      buffered.translate(-left, -top);
      paintLayer(buffered, glyphs);
      buffered.restore();

      const filter = blur ? `blur(${layout.area.sigma * (blur / layout.maxBlur)}px)` : "none";
      if (!strength) {
        context.save();
        context.filter = filter;
        context.drawImage(buffer, left, top);
        context.restore();
        continue;
      }
      mixedLayer ??= document.createElement("canvas").getContext("2d");
      resizeLayer(mixedLayer, width, height);
      mixedLayer.clearRect(0, 0, width, height);
      mixedLayer.save();
      mixedLayer.filter = filter;
      mixedLayer.drawImage(buffer, 0, 0);
      mixedLayer.filter = "none";
      if (!mixedGrain.has(strength)) mixedGrain.set(strength, noisePattern(mixedLayer, strength));
      const pattern = mixedGrain.get(strength);
      texturePhase(pattern, frame);
      mixedLayer.globalCompositeOperation = "source-atop";
      mixedLayer.fillStyle = pattern;
      mixedLayer.fillRect(0, 0, width, height);
      mixedLayer.restore();
      context.drawImage(mixedLayer.canvas, left, top);
    }
    context.restore();
  }

  function render(seconds) {
    playhead = Number.isFinite(seconds) ? seconds : null;
    // Visibility follows authored times. Motion and grain follow the export frame rate.
    const frame = playhead === null ? -1 : Math.floor(playhead * framesPerSecond + 1e-8);
    let active = -1;
    let count = 0;
    if (playhead !== null && playhead >= 0 && playhead < duration && style?.mode !== "off") {
      let first = 0;
      let last = phrases.length;
      while (first < last) {
        const index = (first + last) >> 1;
        if (phrases[index].start <= playhead) first = index + 1;
        else last = index;
      }
      if (first && playhead < phrases[first - 1].end) {
        const words = phrases[first - 1].words;
        const activeWord = words.findLastIndex((word) => word.start <= playhead && playhead < word.end);
        if (activeWord !== -1) {
          active = first - 1;
          if (style.mode === "single") count = activeWord + 1;
          else if (style.mode !== "plain") {
            const upcoming = words.findIndex((word) => word.start > playhead);
            count = upcoming === -1 ? words.length : upcoming;
          }
        }
      }
    }
    const phrase = phrases[active];
    let state = active < 0 ? "blank" : active + ":" + count;
    if (phrase?.mixed) {
      const animated = phrase.words.some((word, index) => {
        if ((style.mode === "single" && index !== count - 1) || (style.mode === "reveal" && index >= count)) return false;
        const look = word.look || style.wordLook;
        const onset = style.mode === "single" || style.mode === "reveal" ? word.frame : phrase.startFrame;
        return look.grain || (look.appearance && look.appearance.motion !== "none"
          && frame - onset < Math.ceil(look.appearance.motionDuration * framesPerSecond));
      });
      if (animated) state += ":" + frame;
    } else if (phrase && style.wordLook.appearance && style.wordLook.appearance.motion !== "none") {
      const perWord = style.mode === "single" || style.mode === "reveal";
      const onset = perWord ? phrase.words[count - 1].frame : phrase.startFrame;
      if (frame - onset < Math.ceil(style.wordLook.appearance.motionDuration * framesPerSecond)) state += ":" + frame;
    }
    const captionChanged = phase !== state;
    if (phrase?.mixed) {
      if (captionChanged) {
        phase = state;
        context.clearRect(0, 0, canvas.width, canvas.height);
        canvas.hidden = false;
        drawMixedCaption(phrase, count, frame);
      }
      return captionChanged;
    }
    if (!captionChanged && (!phrase || !grain || frame === grainFrame)) return false;
    phase = state;
    if (captionChanged) {
      context.clearRect(0, 0, canvas.width, canvas.height);
      canvas.hidden = !phrase;
    }
    if (!phrase) return true;
    if (!grain) {
      drawCaption(context, phrase, count, frame);
      return true;
    }

    const [left, top, right, bottom] = style.area.outer;
    const width = right - left;
    const height = bottom - top;
    if (captionChanged) {
      grainLayer ??= document.createElement("canvas").getContext("2d");
      if (grainLayer.canvas.width !== width || grainLayer.canvas.height !== height) {
        grainLayer.canvas.width = width;
        grainLayer.canvas.height = height;
      }
      grainLayer.clearRect(0, 0, width, height);
      grainLayer.save();
      grainLayer.translate(-left, -top);
      drawCaption(grainLayer, phrase, count, frame);
      grainLayer.restore();
    } else {
      context.clearRect(left, top, width, height);
    }
    context.drawImage(grainLayer.canvas, left, top);
    // Animate the texture on the export frame grid while reusing the caption between glyph changes.
    texturePhase(grain, frame);
    grainFrame = frame;
    context.save();
    context.globalCompositeOperation = "source-atop";
    context.fillStyle = grain;
    context.fillRect(left, top, width, height);
    context.restore();
    return true;
  }

  function set({ words, settings, duration: span }) {
    duration = Number.isFinite(span) && span > 0 ? span : 0;
    const [width, height] = frameSizes[settings.aspect] || frameSizes["9:16"];
    const mode = settings.captions || "reveal";
    const layout = settings.layout || "center";
    const spacing = Number(settings.lineSpacing ?? 1.25);
    const lineSpacing = Number.isFinite(spacing) && spacing > 0 ? spacing : 1.25;
    const appearance = captionAppearance(settings);
    const frameFontSize = Math.min(width, height) * (["reveal", "single"].includes(mode) ? .082 : .056);
    const nominalSize = Math.max(.001, Math.min(Number.MAX_SAFE_INTEGER,
      Math.round(frameFontSize * (appearance?.size || 1))));
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    const faces = new Map();
    function makeLook(values, appearance, ratio) {
      const name = values.font || "default";
      if (!faces.has(name)) faces.set(name, captionFont(context, name));
      return {
        appearance, ratio, font: faces.get(name).font,
        accent: values.accent || "#f5f7fa", letterCase: values.letterCase,
        blur: values.textBlur || 0, grain: values.textGrain || 0,
      };
    }
    const wordLook = makeLook(settings, appearance, 1);
    const nextStyle = {
      mode, layout, justify: layout === "justify",
      positioned: Boolean(appearance) || layout === "justify" || settings.lineSpacing != null,
      position: settings.position || "top",
      lineSpacing, spacing: lineSpacing * (appearance?.stretchY || 1),
      area: captionArea(settings, width, height, captionSpill(appearance, nominalSize)),
      nominalSize, wordLook,
    };
    style = nextStyle;
    grain = settings.textGrain ? noisePattern(context, settings.textGrain) : null;
    if (!grain) grainLayer = null;
    mixedGrain.clear();
    const looks = new Map();
    function overrideLook(override) {
      const key = JSON.stringify(override);
      if (!looks.has(key)) {
        const changes = Object.entries(override).filter(([field, value]) => Object.hasOwn(wordDefaults, field)
          && value !== (settings[field] ?? wordDefaults[field]));
        if (!changes.length) {
          looks.set(key, null);
        } else {
          const values = { ...settings, ...override };
          const wordAppearance = appearance || changes.some(([field]) => Object.hasOwn(appearanceDefaults, field))
            ? captionAppearance(values) : null;
          const ratio = Math.min(Number.MAX_SAFE_INTEGER, (wordAppearance?.size || 1) / (appearance?.size || 1));
          looks.set(key, makeLook(values, wordAppearance, ratio));
        }
      }
      return looks.get(key);
    }
    phrases = mode === "off" ? [] : captionPhrases(words || [], duration, settings, overrideLook);
    for (const phrase of phrases) {
      if (phrase.mixed) phrase.layout = mixedCaptionStyle(style, phrase, settings, width, height);
    }
    phase = "";
    render(playhead);
    return Promise.all([...faces.values()].flatMap((face) => face.pending.map((pending) => pending.then((changed) => {
      if (!changed || style !== nextStyle) return;
      face.measureProvisionalScale();
      for (const phrase of phrases) delete phrase.fitted;
      phase = "";
      render(playhead);
    }))));
  }

  function clear() {
    phrases = [];
    duration = 0;
    render(null);
  }

  return { set, render, clear };
}
