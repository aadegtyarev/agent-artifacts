// Read-only history: place saved anchors against the exact file in this page.
// Never fetch live comments, enter placement or submit anything here.
const historyPins = ({ panel, discussion, content, pinType, saved, signal, focusDiscussion }) => {
  if (!saved.length) return;
  const model = commentsModel({ comments: [], drafts: [] });
  const pins = saved.map(({ n, author, anchor, by_agent, decision, history }) => {
    const look = model.stateOf({ n, author, by_agent, replies: [],
      approved_by: decision === "approved", rejected_by: decision === "rejected" });
    return { key: `c${n}`, anchor, history, ...look };
  });
  const rows = new Map(pins.map(pin => [pin.key, discussion.querySelector("#history-comment-" + pin.key.slice(1))]));
  let selected = null;
  const noop = () => {};
  const place = commentsPins({
    pinType, image: content.querySelector("img"), imageBox: content.querySelector(".center"),
    imageLink: content.querySelector(".center a"), pinLayer: content.querySelector(".pins"),
    frame: content.querySelector("iframe"), signal, followFragment: !signal,
    pins: () => pins.map(pin => ({ ...pin, lit: selected === pin.key })),
    picking: () => false, hold: () => false, desktop: matchMedia("not all"),
    onSpot: noop, onEscape: noop, onStartComment: noop, onBlank: noop,
    onPin(key) {
      if (!rows.has(key)) return;
      selected = key;
      focusDiscussion();
      const row = rows.get(key);
      row.focus({ preventScroll: true });
      row.scrollIntoView({ block: "nearest" });
      place.drawPins();
    },
    onChange(spotsOnly) {
      for (const pin of pins) {
        const missing = rows.get(pin.key).querySelector("#place-" + pin.key);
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
  }, { signal });
  place.drawPins();
};

const historyDates = (list, artifact, marker) => {
  let loading = false;
  let retryScheduled = false;
  let retried = false;
  const remembered = new Map();

  function applyDates() {
    for (const time of list.querySelectorAll("time[data-version-time]:not([datetime])")) {
      const value = remembered.get(time.dataset.versionTime);
      if (value) {
        time.dateTime = value;
        time.textContent = value.slice(0, 16).replace("T", " ") + " UTC";
        time.hidden = false;
      }
    }
    localDates.apply(list);
  }

  function retry() {
    if (retried) return;
    retried = retryScheduled = true;
    setTimeout(() => {
      retryScheduled = false;
      refresh();
    }, 1000);
  }

  async function refresh() {
    applyDates();
    const missing = [...list.querySelectorAll("time[data-version-time]:not([datetime])")]
      .map(time => time.dataset.versionTime).filter(id => !remembered.has(id));
    if (loading || retryScheduled || !marker || !missing.length) return;
    loading = true;
    try {
      const response = await fetch(`/a/${artifact}/version-dates`, {
        headers: {"X-Workspace-Session": marker}, cache: "no-store", redirect: "manual",
      });
      if (!response.ok) {
        if (response.status === 408 || response.status >= 500) retry();
        return;
      }
      const dates = await response.json();
      retried = false;
      for (const id of missing) remembered.set(id, null);
      for (const [id, value] of Object.entries(dates)) remembered.set(id, value);
      applyDates();
    } catch {
      retry();
    } finally { loading = false; }
  }
  return refresh;
};

(() => {
  const $ = (id) => document.getElementById(id);
  const panel = $("version-history");
  if (!panel) return;
  const versions = $("history-versions");
  const discussion = $("historical-discussion");
  historyDates(versions, panel.dataset.artifact, panel.dataset.workspaceMarker)();
  const stage = panel.closest(".stage");
  const current = versions.querySelector('[aria-current="page"]');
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

  historyPins({
    panel, discussion, content: document.querySelector(".stage > main"), pinType: panel.dataset.pin,
    saved: JSON.parse($("historical-pins").textContent),
    focusDiscussion() { discussion.open = true; },
  });
})();
