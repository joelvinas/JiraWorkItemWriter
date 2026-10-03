(() => {
  const $ = (id) => document.getElementById(id);
  const configured = document.body.dataset.configured === "true";
  const mark = (v) => (v === true ? "yes" : v === false ? "NO" : "?");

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

  function cell(tr, text) {
    const td = document.createElement("td");
    td.textContent = text;
    tr.appendChild(td);
  }

  function clear() {
    show($("error"), "");
    show($("summary"), "");
    listInto($("problems"), []);
    listInto($("notes"), []);
    show($("denied"), "");
    $("results").replaceChildren();
  }

  function render(result, cacheWritten) {
    show(
      $("summary"),
      result.ok
        ? "All checks passed." + (cacheWritten ? " field_ids.json was refreshed." : "")
        : "Some checks failed. field_ids.json was not changed; the full report was saved."
    );
    $("summary").className = "note" + (result.ok ? "" : " error");
    listInto($("problems"), result.problems || []);
    listInto($("notes"), result.warnings || []);
    const denied = result.denied || [];
    show(
      $("denied"),
      denied.length
        ? "Calls Jira refused (the writer cannot read these, so those checks show ?): " +
            denied.map((d) => d.call).join("; ")
        : ""
    );

    const root = $("results");
    Object.entries(result.projects || {}).forEach(([pkey, project]) => {
      Object.entries(project.issue_types).forEach(([issueType, entry]) => {
        const h = document.createElement("h2");
        h.className = "section";
        h.textContent = `${pkey} / ${issueType}  (parent field on create: ${mark(entry.parent_available)})`;
        root.appendChild(h);

        const wrap = document.createElement("div");
        wrap.className = "map-wrap";
        const table = document.createElement("table");
        table.className = "map";
        const head = document.createElement("tr");
        ["Field", "Jira id", "Status", "Create-ready", "Context", "Screens c/e/v"].forEach((t) => {
          const th = document.createElement("th");
          th.scope = "col";
          th.textContent = t;
          head.appendChild(th);
        });
        const thead = document.createElement("thead");
        thead.appendChild(head);
        table.appendChild(thead);
        const body = document.createElement("tbody");
        Object.entries(entry.fields).forEach(([name, f]) => {
          const tr = document.createElement("tr");
          const s = f.screens || {};
          cell(tr, name);
          cell(tr, f.id || "");
          cell(tr, f.status);
          cell(tr, f.id ? mark(f.creatable) : "");
          cell(tr, f.id ? mark(f.context) : "");
          cell(tr, f.id ? `${mark(s.create)}/${mark(s.edit)}/${mark(s.view)}` : "");
          body.appendChild(tr);
        });
        table.appendChild(body);
        wrap.appendChild(table);
        root.appendChild(wrap);

        if (entry.other_required_on_create && entry.other_required_on_create.length) {
          const p = document.createElement("p");
          p.className = "note";
          p.textContent = "Other required fields the writer must supply: " + entry.other_required_on_create.join(", ");
          root.appendChild(p);
        }
      });
    });
  }

  async function check() {
    const button = $("recheck");
    button.disabled = true;
    clear();
    $("state").textContent = "Asking Jira...";
    try {
      const res = await fetch("/api/fields/check", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const data = await res.json();
      if (!data.ok) {
        show($("error"), data.error || "Something went wrong.");
        $("state").textContent = "The check did not complete.";
        return;
      }
      render(data.result, data.cache_written);
      $("state").textContent = "Checked with Jira at " + new Date().toLocaleTimeString() + ".";
    } catch (err) {
      show($("error"), "Could not reach the app. Is it still running?");
      $("state").textContent = "";
    } finally {
      button.disabled = !configured;
    }
  }

  $("recheck").addEventListener("click", check);
  if (configured) {
    check();
  } else {
    $("recheck").disabled = true;
    $("state").textContent = "Fix the setting above, then reload this page.";
  }
})();
