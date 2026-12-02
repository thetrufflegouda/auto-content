const keys = ["exposure", "contrast", "saturation", "warmth", "blur", "grain", "vignette"];
const presets = {
  natural: {},
  cinema: { exposure: -.1, contrast: .32, saturation: -.23, vignette: 25 },
  golden: { exposure: .1, saturation: .05, warmth: .65, grain: 12 },
  blue: { contrast: .18, saturation: -.18, warmth: -.65, vignette: 15 },
  silver: { contrast: .42, saturation: -1, grain: 23, vignette: 22 },
  haze: { exposure: .1, contrast: -.24, saturation: -.1, warmth: .14, blur: 12, grain: 20 },
};

function displayValue(key, value) {
  const sign = value > 0 && !["blur", "grain", "vignette"].includes(key) ? "+" : "";
  const amount = key === "exposure" ? value.toFixed(2) + " EV" : value + "%";
  return sign + amount;
}

export function createFootageLookControls(panel, changed) {
  const inputs = keys.map((key) => ({
    key,
    control: panel.querySelector(`[data-footage-value="${key}"]`),
    display: panel.querySelector(`output[for="footage-${key}"]`),
    unit: ["contrast", "saturation", "warmth"].includes(key) ? 100 : 1,
  }));
  const buttons = Array.from(panel.querySelectorAll("[data-footage-preset]"));

  function get() {
    const values = inputs.filter(({ control }) => control.valueAsNumber !== 0)
      .map(({ key, control, unit }) => [key, control.valueAsNumber / unit]);
    return values.length ? Object.fromEntries(values) : undefined;
  }

  function showValues() {
    const values = get() || {};
    for (const { key, control, display } of inputs) {
      const formatted = displayValue(key, control.valueAsNumber);
      display.value = formatted;
      control.setAttribute("aria-valuetext", formatted);
    }
    for (const button of buttons) {
      const preset = presets[button.dataset.footagePreset];
      button.setAttribute("aria-pressed", String(keys.every((key) => (preset[key] ?? 0) === (values[key] ?? 0))));
    }
  }

  function load(look) {
    for (const { key, control, unit } of inputs) control.valueAsNumber = (look?.[key] ?? 0) * unit;
    showValues();
  }

  for (const button of buttons) button.addEventListener("click", () => {
    load(presets[button.dataset.footagePreset]);
    changed();
  });
  for (const { control } of inputs) control.addEventListener("input", () => {
    showValues();
    changed();
  });
  load();
  return { get, load };
}
