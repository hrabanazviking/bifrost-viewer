(function () {
  "use strict";
  var token = localStorage.getItem("bifrost_token") || "";
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>\"]/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]; }); }
  function get(path) {
    return fetch(path, { headers: token ? { "Authorization": "Bearer " + token } : {} })
      .then(function (r) { if (!r.ok) throw new Error(path + " -> " + r.status); return r.json(); });
  }
  function render(d) {
    document.getElementById("status").textContent =
      d.counts.projects + " projects · " + d.active.length + " active (max " + d.max_active + ") · " +
      d.counts.tasks + " tasks · " + d.counts.ideas + " backlog ideas";
    document.getElementById("summary").innerHTML =
      Object.keys(d.by_status).map(function (s) {
        return "<span>" + esc(s) + ": " + d.by_status[s] + "</span>";
      }).join(" · ");
    document.getElementById("projects").innerHTML = d.projects.length
      ? "<ul>" + d.projects.map(function (p) {
          return "<li><strong>" + esc(p.name) + "</strong> — " + esc(p.status) +
            " (changed " + esc(p.status_changed_at) + ", source of truth: " +
            esc(p.source_of_truth || "registry") + ")</li>";
        }).join("") + "</ul>"
      : "<p>No projects registered yet.</p>";
    document.getElementById("decisions").innerHTML = d.decisions_needed.length
      ? "<ul>" + d.decisions_needed.map(function (p) {
          return "<li>" + esc(p.name) + " is blocked</li>"; }).join("") + "</ul>"
      : "<p>Nothing needs you right now.</p>";
    document.getElementById("ideas").innerHTML = d.ideas.length
      ? "<ul>" + d.ideas.map(function (i) {
          return "<li>" + esc(i.title) + " — " + esc(i.status) + "</li>"; }).join("") + "</ul>"
      : "<p>The vault is empty.</p>";
    document.getElementById("events").textContent = d.recent_events.map(function (e) {
      return e.timestamp + " " + e.entity_kind + " " + (e.actor || "?") + " via " + (e.source || "?") +
        (e.provisional ? " (provisional)" : "");
    }).join("\n");
  }
  get("/api/longhouse").then(render).catch(function (e) {
    document.getElementById("status").textContent = "Could not load the Longhouse: " + e.message;
  });
})();
