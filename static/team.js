(() => {
  const $ = (id) => document.getElementById(id);
  const mark = (v) => (v === true ? "yes" : v === false ? "NO" : "?");
  const TYPE = { textfield: "Short text", textarea: "Paragraph" };

  function render(projects) {
    const root = $("teamProjects");
    root.replaceChildren();
    $("teamBox").hidden = projects.length === 0;
    $("teamRead").hidden = projects.length === 0;
    projects.forEach((p) => {
      const h = document.createElement("h3");
      h.textContent = `${p.project}: ` + (p.ok ? "every field is create-ready" : "not ready yet");
      root.appendChild(h);
      const wrap = document.createElement("div");
      wrap.className = "map-wrap";
      const table = document.createElement("table");
      table.className = "map";
      const head = document.createElement("tr");
      ["Issue type", "Field", "Type", "Create-ready"].forEach((t) => {
        const th = document.createElement("th");
        th.scope = "col";
        th.textContent = t;
        head.appendChild(th);
      });
      const thead = document.createElement("thead");
      thead.appendChild(head);
      table.appendChild(thead);
      const body = document.createElement("tbody");
      p.issue_types.forEach((t) =>
        t.fields.forEach((f) => {
          const tr = document.createElement("tr");
          [t.issue_type, f.name, TYPE[f.type] || f.type, mark(f.ready)].forEach((text) => {
            const td = document.createElement("td");
            td.textContent = text;
            tr.appendChild(td);
          });
          body.appendChild(tr);
        })
      );
      table.appendChild(body);
      wrap.appendChild(table);
      root.appendChild(wrap);
      if (p.problems.length) {
        const ul = document.createElement("ul");
        ul.className = "warnings";
        p.problems.forEach((m) => {
          const li = document.createElement("li");
          li.textContent = m;
          ul.appendChild(li);
        });
        root.appendChild(ul);
      }
    });
  }

  async function read() {
    $("teamState").textContent = "Asking Jira...";
    try {
      const res = await fetch("/api/setup/team-managed", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      const data = await res.json();
      if (!data.ok) {
        $("teamBox").hidden = false;
        $("teamState").textContent = data.error || "Something went wrong.";
        return;
      }
      render(data.projects);
      $("teamState").textContent = data.projects.length ? "Checked with Jira at " + new Date().toLocaleTimeString() + "." : "";
    } catch (err) {
      $("teamState").textContent = "Could not reach the app. Is it still running?";
    }
  }

  $("teamRead").addEventListener("click", read);
  read();
})();
