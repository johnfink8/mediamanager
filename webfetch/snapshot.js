// Serializes what the page shows a reader: the flat tree (shadow roots and slots
// resolved, which page.content() leaves out) minus anything not displayed, with
// absolute links. Elements are marked data-part="main" for the page's declared
// main content and data-part="chrome" for what surrounds content (navigation,
// banners, dialogs, overlays); extract.py picks between them.
(limit) => {
  const DROP = new Set([
    "script", "style", "noscript", "template", "link", "meta", "head", "svg",
    "canvas", "object", "embed", "audio", "video", "input", "select",
  ]);
  const VOID = new Set(["br", "hr", "wbr"]);
  const METADATA = [
    "description", "author", "og:site_name", "article:author",
    "article:published_time", "article:modified_time",
  ];
  const CHROME_ROLES = new Set([
    "navigation", "banner", "contentinfo", "search", "dialog", "alertdialog",
  ]);
  const PAGE_LEVEL_CHROME = new Set(["header", "footer", "aside"]);
  const LAYOUT_TAGS = { table: "div", tbody: "div", thead: "div", tfoot: "div", tr: "div" };

  const escape = (s) =>
    s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  const withoutHash = (url) => url.split("#")[0];
  const here = withoutHash(location.href);

  const out = [];
  let size = 0;
  let truncated = false;
  const open = (s) => {
    if (size + s.length > limit) truncated = true;
    if (truncated) return false;
    size += s.length;
    out.push(s);
    return true;
  };

  const children = (el) => {
    if (el.shadowRoot) return el.shadowRoot.childNodes;
    if (el.localName === "slot") {
      const assigned = el.assignedNodes();
      if (assigned.length) return assigned;
    }
    return el.childNodes;
  };

  const part = (el, tag, style, inContent) => {
    const role = el.getAttribute("role");
    if (tag === "main" || role === "main") return "main";
    if (
      tag === "nav" || tag === "dialog" || CHROME_ROLES.has(role) ||
      el.getAttribute("aria-modal") === "true" || style.position === "fixed" ||
      (PAGE_LEVEL_CHROME.has(tag) && !inContent)
    ) {
      return "chrome";
    }
    return null;
  };

  // A table that arranges the page rather than holding data. Markdown tables
  // can't carry nested tables or blocks.
  const isLayout = (table) =>
    ["presentation", "none"].includes(table.getAttribute("role")) ||
    (!table.querySelector("th, caption") &&
      (table.querySelector("table, p, div, ul, ol, h1, h2, h3") !== null ||
        (table.parentElement && table.parentElement.closest("table") !== null)));

  const frame = (el, state) => {
    const box = el.getBoundingClientRect();
    if (box.width < 2 || box.height < 2) return;
    let inner = null;
    try {
      inner = el.contentDocument;
    } catch (e) {
      inner = null;
    }
    if (inner && inner.body && inner.body.childNodes.length) {
      if (!open("<div>")) return;
      for (const child of inner.body.childNodes) walk(child, state);
      out.push("</div>");
    } else if (/^https?:/.test(el.src)) {
      const label = el.title || el.name || el.src;
      open(`<p><a href="${escape(el.src)}">[embedded frame: ${escape(label)}]</a></p>`);
    }
  };

  const walk = (node, state) => {
    if (truncated) return;
    if (node.nodeType === Node.TEXT_NODE) {
      if (state.visible) open(escape(node.data));
      return;
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return;
    const tag = node.localName;
    if (DROP.has(tag)) return;
    const style = node.ownerDocument.defaultView.getComputedStyle(node);
    if (style.display === "none") return;
    const visible = style.visibility === "visible";
    if (tag === "iframe" || tag === "frame") {
      if (visible) frame(node, state);
      return;
    }
    if (tag === "img") {
      const alt = node.alt.trim();
      if (visible && alt) open(`<span>[image: ${escape(alt)}]</span>`);
      return;
    }
    if (VOID.has(tag)) {
      open(state.inPre ? "\n" : `<${tag}>`);
      return;
    }

    const inline = style.display.startsWith("inline") || style.display === "contents";
    if (state.inPre) {
      // Plain text only: highlighters wrap every token, and lay out lines as
      // blocks, whose indentation the markdown converter would strip.
      for (const child of children(node)) walk(child, { ...state, visible });
      if (!inline && !/\n$/.test(out[out.length - 1])) open("\n");
      return;
    }
    const layout = tag === "table" ? isLayout(node) : state.layout;
    let name = tag;
    if (tag.includes("-") || tag === "slot") name = inline ? "span" : "div";
    else if (layout && LAYOUT_TAGS[tag]) name = LAYOUT_TAGS[tag];
    else if (layout && tag === "td") name = "span";

    const marked = part(node, tag, style, state.inContent);
    let attrs = marked ? ` data-part="${marked}"` : "";
    for (const key of ["colspan", "rowspan", "start"]) {
      const value = node.getAttribute(key);
      if (value) attrs += ` ${key}="${escape(value)}"`;
    }
    if (tag === "a" && /^https?:/.test(node.href) && !(node.hash && withoutHash(node.href) === here)) {
      attrs += ` href="${escape(node.href)}"`;
    }
    if (!open(`<${name}${attrs}>`)) return;
    const label = node.getAttribute("aria-label");
    if (visible && label && ["img", "meter"].includes(node.getAttribute("role"))) {
      open(`[${escape(label)}]`);
    } else {
      const inner = {
        visible,
        layout,
        inPre: tag === "pre",
        inContent: state.inContent || tag === "article" || marked === "main",
      };
      for (const child of children(node)) walk(child, inner);
    }
    out.push(layout && tag === "td" ? " </span>" : `</${name}>`);
  };

  const metadata = {};
  for (const key of METADATA) {
    const tag = document.querySelector(`meta[property="${key}"], meta[name="${key}"]`);
    if (tag && tag.content.trim()) metadata[key] = tag.content.trim().slice(0, 1000);
  }
  if (document.body) {
    walk(document.body, { visible: true, layout: false, inPre: false, inContent: false });
  }
  return { html: out.join(""), title: document.title, metadata, truncated };
};
