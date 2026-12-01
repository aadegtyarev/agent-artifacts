// Read-only history: place saved anchors against the exact file in this page.
// Never fetch live comments, enter placement or submit anything here.
(() => {
  const $ = (id) => document.getElementById(id);
  const panel = $("version-history");
  const stage = panel.closest(".stage");
  const versions = $("history-versions");
  const current = versions.querySelector('[aria-current="page"]');
  const discussion = $("historical-discussion");
  const widthHandle = $("history-panel-divider");
  const listHandle = $("history-list-divider");
  const viewPath = panel.querySelector(".history-latest").pathname;
  const preferred = (axis) => `aa:history:${viewPath}:${axis}`;
  const prefs = document.body.style;
  const listDetails = versions.closest("details");

  function keepSelectedVisible() {
    if (!current || !listDetails.open) return;
    const end = current.offsetTop + current.offsetHeight + 4;
    if (end > versions.clientHeight) versions.scrollTop = end - versions.clientHeight;
  }

  // Both separators work in screen pixels. The list sits in the Text-scaled
  // sheet, so its CSS height has to be converted in either direction.
  function bindResize(handle, property, axis, stops) {
    const stored = preferred(axis);
    try {
      const saved = Number(sessionStorage.getItem(stored));
      if (saved > 0) prefs.setProperty(property, `${saved}px`);
    } catch { /* Width still works for the open page. */ }
    let drag = null;
    const along = e => axis === "width" ? e.clientX : e.clientY;
    const visible = () => handle.getClientRects().length > 0;
    const write = (value) => {
      const { zoom, min, max } = stops();
      prefs.setProperty(property, `${Math.min(max, Math.max(min, value)) / zoom}px`);
      describe();
    };
    function describe() {
      if (!visible()) return;
      const { min, max, size } = stops();
      handle.setAttribute("aria-valuemin", String(Math.round(min)));
      handle.setAttribute("aria-valuemax", String(Math.round(max)));
      handle.setAttribute("aria-valuenow", String(Math.round(size)));
    }
    const save = () => {
      const size = parseFloat(prefs.getPropertyValue(property));
      if (!Number.isFinite(size)) return;
      try { sessionStorage.setItem(stored, String(size)); }
      catch { /* Storage is optional. */ }
    };
    const stop = cancel => {
      if (!drag) return;
      const { id, previous } = drag;
      drag = null;
      stage.classList.remove("panel-resizing");
      if (handle.hasPointerCapture(id)) handle.releasePointerCapture(id);
      if (cancel) {
        if (previous) prefs.setProperty(property, previous);
        else prefs.removeProperty(property);
        describe();
      } else save();
    };
    handle.addEventListener("pointerdown", e => {
      if (!e.isPrimary || e.button !== 0 || !visible()) return;
      drag = { id: e.pointerId, start: along(e), size: stops().size, previous: prefs.getPropertyValue(property) };
      handle.setPointerCapture(e.pointerId);
      stage.classList.add("panel-resizing");
    });
    handle.addEventListener("pointermove", e => {
      if (drag?.id !== e.pointerId) return;
      const delta = along(e) - drag.start;
      write(drag.size + (axis === "width" ? -delta : delta));
    });
    handle.addEventListener("pointerup", e => { if (drag?.id === e.pointerId) stop(false); });
    for (const event of ["pointercancel", "lostpointercapture"]) {
      handle.addEventListener(event, e => { if (drag?.id === e.pointerId) stop(true); });
    }
    handle.addEventListener("keydown", e => {
      if (e.key === "Escape" && drag) { e.preventDefault(); stop(true); return; }
      if (!visible() || drag || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
      const [expand, shrink] = axis === "width" ? ["ArrowLeft", "ArrowRight"] : ["ArrowDown", "ArrowUp"];
      const { min, max, size } = stops();
      const key = e.key;
      if (![expand, shrink, "Home", "End"].includes(key)) return;
      e.preventDefault();
      write(key === "Home" ? min : key === "End" ? max : size + (key === expand ? 24 : -24));
      save();
    });
    return describe;
  }

  const describeWidth = bindResize(widthHandle, "--panel-preferred", "width", () => ({
    zoom: 1, min: 300, max: Math.min(640, stage.clientWidth * .6), size: panel.getBoundingClientRect().width,
  }));
  const describeList = bindResize(listHandle, "--history-list-preferred", "height", () => {
    const box = versions.getBoundingClientRect();
    const zoom = box.height / versions.offsetHeight || 1;
    const min = Math.min(56, versions.scrollHeight) * zoom;
    const max = Math.min(versions.scrollHeight * zoom,
      Math.max(min, listDetails.parentElement.getBoundingClientRect().height - 160 * zoom));
    return { zoom, min, max, size: box.height };
  });
  const desktop = matchMedia("(min-width: 900px)");
  const geometry = new ResizeObserver(() => { describeWidth(); describeList(); });
  geometry.observe(panel);
  geometry.observe(listDetails.parentElement);
  for (const group of [listDetails, discussion]) group.addEventListener("toggle", describeList);
  desktop.addEventListener("change", keepSelectedVisible);
  keepSelectedVisible();

  const pinType = panel.dataset.pin;
  if (!pinType) return;
  const saved = JSON.parse($("historical-pins").textContent);
  if (!saved.length) return;
  const model = commentsModel({ comments: [], drafts: [] });
  const pins = saved.map(({ n, author, anchor, by_agent, decision, history }) => {
    const look = model.stateOf({ n, author, by_agent, replies: [],
      approved_by: decision === "approved", rejected_by: decision === "rejected" });
    return { key: `c${n}`, anchor, history, ...look };
  });
  const rows = new Map(pins.map(pin => [pin.key, $("history-comment-" + pin.key.slice(1))]));
  let selected = null;
  const noop = () => {};
  const place = commentsPins({
    pinType, image: $("image"), imageBox: $("image-box"), imageLink: $("image-link"),
    pinLayer: $("pins"), frame: $("frame"),
    pins: () => pins.map(pin => ({ ...pin, lit: selected === pin.key })),
    picking: () => false, hold: () => false, desktop: matchMedia("not all"),
    onSpot: noop, onEscape: noop, onStartComment: noop, onBlank: noop,
    onPin(key) {
      if (!rows.has(key)) return;
      selected = key;
      discussion.open = true;
      const row = rows.get(key);
      row.focus({ preventScroll: true });
      row.scrollIntoView({ block: "nearest" });
      place.drawPins();
    },
    onChange(spotsOnly) {
      for (const pin of pins) {
        const missing = $("place-" + pin.key);
        const lost = place.page.off || place.page.missing.has(pin.key);
        missing.hidden = !lost;
        rows.get(pin.key).querySelector(".historical-spot").disabled = lost;
      }
      if (!spotsOnly) place.drawPins();
    },
  });
  panel.addEventListener("click", event => {
    const button = event.target.closest(".historical-spot");
    if (!button || button.disabled) return;
    selected = button.dataset.comment;
    place.drawPins();
    place.revealSoon(selected);
  });
  place.drawPins();
})();
