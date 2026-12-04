import { clipFPS } from "./clip-edits.js";

const svgNamespace = "http://www.w3.org/2000/svg";
let nextFilter = 0;
let grainTile;

function svgElement(tag, attributes = {}) {
  const element = document.createElementNS(svgNamespace, tag);
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
  return element;
}

function texture() {
  if (grainTile) return grainTile;
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 96;
  const context = canvas.getContext("2d");
  const tile = context.createImageData(96, 96);
  let seed = 420;
  for (let index = 0; index < tile.data.length; index += 4) {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    const tone = seed >>> 24;
    tile.data[index] = tile.data[index + 1] = tile.data[index + 2] = tone;
    tile.data[index + 3] = 255;
  }
  context.putImageData(tile, 0, 0);
  grainTile = `url("${canvas.toDataURL()}")`;
  return grainTile;
}

function layer(className) {
  const element = document.createElement("div");
  element.className = className;
  element.hidden = true;
  element.setAttribute("aria-hidden", "true");
  return element;
}

function tonalTable(highlights, shadows) {
  return Array.from({ length: 256 }, (_, index) => {
    const input = index / 255;
    const inverse = 1 - input;
    const result = input + .85 * (highlights * input * input * inverse + shadows * input * inverse * inverse);
    return Math.max(0, Math.min(1, result)).toFixed(6);
  }).join(" ");
}

export function createFootagePreview(mount) {
  const picture = layer("clip-footage-picture");
  picture.hidden = false;
  const vignette = layer("clip-footage-vignette");
  const grain = layer("clip-footage-grain");
  const definitions = svgElement("svg", { class: "clip-footage-definitions", width: 0, height: 0, "aria-hidden": "true" });
  const id = `clip-footage-look-${++nextFilter}`;
  const filter = svgElement("filter", { id, x: 0, y: 0, width: "100%", height: "100%", "color-interpolation-filters": "sRGB" });
  const saturate = svgElement("feColorMatrix", { type: "saturate" });
  const tone = svgElement("feComponentTransfer");
  const channels = ["R", "G", "B"].map((channel) => svgElement(`feFunc${channel}`, { type: "linear" }));
  tone.append(...channels);
  const curve = svgElement("feComponentTransfer");
  const curveChannels = ["R", "G", "B"].map((channel) => svgElement("feFunc" + channel, { type: "table" }));
  curve.append(...curveChannels);
  const sharpen = svgElement("feConvolveMatrix", { order: 3, divisor: 1, edgeMode: "duplicate", preserveAlpha: "true" });
  const softening = svgElement("feGaussianBlur", { edgeMode: "duplicate" });
  definitions.append(filter);
  mount.append(definitions, picture, vignette, grain);

  let blurAmount = 0;
  let grainAmount = 0;
  let grainFrame = 0;
  function adjustSize() {
    const shortEdge = Math.min(mount.clientWidth, mount.clientHeight);
    if (blurAmount) {
      const radius = .012 * shortEdge * blurAmount / 100;
      softening.setAttribute("stdDeviation", radius.toFixed(3));
    }
    if (grainAmount) {
      // A smaller preview needs less contrast to resemble grain downsampled from the export.
      grain.style.opacity = grainAmount / 100 * Math.min(.5, shortEdge / 1680);
    }
  }
  const observer = new ResizeObserver(adjustSize);

  function placeGrain() {
    // Scrambling the frame yields a new tile phase without a visible scrolling direction.
    const phase = Math.imul(grainFrame, 0x9e3779b9) >>> 0;
    const x = ((phase >>> 10) & 126) + (grainFrame & 1);
    grain.style.backgroundPosition = `${x}px ${phase >>> 25}px`;
  }

  function render(seconds) {
    if (!Number.isFinite(seconds)) return;
    const frame = Math.max(0, Math.floor(seconds * clipFPS + 1e-7));
    if (frame === grainFrame) return;
    grainFrame = frame;
    if (!grain.hidden) placeGrain();
  }

  function set({
    exposure = 0, contrast = 0, saturation = 0, warmth = 0, tint = 0,
    highlights = 0, shadows = 0, sharpness = 0, blur = 0, grain: grainStrength = 0, vignette: vignetteAmount = 0,
  } = {}) {
    const primitives = [];
    if (exposure || contrast || saturation || warmth || tint) {
      const exposureGain = 2 ** exposure;
      const contrastGain = 2 ** contrast;
      saturate.setAttribute("values", 1 + saturation);
      for (const [index, channel] of channels.entries()) {
        // Match the FFmpeg exposure and contrast transform after saturation.
        const warmthGain = 2 ** (.3 * warmth * (1 - index));
        const tintGain = 2 ** (.2 * tint * (index === 1 ? -1 : 1));
        const colorGain = warmthGain * tintGain;
        channel.setAttribute("slope", exposureGain * contrastGain * colorGain);
        channel.setAttribute("intercept", .5 * (1 - contrastGain) * colorGain);
      }
      primitives.push(saturate, tone);
    }
    if (highlights || shadows) {
      const table = tonalTable(highlights, shadows);
      for (const channel of curveChannels) channel.setAttribute("tableValues", table);
      primitives.push(curve);
    }
    if (sharpness) {
      const amount = sharpness / 400;
      sharpen.setAttribute("kernelMatrix", [0, -amount, 0, -amount, 1 + 4 * amount, -amount, 0, -amount, 0].join(" "));
      primitives.push(sharpen);
    }
    if (!(blurAmount || grainAmount) && (blur || grainStrength)) observer.observe(mount);
    if ((blurAmount || grainAmount) && !(blur || grainStrength)) observer.disconnect();
    blurAmount = blur;
    grainAmount = grainStrength;
    adjustSize();
    if (blur) primitives.push(softening);
    filter.replaceChildren(...primitives);
    picture.style.filter = primitives.length ? `url(#${id})` : "";

    vignette.hidden = !vignetteAmount;
    if (vignetteAmount) {
      const angle = Math.PI / 3 * vignetteAmount / 100;
      const stops = Array.from({ length: 9 }, (_value, index) => {
        const opacity = 1 - Math.cos(angle * index / 8) ** 4;
        return `rgba(0, 0, 0, ${opacity.toFixed(4)}) ${index * 12.5}%`;
      });
      vignette.style.backgroundImage = `radial-gradient(circle farthest-corner, ${stops.join(", ")})`;
    }

    grain.hidden = !grainAmount;
    if (grainAmount) {
      grain.style.backgroundImage ||= texture();
      placeGrain();
    }
  }

  return { picture, set, render, dispose: () => observer.disconnect() };
}
