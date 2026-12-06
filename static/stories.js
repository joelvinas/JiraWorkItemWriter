(() => {
  const $ = (id) => document.getElementById(id);
  const site = (document.body.dataset.baseUrl || "").replace(/\/$/, "");
  const configured = document.body.dataset.configured === "true";
  const state = { files: [], stories: [], selected: null, prep: null, gate: null, parent: null, action: null };

  // ---- the two modes -------------------------------------------------------------------
  function setMode(mode) {
    const create = mode !== "edit";
    $("createMode").hidden = !create;
    $("editMode").hidden = create;
    $("modeCreate").setAttribute("aria-pressed", String(create));
    $("modeEdit").setAttribute("aria-pressed", String(!create));
    try {
      localStorage.setItem("stories-mode", create ? "create" : "edit");
    } catch (err) {
      /* a remembered choice is a convenience only */
    }
  }
  $("modeCreate").addEventListener("click", () => setMode("create"));
  $("modeEdit").addEventListener("click", () => setMode("edit"));
  let saved = "create";
  try {
    saved = localStorage.getItem("stories-mode") || "create";
  } catch (err) {
    /* private window: stay on the default */
  }
  setMode(saved);

  // ---- helpers ---------------------------------------------------------------------------
  function el(tag, props, ...children) {
    const node = document.createElement(tag);
    Object.assign(node, props || {});
    children.forEach((c) => node.append(c instanceof Node ? c : document.createTextNode(c)));
    return node;
  }
  function show(node, text) {
    node.textContent = text || "";
    node.hidden = !text;
  }
  function fill(ul, items) {
    ul.replaceChildren();
    items.forEach((text) => ul.appendChild(el("li", null, text)));
    ul.hidden = items.length === 0;
  }
  function link(key) {
    if (!site) return document.createTextNode(key);
    return el("a", { href: `${site}/browse/${key}`, target: "_blank", rel: "noopener noreferrer" }, key);
  }
  function error(message) {
    show($("sError"), message);
  }
  async function api(url, extra) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ files: state.files, project: $("sProject").value, ...(extra || {}) }),
    });
    return res.json();
  }
  async function plain(url, body) {
    const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    return res.json();
  }
  function storyByCanonical(c) {
    return state.stories.find((s) => s.canonical === c);
  }
  function stateLabel(s) {
    if (s.state === "created") return `created as ${s.jira_key}` + (s.waiting_on.length ? `, waiting on ${s.waiting_on.join(", ")}` : "");
    return "not created";
  }

  // ---- confirmation dialog ---------------------------------------------------------------
  function ask(title, text, action, okLabel, bodies) {
    $("sConfirmTitle").textContent = title;
    $("sConfirmText").textContent = text;
    $("sConfirmOk").textContent = okLabel || "Continue";
    const box = $("sConfirmBodies");
    box.replaceChildren();
    (bodies || []).forEach((b) =>
      box.append(el("details", { className: "request" }, el("summary", null, b.label), el("pre", { className: "code" }, JSON.stringify(b.body, null, 2))))
    );
    box.hidden = !(bodies && bodies.length);
    state.action = action;
    $("sConfirm").showModal();
  }
  $("sConfirm").addEventListener("close", () => {
    const action = state.action;
    state.action = null;
    if ($("sConfirm").returnValue === "ok" && action) action();
    $("sConfirm").returnValue = "";
  });

  // ---- choosing the files ----------------------------------------------------------------
  const drop = $("sDrop");
  const fileInput = $("sFile");
  function readAll(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    Promise.all(files.map((f) => f.text().then((text) => ({ name: f.name, text })))).then((read) => {
      state.files = read;
      $("sDropTitle").textContent = read.length === 1 ? read[0].name : `${read.length} story files`;
      $("sDropSub").textContent = "click to choose others";
      drop.classList.add("has-file");
      state.selected = null;
      refresh();
    });
  }
  drop.addEventListener("click", () => fileInput.click());
  drop.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      fileInput.click();
    }
  });
  fileInput.addEventListener("change", () => readAll(fileInput.files));
  ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (e) => readAll(e.dataTransfer.files));
  $("sProject").addEventListener("change", () => state.files.length && refresh());

  // ---- the list --------------------------------------------------------------------------
  async function refresh() {
    error("");
    let data;
    try {
      data = await api("/api/stories/list");
    } catch (err) {
      error("Could not reach the app. Is it still running?");
      return;
    }
    if (!data.ok) {
      error(data.error);
      $("sSelect").replaceChildren();
      $("sSelect").disabled = true;
      $("sMain").hidden = true;
      $("sEmpty").hidden = false;
      return;
    }
    state.stories = data.stories;
    state.parent = data.parent;
    fill($("sFileWarnings"), data.warnings);
    const select = $("sSelect");
    select.replaceChildren();
    data.stories.forEach((s) => {
      const summary = s.summary.length > 40 ? s.summary.slice(0, 40) + "..." : s.summary;
      select.appendChild(el("option", { value: s.canonical }, `${s.proposed} - ${summary}  [${stateLabel(s)}]`));
    });
    select.disabled = false;
    if (!state.selected || !storyByCanonical(state.selected)) state.selected = (data.stories.find((s) => s.state === "not_pushed") || data.stories[0]).canonical;
    select.value = state.selected;
    const made = data.stories.filter((s) => s.state === "created").length;
    $("sProgress").textContent = `${made} of ${data.stories.length} Stories created.`;
    $("sEmpty").hidden = true;
    $("sMain").hidden = false;
    renderParent();
    renderLinks(data.links);
    renderWaiting(data.waiting);
    const todo = data.stories.length - made;
    $("sCreateAll").disabled = !configured || todo === 0;
    $("sCreateAllHint").textContent = todo ? `${todo} Stor${todo === 1 ? "y" : "ies"} not created yet.` : "Every Story is created.";
    await prepare();
  }
  $("sSelect").addEventListener("change", () => {
    state.selected = $("sSelect").value;
    $("sOutcome").hidden = true;
    $("sFixups").replaceChildren();
    prepare();
  });

  function renderParent() {
    const p = state.parent;
    $("sParent").textContent = p.jira_key
      ? `${p.as_written} is ${p.jira_key} in Jira.`
      : `${p.as_written} has not been created in Jira yet. Create that Epic on the Epics page first.`;
    if (p.jira_key) {
      $("sParent").replaceChildren(document.createTextNode(`${p.as_written === p.jira_key ? "" : p.as_written + " is "}`), link(p.jira_key), document.createTextNode(" in Jira."));
    }
  }

  // ---- one Story: the preview ------------------------------------------------------------
  async function prepare() {
    if (!state.selected) return;
    $("sDetail").hidden = false;
    $("sCreate").disabled = true;
    const s = storyByCanonical(state.selected);
    $("sTitle").textContent = `${s.proposed}  ${s.summary}`;
    show($("sState"), stateLabel(s));
    show($("sGate"), "Checking with Jira...");
    let data;
    try {
      data = await api("/api/stories/prepare", { story: state.selected });
    } catch (err) {
      show($("sGate"), "Could not reach the app. Is it still running?");
      return;
    }
    if (!data.ok) {
      show($("sGate"), "");
      error(data.error);
      return;
    }
    state.prep = data.prep;
    state.gate = data.gate;
    $("sGate").className = "note" + (data.gate.ok ? "" : " error");
    show($("sGate"), data.gate.ok ? "The writer can create Stories in this project, and the parent Epic is ready." : "The writer cannot create this Story yet:");
    fill($("sGateReasons"), data.gate.reasons);
    fill($("sGateNotes"), data.gate.notes);
    renderParentGone(data.gate);
    const prep = data.prep;
    // while the gate refuses, its reasons are already shown above; prep.problems would only repeat them
    fill($("sWarnings"), [...(data.gate.ok ? prep.problems.filter((p) => prep.status !== "duplicate_unchecked") : []), ...prep.warnings]);
    const dupes = prep.duplicates;
    $("sDuplicates").hidden = dupes.length === 0;
    const list = $("sDuplicatesList");
    list.replaceChildren();
    dupes.forEach((d) => list.appendChild(el("li", null, link(d.key), `  ${d.summary}`)));
    $("sUnchecked").hidden = prep.status !== "duplicate_unchecked";
    show($("sUncheckedText"), prep.status === "duplicate_unchecked" ? prep.problems.join(" ") : "");
    $("sBody").textContent = prep.body ? JSON.stringify(prep.body, null, 2) : "(nothing to send)";
    $("sRequestBox").hidden = !prep.body;
    const pending = prep.pending.map((c) => (storyByCanonical(c) || {}).proposed || c);
    show($("sPendingNote"), pending.length ? `These mentions stay as written until those Stories exist, then are updated: ${pending.join(", ")}.` : "");
    show($("sLinkPlan"), prep.links.length ? `Links this Story queues: ${prep.links.join("; ")}.` : "");
    renderMap(prep.report);
    $("sCreate").disabled = !(configured && prep.status === "ready" && data.gate.ok && dupes.length === 0);
  }
  function renderParentGone(gate) {
    show($("sParentGone"), gate.parent_gone ? gate.reasons[0] : "");
    $("sForgetParent").hidden = !gate.parent_gone;
    state.goneParent = gate.parent_gone ? gate.parent_canonical : null;
  }
  function renderMap(report) {
    const body = $("sMapBody");
    body.replaceChildren();
    report.forEach((f) => {
      const cells = [f.yaml_key, `${f.name} (${f.jira_field})`, f.format, f.chars == null ? "" : f.chars.toLocaleString(), f.preview || ""];
      body.append(el("tr", null, ...cells.map((t, i) => el("td", { className: i === 3 ? "num" : "" }, t))));
    });
  }
  $("sCopy").addEventListener("click", async () => {
    const btn = $("sCopy");
    try {
      await navigator.clipboard.writeText($("sBody").textContent);
      btn.textContent = "Copied";
    } catch (err) {
      btn.textContent = "Select and press Ctrl+C";
    }
    setTimeout(() => (btn.textContent = "Copy JSON"), 1600);
  });

  // ---- creating one ----------------------------------------------------------------------
  function parentLine() {
    return state.parent && state.parent.jira_key ? state.parent.jira_key : state.parent.as_written;
  }
  function confirmCreate(allowDuplicate, title) {
    const s = storyByCanonical(state.selected);
    ask(title || `Create ${s.proposed}?`,
      `This adds one Story to Jira project ${$("sProject").value}, under the Epic ${parentLine()}. The live check and the duplicate check are run again first. ` +
        "A failed create is never retried automatically.", () => createOne(allowDuplicate), allowDuplicate ? "Create anyway" : "Create");
  }
  $("sCreate").addEventListener("click", () => confirmCreate(false));
  $("sCreateAnyway").addEventListener("click", () => confirmCreate(true, "Create a new Story even though one exists?"));
  $("sCreateUnchecked").addEventListener("click", () => confirmCreate(true, "Create without the duplicate check?"));

  async function createOne(allowDuplicate) {
    $("sCreate").disabled = true;
    $("sOutcome").hidden = true;
    $("sFixups").replaceChildren();
    let data;
    try {
      data = await api("/api/stories/create", { story: state.selected, allow_duplicate: allowDuplicate });
    } catch (err) {
      outcome(false, "Could not reach the app. Is it still running?");
      return;
    }
    if (!data.ok) {
      outcome(false, data.error);
      if (data.parent_gone) await refresh();
      return;
    }
    const r = data.result;
    if (r.status === "created") {
      const out = $("sOutcome");
      out.className = "outcome";
      out.replaceChildren(document.createTextNode("Created "), link(r.jira_key), document.createTextNode(` for ${r.label}.`));
      out.hidden = false;
      r.warnings.forEach((w) => $("sFixups").appendChild(el("li", { className: "note" }, w)));
      r.links.forEach((l) => $("sFixups").appendChild(linkLine(l)));
      renderFixups(r.fixups);
    } else if (r.status === "failed") {
      outcome(false, r.message + (r.maybe_created ? " Jira may have created it anyway: check, then press Create again; the duplicate check will find it." : ""));
    } else {
      outcome(false, r.message || `Nothing was created (${r.status}).`);
    }
    await refresh();
  }
  function outcome(ok, message) {
    const out = $("sOutcome");
    out.className = "outcome" + (ok ? "" : " fail");
    out.textContent = message;
    out.hidden = false;
  }
  function linkLine(l) {
    const words = { created: "Linked", exists: "Already linked", failed: "Link FAILED", conflict: "Link NOT created (it conflicts)" }[l.status];
    return el("li", { className: "note" + (l.status === "failed" || l.status === "conflict" ? " error" : "") },
      `${words}: ${l.text} (${l.link_type}).` + (l.message && l.status !== "created" ? "  " + l.message : ""));
  }

  // ---- create all remaining --------------------------------------------------------------
  $("sCreateAll").addEventListener("click", async () => {
    $("sBatchOutcome").hidden = true;
    let data;
    try {
      data = await api("/api/stories/preview-all");
    } catch (err) {
      error("Could not reach the app. Is it still running?");
      return;
    }
    if (!data.ok) {
      error(data.error);
      return;
    }
    if (!data.gate.ok) {
      $("sBatchOutcome").className = "outcome fail";
      show($("sBatchOutcome"), "The writer cannot create these Stories yet: " + data.gate.reasons.join("; "));
      return;
    }
    const bodies = data.previews.filter((p) => p.prep.body).map((p) => ({ label: p.label, body: p.prep.body }));
    const blocked = data.previews.filter((p) => !p.prep.body || p.prep.status !== "ready");
    const note = blocked.length ? ` ${blocked.length} of them will stop the run: ${blocked.map((p) => p.label).join(", ")}.` : "";
    ask(`Create ${data.count} Stor${data.count === 1 ? "y" : "ies"}?`,
      `Project ${data.project}, under the Epic ${data.gate.parent ? data.gate.parent.key : parentLine()}: ${data.count} Stor${data.count === 1 ? "y" : "ies"}, one after another, in file order. ` +
        "It stops at the first one that is not created, for any reason, including an answer that leaves it unclear whether the Story was made. " +
        "To continue after a stop, start it again; the duplicate check finds anything that was made." + note,
      runAll, "Create all", bodies);
  });

  async function runAll() {
    $("sCreateAll").disabled = true;
    let data;
    try {
      data = await api("/api/stories/create-all");
    } catch (err) {
      $("sBatchOutcome").className = "outcome fail";
      show($("sBatchOutcome"), "Could not reach the app. Is it still running?");
      return;
    }
    if (!data.ok) {
      $("sBatchOutcome").className = "outcome fail";
      show($("sBatchOutcome"), data.error);
      await refresh();
      return;
    }
    const b = data.batch;
    const made = b.results.filter((r) => r.status === "created").length;
    $("sBatchOutcome").className = "outcome" + (b.stopped ? " fail" : "");
    show($("sBatchOutcome"), b.stopped ? `Stopped after ${made} created. ${b.stopped}` + (b.remaining.length ? ` Not attempted: ${b.remaining.join(", ")}.` : "") : `Created ${made}. Every Story now exists.`);
    const list = $("sBatchResults");
    list.replaceChildren();
    b.results.forEach((r) => {
      const li = el("li", { className: "note" + (r.status === "created" ? "" : " error") });
      li.append(el("strong", null, `${r.label}: `), document.createTextNode(r.status === "created" ? "created as " : `${r.status}. ${r.message}`));
      if (r.status === "created") li.append(link(r.jira_key));
      list.appendChild(li);
      r.links.forEach((l) => list.appendChild(linkLine(l)));
      r.fixups.forEach((f) => list.appendChild(fixupLine(f)));
    });
    await refresh();
  }

  // ---- earlier Stories that were updated, or could not be --------------------------------
  function fixupLine(f) {
    const ok = f.status === "updated" || f.status === "nothing";
    const li = el("li", { className: "note" + (ok ? "" : " error") });
    li.append(el("strong", null, `${f.label}${f.jira_key ? " (" + f.jira_key + ")" : ""}: `),
      document.createTextNode(f.status === "updated" ? `updated ${f.fields.join(", ")}.` : f.message));
    if (f.changes && f.changes.length) {
      const table = el("table", { className: "map" });
      table.append(el("thead", null, el("tr", null, ...["Field", "Last written", "In Jira now", "Would write"].map((t) => el("th", null, t)))));
      const body = el("tbody");
      f.changes.forEach((c) => body.append(el("tr", null, ...[c.field, c.recorded, c.in_jira_now, c.ours].map((t) => el("td", { className: "pre" }, t)))));
      table.append(body);
      li.append(table);
    }
    if (f.status === "blocked" || f.status === "no_baseline") {
      const btn = el("button", { type: "button", className: "ghost" }, "Overwrite with ours");
      btn.addEventListener("click", () => ask(`Overwrite ${f.jira_key}?`,
        "This replaces what is in Jira for the fields shown with the text from the file. The person's edit stays in the history, but not in Jira.",
        () => update([f.source], true), "Overwrite"));
      li.append(btn);
    }
    if (f.status === "gone") li.append(forgetButton(f.source, f.label, f.jira_key));
    return li;
  }
  function renderFixups(fixups) {
    fixups.forEach((f) => $("sFixups").appendChild(fixupLine(f)));
  }

  // ---- forgetting a mapping --------------------------------------------------------------
  function confirmForget(canonical, label, key) {
    ask(`Forget that ${label} is ${key}?`,
      `${key} is no longer in Jira. Forgetting changes only this app's database, never Jira: ${label} is treated as not created, so it can be created again. ` +
        "Its history is kept. Text that mentions it is queued to be updated when it exists again.",
      async () => {
        const data = await plain("/api/forget", { canonical, confirm: true });
        if (!data.ok) error(data.error);
        await refresh();
      }, "Forget");
  }
  function forgetButton(canonical, label, key) {
    const btn = el("button", { type: "button", className: "ghost" }, "Forget this mapping...");
    btn.addEventListener("click", () => confirmForget(canonical, label, key));
    return btn;
  }
  $("sForgetParent").addEventListener("click", () => {
    if (state.goneParent) confirmForget(state.goneParent, state.parent.as_written, state.parent.jira_key || state.parent.as_written);
  });

  // ---- links -----------------------------------------------------------------------------
  function renderLinks(links) {
    const all = [...links.created.map((l) => [l, "created"]), ...links.ready.map((l) => [l, "ready"]), ...links.waiting.map((l) => [l, "waiting"]), ...links.failed.map((l) => [l, "failed"])];
    $("sLinksBox").hidden = all.length === 0;
    const list = $("sLinks");
    list.replaceChildren();
    all.forEach(([l, kind]) => {
      const words = { created: "created", ready: "ready to create", waiting: "waiting for a Story that does not exist yet", failed: "FAILED" }[kind];
      list.appendChild(el("li", { className: "note" + (kind === "failed" ? " error" : "") }, `${l.text} (${l.link_type}) - ${words}.` + (kind === "failed" && l.message ? "  " + l.message : "")));
    });
    $("sMakeLinks").hidden = links.ready.length === 0;
    $("sRetryLinks").hidden = links.failed.length === 0;
  }
  async function linksNow(retry) {
    const data = await api("/api/stories/links", { retry_failed: retry });
    if (!data.ok) {
      show($("sLinksOutcome"), data.error);
      return;
    }
    show($("sLinksOutcome"), data.made.length ? data.made.map((m) => `${m.status}: ${m.text}`).join("; ") : "Nothing to create.");
    renderLinks(data.links);
  }
  $("sMakeLinks").addEventListener("click", () => linksNow(false));
  $("sRetryLinks").addEventListener("click", () => ask("Try the failed links again?", "Each failed link is queued again and tried once. Nothing is retried by itself.", () => linksNow(true), "Try again"));

  // ---- the waiting list ------------------------------------------------------------------
  function renderWaiting(waiting) {
    $("sWaitingBox").hidden = waiting.length === 0;
    const list = $("sWaiting");
    list.replaceChildren();
    waiting.forEach((w) => {
      const targets = w.targets.map((t) => `${t.label}${t.exists ? " (exists now: ready to update)" : ""}`).join(", ");
      list.appendChild(el("li", null, link(w.jira_key), `  ${w.label}: waiting on ${targets}`));
    });
    $("sRetry").hidden = !waiting.some((w) => w.targets.some((t) => t.exists));
  }
  async function update(sources, force) {
    const data = await api("/api/stories/update", { sources, force: !!force });
    if (!data.ok) {
      outcome(false, data.error);
      return;
    }
    $("sFixups").replaceChildren();
    renderFixups(data.fixups);
    $("sOutcome").hidden = true;
    await refresh();
  }
  $("sRetry").addEventListener("click", () => update(null, false));

  if (!configured) {
    fileInput.disabled = true;
    error("Fix the setting shown below the form, then reload this page.");
  }
})();
