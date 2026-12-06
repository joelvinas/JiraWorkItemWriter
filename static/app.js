(() => {
  const $ = (id) => document.getElementById(id);
  const baseUrl = document.body.dataset.baseUrl || "";
  const configured = document.body.dataset.configured === "true";

  const state = { yamlText: "", issueKey: "", keyWasAutofilled: false };

  const drop = $("drop");
  const fileInput = $("file");
  const generateBtn = $("generate");
  const sendBtn = $("send");

  if (!configured) {
    sendBtn.disabled = true;
    sendBtn.title = "Add your Jira settings to .env.writer first";
  }

  // ---- file handling ----------------------------------------------------
  function loadFile(file) {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      state.yamlText = String(reader.result || "");
      $("dropTitle").textContent = file.name;
      $("dropSub").textContent = `${(file.size / 1024).toFixed(1)} KB, click to choose another`;
      drop.classList.add("has-file");

      const match = file.name.match(/^([A-Za-z][A-Za-z0-9]*-\d+)/);
      const keyInput = $("issueKey");
      if (match && (!keyInput.value || state.keyWasAutofilled)) {
        keyInput.value = match[1].toUpperCase();
        state.keyWasAutofilled = true;
      }
      generateBtn.disabled = false;
      hideError();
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
  ["dragenter", "dragover"].forEach((t) =>
    drop.addEventListener(t, (e) => {
      e.preventDefault();
      drop.classList.add("over");
    })
  );
  ["dragleave", "drop"].forEach((t) =>
    drop.addEventListener(t, (e) => {
      e.preventDefault();
      drop.classList.remove("over");
    })
  );
  drop.addEventListener("drop", (e) => loadFile(e.dataTransfer.files[0]));
  $("issueKey").addEventListener("input", () => (state.keyWasAutofilled = false));

  // ---- helpers ----------------------------------------------------------
  function showError(msg) {
    const el = $("error");
    el.textContent = msg;
    el.hidden = false;
  }
  function hideError() {
    $("error").hidden = true;
  }
  async function postJson(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    return res.json();
  }

  // ---- generate ---------------------------------------------------------
  generateBtn.addEventListener("click", async () => {
    hideError();
    generateBtn.disabled = true;
    try {
      const data = await postJson("/api/generate", {
        yaml_text: state.yamlText,
        issue_key: $("issueKey").value,
      });
      if (!data.ok) {
        showError(data.error || "Something went wrong.");
        return;
      }
      render(data);
    } catch (err) {
      showError("Could not reach the app. Is it still running?");
    } finally {
      generateBtn.disabled = false;
    }
  });

  function render(data) {
    state.issueKey = data.issue_key;
    $("empty").hidden = true;
    $("result").hidden = false;
    $("endpoint").textContent = (baseUrl || "") + data.endpoint;
    $("json").value = JSON.stringify(data.payload, null, 2);
    $("outcome").hidden = true;
    $("outcomeDetail").hidden = true;

    const warnings = $("warnings");
    warnings.replaceChildren();
    data.warnings.forEach((w) => {
      const li = document.createElement("li");
      li.textContent = w;
      warnings.appendChild(li);
    });
    warnings.hidden = data.warnings.length === 0;

    const deps = $("depsNote");
    deps.textContent = data.dependencies_ignored
      ? `This file has ${data.dependencies_ignored} dependenc${data.dependencies_ignored === 1 ? "y" : "ies"}. They are ignored in Edit mode: links are created in Create mode, once both Stories exist.`
      : "";
    deps.hidden = !data.dependencies_ignored;

    const body = $("mapBody");
    body.replaceChildren();
    data.fields.forEach((f) => {
      const tr = document.createElement("tr");
      [f.yaml_key, `${f.name} (${f.jira_field})`, f.format, f.chars == null ? "" : f.chars.toLocaleString(), f.preview || ""].forEach((text, i) => {
        const td = document.createElement("td");
        td.textContent = text;
        if (i === 3) td.className = "num";
        tr.appendChild(td);
      });
      body.appendChild(tr);
    });
  }

  // ---- copy -------------------------------------------------------------
  $("copy").addEventListener("click", async () => {
    const btn = $("copy");
    try {
      await navigator.clipboard.writeText($("json").value);
      btn.textContent = "Copied";
    } catch {
      $("json").select();
      btn.textContent = "Press Ctrl+C";
    }
    setTimeout(() => (btn.textContent = "Copy JSON"), 1600);
  });

  // ---- send -------------------------------------------------------------
  function parsedBody() {
    try {
      return JSON.parse($("json").value);
    } catch (err) {
      return null;
    }
  }

  function showOutcome(ok, message, detail, link) {
    const out = $("outcome");
    out.className = "outcome" + (ok ? "" : " fail");
    out.replaceChildren(document.createTextNode(message));
    if (link) {
      out.appendChild(document.createTextNode(" "));
      const a = document.createElement("a");
      a.href = link;
      a.target = "_blank";
      a.rel = "noopener";
      a.textContent = `Open ${state.issueKey}`;
      out.appendChild(a);
    }
    out.hidden = false;
    const pre = $("outcomeDetail");
    if (detail) {
      pre.textContent = typeof detail === "string" ? detail : JSON.stringify(detail, null, 2);
      pre.hidden = false;
    } else {
      pre.hidden = true;
    }
  }

  sendBtn.addEventListener("click", () => {
    const body = parsedBody();
    if (!body) {
      showOutcome(false, "The request body is not valid JSON. Fix it before sending.");
      return;
    }
    const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
    const parts = [];
    const fieldCount = Object.keys(body.fields || {}).length;
    if (fieldCount) parts.push(plural(fieldCount, "field"));
    Object.entries(body.update || {}).forEach(([name, list]) => {
      const n = Array.isArray(list) ? list.length : 1;
      parts.push(name === "issuelinks" ? plural(n, "issue link") : `${name} (${n})`);
    });
    $("confirmText").textContent =
      `PUT ${$("endpoint").textContent} will write ${parts.join(" and ") || "nothing"} on ${state.issueKey}. ` +
      "Fields replace whatever Jira holds for them now.";
    $("confirm").showModal();
  });

  $("confirm").addEventListener("close", async () => {
    if ($("confirm").returnValue !== "ok") return;
    const body = parsedBody();
    if (!body) return;
    sendBtn.disabled = true;
    try {
      const data = await postJson("/api/send", { issue_key: state.issueKey, payload: body });
      if (data.ok) {
        showOutcome(true, `Jira accepted the update (${data.status}).`, null, data.browse_url);
      } else if (data.status) {
        showOutcome(false, `Jira answered ${data.status} ${data.reason || ""}`.trim() + (data.note ? `. ${data.note}` : ""), data.detail);
      } else {
        showOutcome(false, data.error || "The update was not sent.");
      }
    } catch (err) {
      showOutcome(false, "Could not reach the app. Is it still running?");
    } finally {
      sendBtn.disabled = !configured;
      $("confirm").returnValue = "";
    }
  });
})();
