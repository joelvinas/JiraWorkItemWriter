(() => {
  const $ = (id) => document.getElementById(id);

  function draw(ul, checks) {
    ul.replaceChildren();
    checks.forEach((c) => {
      const li = document.createElement("li");
      li.className = "check-row " + c.status;
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.textContent = c.status;
      const title = document.createElement("strong");
      title.textContent = c.title + ": ";
      li.append(badge, " ", title, document.createTextNode(c.message));
      ul.appendChild(li);
    });
  }

  function failed(ul, message) {
    draw(ul, [{ status: "fail", title: "Could not run", message }]);
  }

  async function run(url, ul) {
    ul.replaceChildren();
    try {
      const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      const data = await res.json();
      draw(ul, data.checks || [{ status: "fail", title: "Could not run", message: data.error || "Something went wrong." }]);
    } catch (err) {
      failed(ul, "Could not reach the app. Is it still running?");
    }
  }

  async function runAll() {
    $("rerun").disabled = true;
    $("state").textContent = "Checking...";
    await Promise.all([run("/api/selfcheck/installation", $("installation")), run("/api/selfcheck/writer", $("writer"))]);
    $("state").textContent = "Checked at " + new Date().toLocaleTimeString() + ".";
    $("rerun").disabled = false;
  }

  $("rerun").addEventListener("click", runAll);
  $("runAdmin").addEventListener("click", async () => {
    $("runAdmin").disabled = true;
    await run("/api/selfcheck/admin", $("admin"));
    $("runAdmin").disabled = document.body.dataset.admin !== "true";
  });
  runAll();
})();
