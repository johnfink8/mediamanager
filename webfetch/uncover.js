// Readies the page for full-length screenshots: takes out overlays (consent
// dialogs, sticky bars), which would cover the content, and the scroll lock that
// comes with them. Returns what the screenshots will lack, so the caller can be
// told: the overlays, sizeable frames, images and players that were not loaded, the
// width the page needs, and how many scrolling panels show only part of what they
// hold. ``site`` is the page's registrable domain.
(site) => {
  const body = document.body;
  const root = document.documentElement;
  const page = document.scrollingElement || root;
  const overlays = [];
  const frames = new Set();
  let images = 0;
  let players = 0;
  let panels = 0;
  const report = () =>
    ({ overlays, frames: [...frames], images, players, panels, width: page.scrollWidth });
  if (!body) return report();

  const children = (el) => {
    if (el.shadowRoot) return [...el.shadowRoot.childNodes];
    if (el.localName === "slot") {
      const assigned = el.assignedNodes();
      if (assigned.length) return assigned;
    }
    return [...el.childNodes];
  };
  const text = (node) => {
    if (node.nodeType === Node.TEXT_NODE) return node.data.trim() + " ";
    if (node.nodeType !== Node.ELEMENT_NODE) return "";
    if (["script", "style", "noscript", "template"].includes(node.localName)) return "";
    const style = getComputedStyle(node);
    if (style.display === "none") return "";
    return children(node).map(text).join("");
  };
  const squeeze = (s) => s.replace(/\s+/g, " ").trim();
  const MEDIA = "canvas, img, video, svg, iframe";
  const holdsMedia = (node) =>
    node.nodeType === Node.ELEMENT_NODE &&
    (node.matches(MEDIA) || children(node).some(holdsMedia));

  const pageText = squeeze(text(body)).length;

  const isOverlay = (el, style) =>
    style.position === "fixed" || el.getAttribute("aria-modal") === "true";

  // An app can keep its whole page, or a map or chart, in a fixed container.
  const isThePage = (el, said, box) =>
    said.length > pageText / 2 ||
    (!said && box.width * box.height > (innerWidth * innerHeight) / 2 && holdsMedia(el));

  const unloadedFrame = (el) => {
    const src = { iframe: el.src, frame: el.src, embed: el.src, object: el.data }[el.localName];
    if (!/^https?:/.test(src || "")) return;
    // Until it gets an answer, a frame holds a blank document of its own.
    const inner = el.contentDocument;
    if (inner && inner.URL !== "about:blank") return;
    const box = el.getBoundingClientRect();
    if (box.width >= 200 && box.height >= 100) frames.add(new URL(src).hostname);
  };

  // Without a reserved size a missing image takes up no room, and then only these
  // tell it from a tracking pixel.
  const isPicture = (img, box, sizeable) => {
    const declared = ["width", "height"].map((name) => parseInt(img.getAttribute(name)));
    if (declared.some((length) => length < 50)) return false;
    // Chromium draws a failed image of no stated size as a 16px symbol.
    const symbol = img.complete && box.width === 16 && box.height === 16;
    if (box.width > 0 && box.width < 50 && !symbol) return false;
    const src = img.currentSrc || img.src;
    const host = URL.canParse(src) ? new URL(src).hostname : "";
    return sizeable || img.alt.trim() !== "" || host === site || host.endsWith("." + site);
  };

  const unloadedMedia = (el, style) => {
    if (!["img", "video"].includes(el.localName) || style.visibility !== "visible") return;
    const box = el.getBoundingClientRect();
    const sizeable = box.width >= 100 && box.height >= 50;
    // Carousels keep lazy images off to the side, where no screenshot reaches.
    if (box.right < 0 || box.left >= innerWidth) return;
    if (el.localName === "video") players += sizeable ? 1 : 0;
    else if ((el.currentSrc || el.src) && !el.naturalWidth && isPicture(el, box, sizeable)) {
      images += 1;
    }
  };

  const cutsOff = (el, style) => {
    const scrolls = (overflow) => overflow === "auto" || overflow === "scroll";
    if (el.clientWidth < 200 || el.clientHeight < 100) return false;
    if (scrolls(style.overflowY) && el.scrollHeight - el.clientHeight > 200) return true;
    return (
      scrolls(style.overflowX) &&
      el.scrollWidth - el.clientWidth > 200 &&
      (el.matches("pre") || el.querySelector("table, pre") !== null)
    );
  };

  const visit = (el) => {
    if (el.nodeType !== Node.ELEMENT_NODE) return;
    const style = getComputedStyle(el);
    if (style.display === "none") return;
    if (el !== body && isOverlay(el, style)) {
      const said = squeeze(text(el));
      const box = el.getBoundingClientRect();
      if (!isThePage(el, said, box)) {
        const shown = style.visibility === "visible";
        if (shown && said) overlays.push(said.slice(0, 80));
        else if (shown && box.width >= 200 && box.height >= 100 && holdsMedia(el)) {
          const size = `${Math.round(box.width)}x${Math.round(box.height)}`;
          overlays.push(`a ${size} <${el.localName}> without text`);
        }
        el.style.setProperty("display", "none", "important");
        return;
      }
    }
    unloadedFrame(el);
    unloadedMedia(el, style);
    if (el !== body && cutsOff(el, style)) panels += 1;
    for (const child of children(el)) visit(child);
  };
  visit(body);

  for (const el of [root, body]) {
    el.style.setProperty("overflow", "visible", "important");
    if (getComputedStyle(el).position === "fixed") {
      el.style.setProperty("position", "static", "important");
    }
  }
  return report();
};
