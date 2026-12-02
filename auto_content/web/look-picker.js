import { createLiveLyrics } from "./live-lyrics.js";

const specimenWords = ["after", "the", "rain"].map((text, index) => ({
  text, start: index * .15, end: (index + 1) * .15 + (index === 2 ? 1.35 : 0), line: 0,
}));
const specimenBox = { x: .19, y: .34, width: .62, height: .32 };
const specimenView = { x: .13, y: .297, width: .74, height: .406 };

export function createLookPicker({ trigger, dialog, groups, apply, cancel, onApply }) {
  const currentName = trigger.querySelector("span");
  let looks = [];
  let current = null;
  let generation = 0;

  function select(look) {
    current = look;
    currentName.textContent = look.name;
  }

  async function paintThumbnails(cards, version) {
    // One full-size caption surface is reused. Cards keep only their small copy.
    const staging = document.createElement("canvas");
    const captions = createLiveLyrics(staging);
    for (const { thumbnail, look } of cards) {
      await new Promise(requestAnimationFrame);
      if (version !== generation || !dialog.open) return;
      const fontReady = captions.set({
        words: specimenWords,
        settings: { ...look.settings, aspect: "1:1", lyricBox: specimenBox },
        duration: 2,
      });
      captions.render(1);
      await fontReady;
      if (version !== generation || !dialog.open) return;
      thumbnail.getContext("2d").drawImage(staging,
        staging.width * specimenView.x, staging.height * specimenView.y,
        staging.width * specimenView.width, staging.height * specimenView.height,
        0, 0, thumbnail.width, thumbnail.height);
    }
  }

  function showChoices(selectedId = current?.id) {
    const cards = [];
    let selected = null;
    groups.replaceChildren(...looks.map(({ name, presets }) => {
      const fieldset = document.createElement("fieldset");
      fieldset.className = "look-picker-group";
      const heading = document.createElement("legend");
      heading.textContent = name;
      const grid = document.createElement("div");
      grid.className = "look-picker-grid";
      for (const look of presets) {
        const label = document.createElement("label");
        label.className = "look-picker-card";
        const input = document.createElement("input");
        input.type = "radio";
        input.name = "look-picker-choice";
        input.value = look.id;
        input.checked = look.id === selectedId;
        if (input.checked) selected = input;
        const title = document.createElement("span");
        title.className = "look-picker-name";
        title.textContent = look.name;
        if (look.settings.captions === "off") {
          const noLyrics = document.createElement("span");
          noLyrics.className = "look-picker-empty";
          noLyrics.textContent = "Lyrics off";
          label.append(input, noLyrics, title);
        } else {
          const thumbnail = document.createElement("canvas");
          thumbnail.className = "look-picker-thumbnail";
          thumbnail.width = 288;
          thumbnail.height = 158;
          thumbnail.setAttribute("aria-hidden", "true");
          label.append(input, thumbnail, title);
          cards.push({ thumbnail, look });
        }
        grid.append(label);
      }
      fieldset.append(heading, grid);
      return fieldset;
    }));
    selected ??= groups.querySelector("input");
    if (selected) {
      selected.checked = true;
      selected.focus();
    }
    apply.disabled = !selected;
    void paintThumbnails(cards, ++generation);
  }

  trigger.addEventListener("click", () => {
    dialog.showModal();
    showChoices();
  });
  apply.addEventListener("click", () => {
    const chosen = groups.querySelector("input:checked")?.value;
    const look = looks.flatMap(({ presets }) => presets).find(({ id }) => id === chosen);
    if (!look || onApply(look) === false) return;
    select(look);
    dialog.close();
  });
  cancel.addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    generation += 1;
    groups.replaceChildren();
  });

  return {
    setLooks(builtIns, saved, selectedId = current?.id) {
      looks = [{ name: "Built-in looks", presets: builtIns }];
      if (saved.length) looks.push({ name: "Saved looks", presets: saved });
      select([...builtIns, ...saved].find(({ id }) => id === selectedId) ?? builtIns[0]);
      if (dialog.open) showChoices(groups.querySelector("input:checked")?.value ?? current.id);
    },
    current: () => current,
  };
}
