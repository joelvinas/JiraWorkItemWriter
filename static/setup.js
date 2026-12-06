(() => {
  if (document.body.dataset.admin !== "true") return;

  const $ = (id) => document.getElementById(id);
  const state = { plan: null, pending: null };

  function show(el, text) {
    el.textContent = text;
    el.hidden = !text;
  }

  function listInto(ul, items) {
    ul.replaceChildren();
    items.forEach((text) => {
      const li = document.createElement("li");
      li.textContent = text;
      ul.appendChild(li);
    });
    ul.hidden = items.length === 0;
  }

  function actionList(ul, actions, button) {
    ul.replaceChildren();
    actions.forEach((a) => {
      const li = document.createElement("li");
      const label = document.createElement("label");
      label.className = "check";
      const box = document.createElement("input");
      box.type = "checkbox";
      box.value = a.id;
      box.addEventListener("change", () => (button.disabled = !ul.querySelector("input:checked")));
      const span = document.createElement("span");
      span.textContent = a.title;
      if (a.detail) {
        const small = document.createElement("small");
        small.textContent = a.detail;
        span.appendChild(small);
      }
      label.append(box, span);
      li.appendChild(label);
      ul.appendChild(li);
    });
    button.disabled = true;
    if (!actions.length) {
      const li = document.createElement("li");
      li.className = "hint";
      li.textContent = "Nothing to add right now.";
      ul.appendChild(li);
    }
  }

  function render(plan) {
    state.plan = plan;
    const warn = $("adminWarn");
    if (plan.is_admin === false) {
      show(
        warn,
        "Interim-Site-Admin is not a Jira administrator right now, so Jira will refuse every change. " +
          "Add it to the Jira administrators group, then press Read Jira again."
      );
    } else {
      show(warn, "");
    }
    actionList($("fieldActions"), plan.actions.filter((a) => a.group === "fields"), $("applyFields"));
    actionList($("screenActions"), plan.actions.filter((a) => a.group === "screens"), $("applyScreens"));
    listInto($("manual"), plan.manual || []);
    $("manualNone").hidden = (plan.manual || []).length > 0;
    listInto($("problems"), plan.problems || []);
    listInto($("notes"), plan.warnings || []);
    const denied = plan.denied || [];
    show(
      $("denied"),
      denied.length ? "Calls Jira refused: " + denied.map((d) => d.call).join("; ") : ""
    );
    show($("complete"), plan.complete ? "Everything config.json declares is in place." : "");
  }

  async function post(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    return res.json();
  }

  async function read() {
    $("read").disabled = true;
    show($("error"), "");
    $("state").textContent = "Asking Jira...";
    try {
      const data = await post("/api/setup/plan");
      if (!data.ok) {
        show($("error"), data.error || "Something went wrong.");
        $("state").textContent = "";
        return;
      }
      render(data.plan);
      $("state").textContent = "Read from Jira at " + new Date().toLocaleTimeString() + ".";
    } catch (err) {
      show($("error"), "Could not reach the app. Is it still running?");
      $("state").textContent = "";
    } finally {
      $("read").disabled = false;
    }
  }

  function ask(ul, verb, button) {
    const ids = Array.from(ul.querySelectorAll("input:checked")).map((b) => b.value);
    if (!ids.length) return;
    state.pending = { ids, button };
    $("confirmText").textContent =
      `${verb} ${ids.length} item${ids.length === 1 ? "" : "s"} in Jira as Interim-Site-Admin. ` +
      "This only adds; nothing is deleted or changed. Items that are already done are skipped.";
    $("confirm").showModal();
  }

  $("applyFields").addEventListener("click", () => ask($("fieldActions"), "Create", $("applyFields")));
  $("applyScreens").addEventListener("click", () => ask($("screenActions"), "Add", $("applyScreens")));
  $("read").addEventListener("click", read);

  $("confirm").addEventListener("close", async () => {
    if ($("confirm").returnValue !== "ok" || !state.pending) return;
    const { ids } = state.pending;
    state.pending = null;
    $("applyFields").disabled = true;
    $("applyScreens").disabled = true;
    show($("error"), "");
    $("state").textContent = "Applying...";
    try {
      const data = await post("/api/setup/apply", { ids });
      if (!data.ok) {
        show($("error"), data.error || "Something went wrong.");
        $("state").textContent = "";
        return;
      }
      const results = $("results");
      results.replaceChildren();
      data.results.forEach((r) => {
        const li = document.createElement("li");
        li.textContent = (r.ok ? (r.skipped ? "Skipped: " : "Done: ") : "FAILED: ") + r.id + " - " + r.message;
        if (!r.ok) li.className = "error";
        results.appendChild(li);
      });
      $("resultsHead").hidden = false;
      render(data.plan);
      const wc = data.writer_check;
      if (wc && wc.error) {
        show($("writerCheck"), "Could not check as the writer account: " + wc.error);
      } else if (wc && wc.ok) {
        show($("writerCheck"), "As the writer account: every configured field is ready to use. Open the Field check page to see the details.");
      } else if (wc) {
        show($("writerCheck"), "As the writer account, these are still not ready: " + wc.problems.join("; "));
      }
      $("state").textContent = "Done. Setup may need another round: contexts and screens depend on the fields existing.";
    } catch (err) {
      show($("error"), "Could not reach the app. Is it still running?");
      $("state").textContent = "";
    } finally {
      $("confirm").returnValue = "";
    }
  });

  read();
})();
