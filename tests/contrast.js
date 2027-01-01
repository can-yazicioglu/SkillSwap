// Finds what is too faint on a page: texts, and fields that do not stand out from
// what is around them. axe-core cannot judge a text on a gradient, which is what
// most pages here have as their background, and does not look at fields. So this
// compares the colours with the pixels behind a text or next to a field, on a
// screenshot that leaves the texts out. test_accessibility.py runs it.

// What to measure: every line of text in view, the value or else the placeholder of
// every field, and the field itself
window.findParts = () => {
  const parts = [];
  // elementFromPoint looks through what lets clicks through, such as a toast
  const clickable = document.createElement("style");
  clickable.textContent = "* { pointer-events: auto !important; }";
  document.head.append(clickable);

  // colors are the ones that can make the part stand out, one of which has to
  function add(element, { left, top, right, bottom }, name, colors, needed) {
    // A control that is turned off may be faint
    if (element.closest(":disabled")) return;
    let opacity = 1;
    for (let parent = element; parent; parent = parent.parentElement) {
      const style = getComputedStyle(parent);
      opacity *= Number(style.opacity);
      // Nobody sees what a parent cuts off, such as the end of a long message
      if (style.overflow !== "visible") {
        const edge = parent.getBoundingClientRect();
        left = Math.max(left, edge.left);
        top = Math.max(top, edge.top);
        right = Math.min(right, edge.right);
        bottom = Math.min(bottom, edge.bottom);
      }
    }
    // A text that is for screen readers only has a single pixel
    if (right - left < 4 || bottom - top < 4) return;
    const covered = [left + 1, right - 1].some((x) => [top + 1, bottom - 1].some((y) => {
      const front = document.elementFromPoint(x, y);
      return !front || !(front.contains(element) || element.contains(front));
    }));
    if (!covered) parts.push({ name, box: [left, top, right - left, bottom - top], colors, opacity, needed });
  }

  function addText(element, box, text, { color }) {
    // Emoji bring their own colours
    if (!/[^\s\p{Emoji_Presentation}]/u.test(text)) return;
    const { fontSize, fontWeight } = getComputedStyle(element);
    const size = parseFloat(fontSize);
    const isLarge = size >= 24 || (size >= 18.66 && Number(fontWeight) >= 700);
    add(element, box, text.trim(), [color], isLarge ? 3 : 4.5);
  }

  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const element = walker.currentNode.parentElement;
    const range = document.createRange();
    range.selectNodeContents(walker.currentNode);
    for (const line of range.getClientRects()) {
      addText(element, line, walker.currentNode.data, getComputedStyle(element));
    }
  }
  for (const field of document.querySelectorAll("input:not([type=radio]):enabled, textarea:enabled")) {
    const { left, top, right, bottom } = field.getBoundingClientRect();
    // The text stands clear of the border, which has a colour of its own
    addText(field, { left: left + 8, top: top + 8, right: right - 8, bottom: bottom - 8 },
            field.value || field.placeholder, getComputedStyle(field, field.value ? null : "::placeholder"));
    // The focus puts a ring around the field. Otherwise its border or its fill has
    // to differ from what is to its left.
    if (field === document.activeElement) continue;
    const { backgroundColor, borderLeftColor, borderLeftWidth } = getComputedStyle(field);
    const colors = parseFloat(borderLeftWidth) > 0 ? [backgroundColor, borderLeftColor] : [backgroundColor];
    add(field.parentElement, { left: left - 6, top: top + 8, right: left - 2, bottom: bottom - 8 },
        `the field ${field.id}`, colors, 3);
  }
  clickable.remove();
  return parts;
};

// The parts whose contrast, as WCAG defines it, is too low with one of the pixels
// in their box. picture is the address of the screenshot.
window.findFaint = async (picture, parts) => {
  const image = await createImageBitmap(await (await fetch(picture)).blob());
  const canvas = new OffscreenCanvas(image.width, image.height).getContext("2d", { willReadFrequently: true });
  canvas.drawImage(image, 0, 0);

  function luminance(rgb) {
    const [red, green, blue] = rgb.map((value) => value / 255)
      .map((value) => (value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4));
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
  }

  function lowestContrast(color, opacity, pixels) {
    const [red, green, blue, alpha = 1] = color.match(/[\d.]+/g).map(Number);
    let lowest = Infinity;
    for (let i = 0; i < pixels.length; i += 4) {
      const back = [pixels[i], pixels[i + 1], pixels[i + 2]];
      const front = [red, green, blue].map((value, part) => back[part] + (value - back[part]) * alpha * opacity);
      const [dark, light] = [luminance(back), luminance(front)].sort((a, b) => a - b);
      lowest = Math.min(lowest, (light + 0.05) / (dark + 0.05));
    }
    return lowest;
  }

  const faint = [];
  for (const { name, box, colors, opacity, needed } of parts) {
    const pixels = canvas.getImageData(...box.map(Math.round)).data;
    const contrast = Math.max(...colors.map((color) => lowestContrast(color, opacity, pixels)));
    if (contrast < needed) faint.push(`${name} (${contrast.toFixed(1)} instead of ${needed})`);
  }
  return faint;
};
