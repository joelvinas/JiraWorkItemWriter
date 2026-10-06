(() => {
  const $ = (id) => document.getElementById(id);
  const site = (document.body.dataset.site || "").replace(/\/$/, "");
  const configured = document.body.dataset.configured === "true";
  const state = { yamlText: "", epics: [], selected: null, prep: null, action: null, unregistered: [], dismissed: new Set() };

  const drop = $("drop");
  const fileInput = $("file");

  // ---- small helpers -----------------------------------------------------------------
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
  function error(message) {
    show($("error"), message);
  }
  function link(key) {
    if (!site) return document.createTextNode(key);
    return el("a", { href: `${site}/browse/${key}`, target: "_blank", rel: "noopener noreferrer" }, key);
  }
  function when(iso) {
    if (!iso) return "an unknown time";
    const d = new Date(String(iso).replace(/([+-]\d\d)(\d\d)$/, "$1:$2"));
    return isNaN(d) ? String(iso) : d.toLocaleString();
  }
  async function api(url, extra) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ yaml_text: state.yamlText, project: $("project").value, ...(extra || {}) }),
    });
    return res.json();
  }
  function stateLabel(e) {
    if (e.state === "created")
      return (e.adopted ? `registered as ${e.jira_key} (already in Jira)` : `created as ${e.jira_key}`) +
        (e.waiting_on.length ? `, waiting on ${e.waiting_on.join(", ")}` : "");
    if (e.state === "has_key") return `has Jira key ${e.jira_key}`;
    return "not created";
  }
  function epicByCanonical(canonical) {
    return state.epics.find((x) => x.canonical === canonical);
  }

  // ---- confirmation dialog ------------------------------------------------------------
  function ask(title, text, action, okLabel, danger) {
    $("confirmTitle").textContent = title;
    $("confirmText").textContent = text;
    $("confirmOk").textContent = okLabel || "Continue";
    $("confirm").classList.toggle("danger", !!danger);
    state.action = action;
    $("confirm").showModal();
  }
  $("confirm").addEventListener("close", () => {
    const action = state.action;
    state.action = null;
    if ($("confirm").returnValue === "ok" && action) action();
    $("confirm").returnValue = "";
  });

  // ---- file ---------------------------------------------------------------------------
  function loadFile(file) {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      state.yamlText = String(reader.result || "");
      $("dropTitle").textContent = file.name;
      $("dropSub").textContent = `${(file.size / 1024).toFixed(1)} KB, click to choose another`;
      drop.classList.add("has-file");
      state.selected = null;
      state.dismissed = new Set();
      refresh();
    };
    reader.readAsText(file);
  }
  drop.addEventListener("click", () => fileInput.click());
  drop.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      fileInput.click();
    }
  });
  fileInput.addEventListener("change", () => loadFile(fileInput.files[0]));
  ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (e) => loadFile(e.dataTransfer.files[0]));
  $("project").addEventListener("change", () => state.yamlText && refresh());

  // ---- the list -----------------------------------------------------------------------
  async function refresh() {
    error("");
    let data;
    try {
      data = await api("/api/epics/list");
    } catch (err) {
      error("Could not reach the app. Is it still running?");
      return;
    }
    if (!data.ok) {
      error(data.error);
      $("epicSelect").replaceChildren();
      $("epicSelect").disabled = true;
      $("reconcile").hidden = true;
      return;
    }
    state.epics = data.epics;
    fill($("fileWarnings"), data.file_warnings);
    const select = $("epicSelect");
    select.replaceChildren();
    data.epics.forEach((e) => {
      const summary = e.summary.length > 48 ? e.summary.slice(0, 48) + "..." : e.summary;
      select.appendChild(el("option", { value: e.canonical }, `${e.proposed} - ${summary}  [${stateLabel(e)}]`));
    });
    select.disabled = false;
    if (!state.selected || !data.epics.some((e) => e.canonical === state.selected)) {
      state.selected = (data.epics.find((e) => e.state === "not_pushed") || data.epics[0]).canonical;
    }
    select.value = state.selected;
    const made = data.epics.filter((e) => e.state !== "not_pushed").length;
    $("progress").textContent = `${made} of ${data.epics.length} Epics created or registered.`;
    renderWaiting(data.waiting);
    await Promise.all([reconcileNow(), prepare(), exportNow(false)]);
  }

  // ---- files for the Mise agent -------------------------------------------------------
  const exported = { combined: null };
  function download(name, text) {
    const url = URL.createObjectURL(new Blob([text], { type: "text/yaml;charset=utf-8" }));
    const a = el("a", { href: url, download: name });
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  async function exportNow(save) {
    let data;
    try {
      data = await api("/api/epics/export", save ? { write: true } : {});
    } catch (err) {
      return;
    }
    if (!data.ok) {
      if (save) show($("exportOutcome"), data.error);
      return;
    }
    exported.combined = data.combined;
    $("exportBox").hidden = data.files.length === 0;
    show($("exportPending"), data.not_created.length ? `Not in Jira yet, so not exported: ${data.not_created.join(", ")}.` : "");
    const list = $("exportList");
    list.replaceChildren();
    data.files.forEach((f) => {
      const btn = el("button", { type: "button", className: "ghost" }, "Download");
      btn.addEventListener("click", () => download(f.name, f.text));
      const left = f.unresolved.length ? `  Still mentions ${f.unresolved.join(", ")} (not in Jira yet).` : "";
      list.append(el("li", { className: "note" }, el("strong", null, f.name), `  ${f.proposed}.${left}  `, btn));
    });
    $("exportCombined").hidden = !data.combined;
    $("exportSave").hidden = !data.combined;
    if (save) show($("exportOutcome"), data.written.length ? `Saved: ${data.written.join(", ")}.` : "Nothing to save yet.");
  }
  $("exportCombined").addEventListener("click", () => exported.combined && download(exported.combined.name, exported.combined.text));
  $("exportSave").addEventListener("click", () => exportNow(true));

  $("epicSelect").addEventListener("change", () => {
    state.selected = $("epicSelect").value;
    $("outcome").hidden = true;
    $("fixups").replaceChildren();
    prepare();
  });

  // ---- already in Jira? ---------------------------------------------------------------
  async function reconcileNow() {
    const anyUnknown = state.epics.some((e) => e.state === "not_pushed");
    if (!anyUnknown) {
      $("reconcile").hidden = true;
      return;
    }
    show($("reconcileState"), "Comparing with the Epics in Jira...");
    $("reconcile").hidden = false;
    let data;
    try {
      data = await api("/api/epics/reconcile");
    } catch (err) {
      show($("reconcileState"), "Could not reach the app. Is it still running?");
      return;
    }
    if (!data.ok) {
      show($("reconcileState"), data.error);
      return;
    }
    state.unregistered = data.unregistered;
    renderReconcile(data.matches);
    renderPicker();
  }

  function evidenceLine(c) {
    const who = c.creator ? `${c.creator}${c.creator_is_app ? " (this app's account)" : " (not this app's account)"}` : "an unknown creator";
    return `${c.key} was created by ${who} on ${when(c.created)}, last updated ${when(c.updated)}.`;
  }
  function fieldTable(fields, which) {
    const rows = fields.filter((f) => (which === "different" ? f.status === "different" : f.status !== "different"));
    if (!rows.length) return null;
    const table = el("table", { className: "map" });
    const head = el("tr", null, ...["Field", "Compared", "In the file", "In Jira"].map((t) => el("th", { scope: "col" }, t)));
    table.append(el("thead", null, head));
    const body = el("tbody");
    rows.forEach((f) => {
      const tr = el("tr", null, el("td", null, f.name), el("td", null, f.status), el("td", { className: "pre" }, f.ours), el("td", { className: "pre" }, f.jira));
      body.append(tr);
    });
    table.append(body);
    return table;
  }
  function notes(match) {
    const odd = match.fields.filter((f) => f.status === "formatting only" || f.status === "references only");
    return odd.map((f) => `${f.name}: ${f.status}`);
  }

  function renderReconcile(matches) {
    const same = matches.filter((m) => m.status === "match" && !state.dismissed.has(m.epic));
    const differs = matches.filter((m) => m.status === "differs" && !state.dismissed.has(m.epic));
    const ambig = matches.filter((m) => m.status === "ambiguous" && !state.dismissed.has(m.epic));
    const nothing = same.length + differs.length + ambig.length === 0;
    $("reconcile").hidden = nothing;
    show($("reconcileState"), "");

    // matches: one batch, each expandable
    const sameList = $("sameList");
    sameList.replaceChildren();
    same.forEach((m) => {
      const c = m.candidates[0];
      const box = el("input", { type: "checkbox", checked: true, value: m.epic });
      const extra = notes(m);
      const detail = el("details", null, el("summary", null, "Show the values"));
      const table = fieldTable(m.fields, "mirrored");
      if (table) detail.append(table);
      const li = el("li", null,
        el("label", { className: "check" }, box, el("span", null, `${m.label}  =  ${c.key}`,
          el("small", null, evidenceLine(c) + (extra.length ? "  " + extra.join("; ") + "." : "")))),
        detail);
      sameList.append(li);
    });
    $("sameHead").hidden = same.length === 0;
    $("adoptSelected").hidden = same.length === 0;
    $("adoptSelected").disabled = false;

    // differences: a decision each
    const differsList = $("differsList");
    differsList.replaceChildren();
    differs.forEach((m) => differsList.append(differsCard(m)));
    $("differsHead").hidden = differs.length === 0;

    // ambiguous: choose which
    const ambigList = $("ambigList");
    ambigList.replaceChildren();
    ambig.forEach((m) => ambigList.append(ambiguousCard(m)));
    $("ambigHead").hidden = ambig.length === 0;
  }

  function differsCard(m) {
    const c = m.candidates[0];
    const li = el("li", { className: "note" });
    li.append(el("strong", null, `${m.label}  and  ${c.key}  "${c.summary}"`), el("br"), evidenceLine(c));
    const diffNames = m.fields.filter((f) => f.status === "different").map((f) => f.name);
    li.append(el("p", null, `These fields differ: ${diffNames.join(", ")}.`));
    const table = fieldTable(m.fields, "different");
    if (table) li.append(table);
    if (c.changes.length) {
      li.append(el("p", null, "What changed in Jira since it was created:"));
      const ul = el("ul");
      c.changes.forEach((ch) => {
        const text = `${ch.field}: changed by ${ch.who || "unknown"}${ch.by_app ? " (this app)" : ""} on ${when(ch.when)}, ` +
          `from "${ch.from.slice(0, 80)}" to "${ch.to.slice(0, 80)}"`;
        ul.append(el("li", null, text));
      });
      li.append(ul);
    }
    const mirrored = fieldTable(m.fields, "mirrored");
    if (mirrored) li.append(el("details", null, el("summary", null, "Show the fields that match"), mirrored));

    const merge = el("button", { type: "button", className: "ghost" }, `Merge: use ${c.key} as ${m.label}`);
    merge.addEventListener("click", () => ask(
      `Use ${c.key} as ${m.label}?`,
      `${c.key} is recorded as this Epic. Nothing is written to Jira. The fields that differ (${diffNames.join(", ")}) stay as they are in Jira ` +
        "and are never overwritten by later updates; the rest stays in step with the file.", () => decide("/api/epics/merge", m.epic, c.key), "Merge"));
    const create = el("button", { type: "button", className: "ghost" }, "Create a new Epic anyway");
    create.addEventListener("click", () => ask(
      `Create a new Epic for ${m.label}?`,
      `${c.key} stays as it is, unregistered, and a second Epic is made from the file. Any Epic that mentions ${m.label} will point at the new one.`,
      () => { state.selected = m.epic; $("epicSelect").value = m.epic; create_(true); }, "Create new"));
    const later = el("button", { type: "button", className: "ghost" }, "Not now");
    later.addEventListener("click", () => { state.dismissed.add(m.epic); reconcileNow(); });
    const never = el("button", { type: "button", className: "ghost" }, "Never match this one...");
    never.addEventListener("click", () => neverMatch(m.epic, m.label, c.key));
    li.append(el("div", { className: "dialog-actions" }, merge, create, later, never));
    return li;
  }

  function ambiguousCard(m) {
    const li = el("li", { className: "note" });
    li.append(el("strong", null, `${m.label}: ${m.candidates.length} Epics in Jira have this summary`), el("br"), m.note);
    m.candidates.forEach((c) => {
      const use = el("button", { type: "button", className: "ghost" }, `Use ${c.key}`);
      use.addEventListener("click", () => ask(`Use ${c.key} as ${m.label}?`,
        "It is recorded as this Epic. Nothing is written to Jira; fields that differ stay as they are in Jira.", () => decide("/api/epics/merge", m.epic, c.key), "Use it"));
      const never = el("button", { type: "button", className: "ghost" }, "Never match this one...");
      never.addEventListener("click", () => neverMatch(m.epic, m.label, c.key));
      li.append(el("p", null, evidenceLine(c)), el("div", { className: "dialog-actions" }, use, never));
    });
    return li;
  }

  function neverMatch(canonical, label, key) {
    ask(
      `Never match ${key} with ${label}?`,
      `This is permanent. ${key} will never again be offered as a match for ${label}, and the app has no way to undo it. ` +
        `If you only want to stop seeing ${label}, remove it from the Epics file instead: that is easier and cannot go wrong. ` +
        "Nothing is written to Jira.",
      async () => {
        const data = await api("/api/epics/decline", { epic: canonical, issue_key: key, confirm: true });
        showReconcileOutcome(data.ok ? data.result.message : data.error, data.ok && data.result.status === "declined");
        await refresh();
      },
      "Never match", true);
  }

  async function decide(url, canonical, key) {
    let data;
    try {
      data = await api(url, { epic: canonical, issue_key: key });
    } catch (err) {
      showReconcileOutcome("Could not reach the app. Is it still running?", false);
      return;
    }
    if (!data.ok) {
      showReconcileOutcome(data.error, false);
      return;
    }
    const r = data.result;
    const kept = Object.keys(r.policies || {});
    showReconcileOutcome(r.status === "adopted"
      ? `${r.label} is now ${r.jira_key}.` + (kept.length ? ` Left as they are in Jira: ${kept.join(", ")}.` : "")
      : r.message, r.status === "adopted");
    await refresh();
  }
  function showReconcileOutcome(text, ok) {
    const out = $("reconcileOutcome");
    out.className = "note" + (ok ? "" : " error");
    show(out, text);
  }

  $("adoptSelected").addEventListener("click", () => {
    const epics = Array.from($("sameList").querySelectorAll("input:checked")).map((b) => b.value);
    if (!epics.length) return;
    ask(`Register ${epics.length} Epic${epics.length === 1 ? "" : "s"} as already created?`,
      "Nothing is written to Jira. What Jira holds now becomes the starting point for later updates. Each is checked again first, " +
        "and one that no longer matches is skipped.", async () => {
        let data;
        try {
          data = await api("/api/epics/adopt", { epics });
        } catch (err) {
          showReconcileOutcome("Could not reach the app. Is it still running?", false);
          return;
        }
        if (!data.ok) {
          showReconcileOutcome(data.error, false);
          return;
        }
        const done = data.results.filter((r) => r.status === "adopted");
        const skipped = data.results.filter((r) => r.status === "refused");
        showReconcileOutcome(`Registered ${done.length}.` + (skipped.length ? " Skipped: " + skipped.map((r) => r.message).join(" ") : ""), skipped.length === 0);
        await refresh();
      }, "Register");
  });

  // ---- an Epic that is in Jira under another summary -----------------------------------
  function renderPicker() {
    const e = epicByCanonical(state.selected);
    const show_ = !!e && e.state === "not_pushed" && state.unregistered.length > 0;
    $("pickerBox").hidden = !show_;
    const picker = $("picker");
    picker.replaceChildren();
    state.unregistered.forEach((u) => picker.append(el("option", { value: u.key }, `${u.key}  ${u.summary}`)));
  }
  $("usePicked").addEventListener("click", () => {
    const e = epicByCanonical(state.selected);
    const key = $("picker").value;
    if (!e || !key) return;
    ask(`Use ${key} as ${e.proposed}?`,
      `${key} is recorded as this Epic even though its summary is different. Nothing is written to Jira; fields that differ stay as they are in Jira and are never overwritten by later updates.`,
      () => decide("/api/epics/merge", e.canonical, key), "Use it");
  });

  // ---- one Epic: the preview ----------------------------------------------------------
  async function prepare() {
    if (!state.selected) return;
    $("empty").hidden = true;
    $("detail").hidden = false;
    $("create").disabled = true;
    const e = epicByCanonical(state.selected);
    $("epicTitle").textContent = `${e.proposed}  ${e.summary}`;
    show($("state"), stateLabel(e));
    show($("gate"), "Checking with Jira...");
    renderPicker();
    let data;
    try {
      data = await api("/api/epics/prepare", { epic: state.selected });
    } catch (err) {
      show($("gate"), "Could not reach the app. Is it still running?");
      return;
    }
    if (!data.ok) {
      show($("gate"), "");
      error(data.error);
      return;
    }
    const prep = data.prep;
    state.prep = prep;
    $("gate").className = "note" + (data.gate.ok ? "" : " error");
    show($("gate"), data.gate.ok ? "The writer account can create Epics with every field this file uses." : "The writer account cannot create this Epic yet:");
    fill($("gateReasons"), data.gate.reasons);
    fill($("warnings"), [...prep.problems, ...prep.warnings]);

    const dupes = prep.duplicates;
    $("duplicates").hidden = dupes.length === 0;
    if (dupes.length) {
      $("duplicatesText").textContent = "An Epic with this summary already exists in Jira:";
      const list = $("duplicatesList");
      list.replaceChildren();
      dupes.forEach((d) => list.appendChild(el("li", null, link(d.key), `  ${d.summary}`)));
    }

    $("body").textContent = prep.body ? JSON.stringify(prep.body, null, 2) : "(nothing to send)";
    $("requestBox").hidden = !prep.body;
    const pending = prep.pending.map(labelFor);
    show($("pendingNote"), pending.length ? `These mentions stay as written until those Epics exist, then are updated: ${pending.join(", ")}.` : "");
    show($("fixupNote"), prep.fixups.length ? `Creating this Epic will also update: ${prep.fixups.map((f) => `${f.label} (${f.jira_key})`).join(", ")}.` : "");
    renderMap(prep.report);
    $("create").disabled = !(configured && prep.status === "ready" && data.gate.ok && dupes.length === 0);
  }
  function labelFor(canonical) {
    const e = epicByCanonical(canonical);
    if (e) return e.proposed;
    return `@@Epic-${String(canonical.split(":")[1]).padStart(2, "0")}@@`;
  }
  function renderMap(report) {
    const body = $("mapBody");
    body.replaceChildren();
    report.forEach((f) => {
      const cells = [f.yaml_key, `${f.name} (${f.jira_field})`, f.format, f.chars == null ? "" : f.chars.toLocaleString(), f.preview || ""];
      body.append(el("tr", null, ...cells.map((t, i) => el("td", { className: i === 3 ? "num" : "" }, t))));
    });
  }

  $("copy").addEventListener("click", async () => {
    const btn = $("copy");
    try {
      await navigator.clipboard.writeText($("body").textContent);
      btn.textContent = "Copied";
    } catch {
      btn.textContent = "Select and press Ctrl+C";
    }
    setTimeout(() => (btn.textContent = "Copy JSON"), 1600);
  });

  // ---- creating -----------------------------------------------------------------------
  function confirmCreate() {
    const e = epicByCanonical(state.selected);
    ask(`Create ${e.proposed}?`, `This adds one Epic to Jira project ${$("project").value}. The field check and the duplicate check are run again first. ` +
      "A failed create is never retried automatically.", () => create_(false), "Create");
  }
  $("create").addEventListener("click", confirmCreate);
  $("createNew").addEventListener("click", confirmCreate);
  $("createAnyway").addEventListener("click", () => {
    const e = epicByCanonical(state.selected);
    ask(`Create ${e.proposed} even though one exists?`, "Jira already has an Epic with this summary. This will create a second one.", () => create_(true), "Create another");
  });

  async function create_(allowDuplicate) {
    $("create").disabled = true;
    const out = $("outcome");
    out.hidden = true;
    $("fixups").replaceChildren();
    let data;
    try {
      data = await api("/api/epics/create", { epic: state.selected, allow_duplicate: allowDuplicate });
    } catch (err) {
      showOutcome(false, "Could not reach the app. Is it still running?");
      return;
    }
    if (!data.ok) {
      showOutcome(false, data.error);
      return;
    }
    const r = data.result;
    if (r.status === "created") {
      out.className = "outcome";
      out.replaceChildren(document.createTextNode("Created "), link(r.jira_key), document.createTextNode(` for ${r.label}.`));
      out.hidden = false;
      r.warnings.forEach((w) => $("fixups").appendChild(el("li", { className: "note" }, w)));
      renderFixups(r.fixups);
    } else if (r.status === "duplicate") {
      showOutcome(false, r.message);
    } else if (r.status === "failed") {
      showOutcome(false, r.message + (r.maybe_created ? " Jira may have created it anyway: check, then press Create again; the duplicate check will find it." : ""));
    } else {
      showOutcome(false, r.message || `Nothing was created (${r.status}).`);
    }
    await refresh();
  }
  function showOutcome(ok, message) {
    const out = $("outcome");
    out.className = "outcome" + (ok ? "" : " fail");
    out.textContent = message;
    out.hidden = false;
  }

  // ---- earlier Epics that were updated, or could not be -------------------------------
  function renderFixups(fixups) {
    const list = $("fixups");
    fixups.forEach((f) => {
      const li = el("li", { className: "note" + (f.status === "updated" || f.status === "nothing" ? "" : " error") });
      li.append(el("strong", null, `${f.label}${f.jira_key ? " (" + f.jira_key + ")" : ""}: `),
        document.createTextNode(f.status === "updated" ? `updated ${f.fields.join(", ")}.` + (f.message.includes("Left alone") ? f.message.slice(f.message.indexOf(" Left alone")) : "") : f.message));
      if (f.changes && f.changes.length) {
        const table = el("table", { className: "map" });
        table.append(el("thead", null, el("tr", null, ...["Field", "Last written", "In Jira now", "Would write"].map((t) => el("th", null, t)))));
        const body = el("tbody");
        f.changes.forEach((c) => body.append(el("tr", null, ...[c.field, c.recorded, c.in_jira_now, c.ours].map((t) => el("td", { className: "pre" }, t)))));
        table.append(body);
        li.append(table);
      }
      if (f.status === "gone") {
        const btn = el("button", { type: "button", className: "ghost" }, "Forget this mapping...");
        btn.addEventListener("click", () => ask(`Forget that ${f.label} is ${f.jira_key}?`,
          `${f.jira_key} is no longer in Jira. Forgetting changes only this app's database, never Jira: ${f.label} is treated as not created, so it can be created again. ` +
            "Its history is kept. Text that mentions it is queued to be updated when it exists again.",
          async () => {
            const res = await fetch("/api/forget", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ canonical: f.source, confirm: true }) });
            const data = await res.json();
            if (!data.ok) error(data.error);
            await refresh();
          }, "Forget"));
        li.append(btn);
      }
      if (f.status === "blocked" || f.status === "no_baseline") {
        const btn = el("button", { type: "button", className: "ghost" }, "Overwrite with ours");
        btn.addEventListener("click", () => ask(`Overwrite ${f.jira_key}?`,
          "This replaces what is in Jira for the fields shown with the text from the file. The person's edit stays in the history, but not in Jira.",
          () => update([f.source], true), "Overwrite"));
        li.append(btn);
      }
      list.appendChild(li);
    });
  }

  // ---- the waiting list ---------------------------------------------------------------
  function renderWaiting(waiting) {
    const list = $("waiting");
    list.replaceChildren();
    const any = waiting.length > 0;
    $("waitingHead").hidden = !any;
    $("waitingHint").hidden = !any;
    waiting.forEach((w) => {
      const targets = w.targets.map((t) => `${t.label}${t.exists ? " (exists now: ready to update)" : ""}`).join(", ");
      list.appendChild(el("li", null, link(w.jira_key), `  ${w.label}: waiting on ${targets}`));
    });
    $("retry").hidden = !waiting.some((w) => w.targets.some((t) => t.exists));
  }
  async function update(sources, force) {
    show($("waitingOutcome"), "");
    let data;
    try {
      data = await api("/api/epics/update", { sources, force: !!force });
    } catch (err) {
      showOutcome(false, "Could not reach the app. Is it still running?");
      return;
    }
    if (!data.ok) {
      showOutcome(false, data.error);
      return;
    }
    $("fixups").replaceChildren();
    renderFixups(data.fixups);
    $("outcome").hidden = true;
    await refresh();
  }
  $("retry").addEventListener("click", () => update(null, false));

  if (!configured) {
    fileInput.disabled = true;
    error("Fix the setting shown below the form, then reload this page.");
  }
})();
