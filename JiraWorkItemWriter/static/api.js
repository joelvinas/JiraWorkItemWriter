// Every call this app's pages make to its own /api routes carries the per-run token the server put in the page
// (<meta name="api-token">). A page left open from an earlier run has an old token: the server refuses it with a message,
// and this shows that message at the top of the page instead of leaving a button that seems to do nothing.
(() => {
  const meta = document.querySelector('meta[name="api-token"]');
  const token = meta ? meta.content : "";
  const STALE = "This page is from an earlier session of the app. Reload it.";
  const original = window.fetch.bind(window);

  function banner(message) {
    let box = document.getElementById("sessionBanner");
    if (!box) {
      box = document.createElement("div");
      box.id = "sessionBanner";
      box.setAttribute("role", "alert");
      const text = document.createElement("span");
      text.id = "sessionBannerText";
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = "Reload";
      button.addEventListener("click", () => location.reload());
      box.append(text, button);
      document.body.prepend(box);
    }
    box.querySelector("#sessionBannerText").textContent = message;
    box.hidden = false;
  }

  window.fetch = async (input, init) => {
    let target;
    try {
      target = new URL(typeof input === "string" ? input : input.url, location.href);
    } catch (err) {
      return original(input, init);
    }
    if (target.origin !== location.origin || !target.pathname.startsWith("/api/")) return original(input, init);
    const headers = new Headers((init && init.headers) || (typeof input === "string" ? undefined : input.headers));
    headers.set("X-JWI-Token", token);
    const response = await original(input, { ...(init || {}), headers });
    if (response.status === 403) {
      try {
        const body = await response.clone().json();
        if (body && body.error === STALE) banner(STALE);
      } catch (err) {
        /* not our JSON: leave the response as it is */
      }
    }
    return response;
  };
})();
