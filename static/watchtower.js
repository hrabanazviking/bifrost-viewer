"use strict";
let token = new URLSearchParams(location.hash.slice(1)).get("token") || "";
history.replaceState(null, "", location.pathname);
const el = id => document.getElementById(id);
function status(message, error = false) { el("status").textContent = message; el("status").classList.toggle("error", error); }
async function api(path, body) {
  const headers = {"Content-Type": "application/json"};
  if (token) headers.Authorization = "Bearer " + token;
  const result = await fetch(path, {method: body === undefined ? "GET" : "POST", headers,
    body: body === undefined ? undefined : JSON.stringify(body)});
  const data = await result.json();
  if (!result.ok) throw new Error(data.error || data.detail || "Request failed");
  return data;
}
function scanText(s) {
  const last = s.last_scan;
  if (!last) return s.id + " · " + s.kind + " · never scanned · next: " + (s.next_scan_at || "unscheduled");
  const c = last.counts;
  return s.id + " · " + s.kind + (s.paused ? " · paused" : "") + (s.enabled ? "" : " · disabled") +
    (s.running ? " · SCANNING NOW" : "") +
    " · last: " + (last.finished_at || last.started_at) + " (" + last.status + ")" +
    " · next: " + (s.next_scan_at || "unscheduled") +
    " · attempted " + last.attempted + " · succeeded " + last.succeeded + " · failed " + last.failed +
    " · new " + c.new + " · updated " + c.updated + " · unchanged " + c.unchanged + " · duplicate " + c.duplicate +
    " · pending checked-only " + s.pending_processing.checked_only +
    " · imported-pending-graph " + s.pending_processing.imported_pending_graph +
    " · graph-complete " + s.pending_processing.graph_complete;
}
async function load() {
  const data = await api("/api/watchtower");
  const p = data.pending_processing;
  el("totals").textContent = data.totals.source_count + " source(s) · pending parse (checked-only) " + p.checked_only +
    " · pending embed/graph (imported) " + p.imported_pending_graph + " · graph-complete " + p.graph_complete;
  el("quiet-state").textContent = data.quiet && data.quiet.active ? "Quiet mode ACTIVE — scans refused." : "Quiet mode off.";
  const rl = el("retry-list"); rl.replaceChildren();
  if (data.retry.length) {
    const h = document.createElement("h2"); h.textContent = "Retry causes"; rl.append(h);
    for (const r of data.retry) {
      const row = document.createElement("div");
      row.textContent = r.source_id + " · " + r.status + " · failed " + r.failed + " · cause: " + (r.cause || r.error || "");
      rl.append(row);
    }
  }
  const box = el("sources"); box.replaceChildren();
  if (!data.sources.length) { box.textContent = "No sources registered yet."; }
  for (const s of data.sources) {
    const row = document.createElement("div");
    const label = document.createElement("span"); label.textContent = scanText(s);
    row.append(label);
    const mk = (text, path, after) => { const b = document.createElement("button"); b.textContent = text;
      b.onclick = async () => { b.disabled = true;
        try { const r = await api(path, after === "get" ? undefined : {}); if (after !== "load") el("detail").textContent = JSON.stringify(r, null, 2); status(text + " — " + s.id); await load(); }
        catch (error) { status(error.message, true); } finally { b.disabled = false; } };
      return b; };
    row.append(
      mk("Inspect Changes", "/api/watchtower/sources/" + encodeURIComponent(s.id) + "/changes", "show"),
      mk("Run One Source Now", "/api/watchtower/sources/" + encodeURIComponent(s.id) + "/scan", "load"),
      mk("Temporarily Disable", "/api/watchtower/sources/" + encodeURIComponent(s.id) + "/pause", "load"),
      mk("Resume", "/api/watchtower/sources/" + encodeURIComponent(s.id) + "/resume", "load"),
      mk("Log", "/api/watchtower/sources/" + encodeURIComponent(s.id) + "/log", "get"));
    box.append(row);
  }
  status(data.totals.source_count + " source(s) in the Watchtower.");
}
el("refresh").onclick = () => load().catch(error => status(error.message, true));
el("run-all").onclick = async () => { try { const r = await api("/api/watchtower/scan-all", {}); status("Run All started: " + (r.started || []).join(", ")); await load(); } catch (error) { status(error.message, true); } };
el("retry").onclick = async () => { try { const r = await api("/api/watchtower/retry", {}); status("Retry started: " + (r.started || []).join(", ")); await load(); } catch (error) { status(error.message, true); } };
load().catch(error => status(error.message, true));
setInterval(() => load().catch(() => {}), 5000);
