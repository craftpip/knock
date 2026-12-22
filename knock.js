/* Knock's login, in a frame over your app's page. Everything about it: LOGIN.md
   <script src="http://KNOCK:8341/knock.js" data-app="NAME" data-callback="/knock/callback"></script>
   Puts a button here, or uses yours: data-button="#id". After the sign-in it posts {"grant": "…"} to the callback on
   your server, which swaps it for a session with /verify. If that answers 2xx, the page reloads. */
(() => {
  const me = document.currentScript, knock = new URL(me.src).origin, app = me.dataset.app;
  const callback = me.dataset.callback || "/knock/callback", memory = "knock-open";
  const icon = document.createElement("span");
  icon.innerHTML = `<svg width="20" height="20" fill="currentColor" viewBox="0 0 64 64" aria-hidden="true"><mask id="knock-mask"><path d="M0 0h64v64H0z" fill="#fff"/><rect x="2.5" y="38.5" width="44" height="18" rx="9" fill="#000"/></mask><g mask="url(#knock-mask)"><rect x="4" y="16" width="12.5" height="30" rx="6.2"/><rect x="18.5" y="9" width="12.5" height="37" rx="6.2"/><rect x="33" y="9" width="12.5" height="37" rx="6.2"/><rect x="47.5" y="16" width="12.5" height="30" rx="6.2"/></g><rect x="5.5" y="41.5" width="38" height="12" rx="6"/></svg>`;
  Object.assign(icon.style, { display: "inline-flex", verticalAlign: "-5px", marginRight: "9px" });
  let frame, before, late, button, outline;
  const note = document.createElement("p"); note.setAttribute("role", "alert");
  const remember = v => { try { v ? sessionStorage.setItem(memory, v) : sessionStorage.removeItem(memory); } catch {} };

  // The login's shape, shown at once while the frame loads. Styled by script only: an app's CSP may forbid <style>.
  function sketch() {
    const dark = matchMedia("(prefers-color-scheme: dark)").matches, still = matchMedia("(prefers-reduced-motion: reduce)").matches;
    const box = (style, ...inside) => { const x = document.createElement("div"); Object.assign(x.style, { boxSizing: "border-box" }, style); x.append(...inside); return x; };
    const bar = (width, height, top, more) => box({ width, height: height + "px", marginTop: top + "px", borderRadius: "6px", background: dark ? "#2b2b2f" : "#f0f0f2", ...more });
    const bars = [bar("86px", 26, 0), bar("70%", 24, 25), bar("90%", 12, 14), bar("100%", 50, 25, { borderRadius: "99px", background: dark ? "#3a3a40" : "#dcdce0" }), bar("112px", 12, 22, { margin: "22px auto 0" })];
    const card = box({ width: "100%", maxWidth: "368px", height: "266px", padding: "24px 28px 16px", borderRadius: "22px", background: dark ? "#1a1a1c" : "#fff", boxShadow: "0 12px 40px #00000040" }, ...bars);
    const cover = box({ position: "fixed", inset: 0, zIndex: 2147483646, display: "grid", placeItems: "center", padding: "16px", background: "#0000006b" }, card);
    cover.setAttribute("role", "status"); cover.setAttribute("aria-label", "Loading Knock’s login");
    cover.addEventListener("click", close);
    document.body.append(cover);
    if (!still && card.animate) {
      card.animate([{ opacity: 0, transform: "translateY(10px)" }, {}], { duration: 180, easing: "ease-out" });
      bars.forEach((x, i) => {
        x.animate([{ opacity: 0, transform: "translateY(6px)" }, {}], { duration: 200, delay: 60 + i * 50, easing: "ease-out", fill: "backwards" });
        x.animate([{ opacity: 1 }, { opacity: .5 }, { opacity: 1 }], { duration: 1400, delay: 500, iterations: Infinity });
      });
    }
    return cover;
  }
  function close() {
    clearTimeout(late); remember(); outline?.remove(); outline = null; frame?.remove(); frame = null; before?.focus?.();
  }
  function open() {
    if (frame) return;
    note.textContent = "";
    before = document.activeElement;
    outline = sketch();
    frame = document.createElement("iframe");
    frame.title = "Sign in to " + app;
    frame.src = `${knock}/login?app=${encodeURIComponent(app)}&origin=${encodeURIComponent(location.origin)}`;
    Object.assign(frame.style, { position: "fixed", inset: 0, width: "100%", height: "100%", border: 0, zIndex: 2147483647, colorScheme: "light", background: "none", visibility: "hidden" });
    document.body.append(frame);
    late = setTimeout(() => {
      close(); note.textContent = `Knock’s login didn’t open. Check that Knock runs and that ${location.origin} is an address of ${app} there.`; button.after(note);
    }, 8000);
  }
  addEventListener("message", async e => {
    if (!frame || e.origin !== knock || e.source !== frame.contentWindow) return;
    if (e.data?.knock === "ready") {
      clearTimeout(late); frame.style.visibility = ""; outline?.remove(); outline = null; frame.focus();
      return remember(Date.now());   // phones often reload a page while the user is in the chat app
    }
    if (e.data?.knock === "close") return close();
    if (e.data?.knock === "signed-in") { remember(); return location.reload(); }   // Knock knows this browser: no code needed
    if (e.data?.knock !== "grant") return;
    let error = `${app} could not finish the sign-in. Try again.`;
    try {
      const r = await fetch(callback, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ grant: e.data.grant }) });
      if (r.ok) { remember(); return location.reload(); }
      error = (await r.json()).error || error;
    } catch {}
    frame?.contentWindow.postMessage({ knock: "error", error }, knock);
  });

  function start() {
    button = me.dataset.button && document.querySelector(me.dataset.button);
    if (!button) {
      button = document.createElement("button");
      button.type = "button"; button.textContent = "Sign in with Knock";
      Object.assign(button.style, { minHeight: "44px", padding: "8px 20px", border: "1px solid #c3c7cc", borderRadius: "8px", background: "#fff", color: "#1f2328", font: "600 15px/1.2 system-ui, sans-serif", cursor: "pointer" });
      me.after(button);
    }
    if (button.dataset.knock) return;   // loaded twice
    button.dataset.knock = "on";
    // Like “Sign in with Google”: the icon stays on the button, also when the app rewrites its text.
    const dress = () => button.contains(icon) || button.prepend(icon);
    dress(); new MutationObserver(dress).observe(button, { childList: true });
    button.addEventListener("click", open);
    let at = 0; try { at = +sessionStorage.getItem(memory); } catch {}
    if (Date.now() - at < 150000) open(); else remember();
  }
  document.readyState === "loading" ? addEventListener("DOMContentLoaded", start) : start();
})();
