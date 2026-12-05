// Shared by the owner app and the Cafe screen: DOM building (textContent only), icons and the API client.
(function (root) {
  "use strict";
  const SVG = "http://www.w3.org/2000/svg";

  // el("button", {class: "x", onclick: f, disabled: true}, "text", child, ...)
  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    for (const [name, value] of Object.entries(attrs || {})) {
      if (value === false || value === null || value === undefined) continue;
      if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
      else node.setAttribute(name, value === true ? "" : value);
    }
    node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false && c !== ""));
    return node;
  }

  function svg(tag, attrs, ...children) {
    const node = document.createElementNS(SVG, tag);
    for (const [name, value] of Object.entries(attrs || {})) node.setAttribute(name, value);
    node.append(...children);
    return node;
  }

  // 24x24 stroke icons
  const ICONS = {
    mic: "M12 15a3 3 0 0 0 3-3V6a3 3 0 0 0-6 0v6a3 3 0 0 0 3 3zM5 11a7 7 0 0 0 14 0M12 18v3M8 21h8",
    speaker: "M4 9v6h4l5 4V5L8 9zM16 8.5a5 5 0 0 1 0 7M18.5 6a8.5 8.5 0 0 1 0 12",
    check: "M4 12.5l5 5L20 6.5",
    cross: "M6 6l12 12M18 6L6 18",
    question: "M9 9a3 3 0 1 1 4.5 2.6c-1 .6-1.5 1.2-1.5 2.4M12 18h.01",
    warning: "M12 4l9 16H3zM12 10v4M12 17h.01",
    talk: "M4 5h16v11H9l-5 4z",
    shield: "M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z",
    rupee: "M7 5h10M7 9h10M7 5c8 0 8 8 0 8l8 7",
    list: "M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01",
    send: "M4 12l16-8-6 17-3-7z",
    upload: "M12 16V5M7 10l5-5 5 5M5 20h14",
    factory: "M3 20V9l6 4V9l6 4V4h6v16zM7 17h2M13 17h2",
    tools: "M14 7a4 4 0 0 0 5 5l-8 8a2.8 2.8 0 0 1-4-4l8-8M14 7l3-3a4 4 0 0 1 3 3l-3 3",
    shop: "M4 10l1.5-5h13L20 10M4 10a2.7 2.7 0 0 0 5.3 0 2.7 2.7 0 0 0 5.4 0 2.7 2.7 0 0 0 5.3 0M5 12v8h14v-8M10 20v-5h4v5",
    leaf: "M5 19C4 10 10 5 20 5c0 10-6 15-13 13M5 20c3-6 6-8 10-10",
    village: "M3 11l9-7 9 7M6 10v10h12V10M10 20v-5h4v5",
    city: "M4 20V8h7v12M11 20V4h9v16M3 20h18M7 11h1M7 15h1M14 8h3M14 12h3M14 16h3",
    sprout: "M12 20v-8M12 12C12 8 9 6 5 6c0 4 3 6 7 6zM12 12c0-3 3-5 7-5 0 3-3 5-7 5z",
    clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l4 2",
    print: "M7 9V4h10v5M7 18H4v-8h16v8h-3M7 14h10v6H7z",
    trash: "M5 7h14M9 7V4h6v3M7 7l1 13h8l1-13",
  };

  function icon(name) {
    return svg("svg", { viewBox: "0 0 24 24", class: "icon", "aria-hidden": "true", focusable: "false" },
      svg("path", { d: ICONS[name] || ICONS.question }));
  }

  function button(label, iconName, attrs) {
    const options = { type: "button", ...attrs };
    options.class = "btn " + (options.class || "");
    return el("button", options, iconName ? icon(iconName) : null, el("span", {}, label));
  }

  // rupees with Indian grouping
  function money(n) {
    if (typeof n !== "number") return "-";
    return (n < 0 ? "-₹" : "₹") + Math.abs(n).toLocaleString("en-IN");
  }

  class ApiError extends Error {
    constructor(status, code, message) {
      super(message);
      this.status = status;
      this.code = code;
      this.network = status === 0;
    }
  }

  async function api(method, path, options) {
    const { body, token, timeout = 20000 } = options || {};
    const headers = {};
    if (token) headers.Authorization = "Bearer " + token;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    let response, data;
    try {
      response = await fetch(path, {
        method: method, headers: headers, cache: "no-store",
        body: body === undefined ? undefined : JSON.stringify(body), signal: AbortSignal.timeout(timeout),
      });
      data = await response.json();
    } catch (e) {
      throw new ApiError(0, "network", "network failure");
    }
    if (!response.ok) throw new ApiError(response.status, data.error || "other", data.message || "");
    return data;
  }

  function errorText(lang, error) {
    const known = "err_" + error.code;
    return I18N.t(lang, error.key || (error.network ? "no_network" : I18N.STRINGS.en[known] ? known : "err_other"));
  }

  // A translated line for the person, plus the server's own words in small print.
  function errorBox(lang, error) {
    if (!error) return null;
    return el("div", { class: "notice bad" }, icon("warning"),
      el("div", {}, el("p", {}, errorText(lang, error)),
        !error.network && !error.key && error.message ? el("p", { class: "small", lang: "en" }, error.message) : null));
  }

  // Screen readers hear changes from one region that is never redrawn.
  function announce(text) {
    const region = document.getElementById("live");
    if (region.textContent !== text) region.textContent = text;
  }

  // Redrawing replaces every control, so focus is carried over by id: back to the same control (once it is enabled
  // again), to the heading when that control is gone, and to the heading of a new screen.
  function focusKeeper() {
    let wanted = null, shown = null;
    return {
      before() {
        const active = document.activeElement;
        if (active && active.id) wanted = active.id;
      },
      after(screen) {
        const moved = shown !== null && shown !== screen;
        shown = screen;
        if (moved) wanted = "screen-heading";
        if (!wanted) return;
        const node = document.getElementById(wanted) || document.getElementById("screen-heading");
        if (!node || node.disabled) return;
        node.focus({ preventScroll: !moved });
        wanted = null;
      },
    };
  }

  // A reply that arrives after the person has moved on (another case, signed out): ignored, error or not.
  class Stale extends Error {}

  function registerWorker() {
    if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
  }

  root.UI = { el: el, svg: svg, icon: icon, button: button, money: money, api: api, ApiError: ApiError,
    errorBox: errorBox, errorText: errorText, announce: announce, focusKeeper: focusKeeper, Stale: Stale,
    registerWorker: registerWorker };
})(this);
