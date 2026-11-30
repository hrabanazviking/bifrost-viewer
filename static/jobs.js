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
async function load() {
  const data = await api("/api/jobs?limit=50");
  const box = el("jobs"); box.replaceChildren();
  if (!data.jobs.length) { box.textContent = "No jobs yet."; }
  for (const job of data.jobs) {
    const row = document.createElement("div");
    const label = document.createElement("span");
    label.textContent = job.job_id + " · " + job.state + " · lane " + job.lane +
      " · progress " + job.progress.completed + "/" + job.progress.total +
      " · checkpoint " + job.checkpoint.last_good_checkpoint;
    row.append(label);
    const detail = document.createElement("button"); detail.textContent = "Events";
    detail.onclick = async () => { detail.disabled = true;
      try { el("detail").textContent = JSON.stringify(await api("/api/jobs/" + encodeURIComponent(job.job_id) + "/events"), null, 2); }
      catch (error) { status(error.message, true); } finally { detail.disabled = false; } };
    const run = document.createElement("button"); run.textContent = "Run / resume";
    run.onclick = async () => { run.disabled = true;
      try { await api("/api/jobs/" + encodeURIComponent(job.job_id) + "/run", {}); status("Run started for " + job.job_id); }
      catch (error) { status(error.message, true); } finally { run.disabled = false; } };
    const pause = document.createElement("button"); pause.textContent = "Pause now";
    pause.onclick = async () => { pause.disabled = true;
      try { const r = await api("/api/jobs/" + encodeURIComponent(job.job_id) + "/pause", {mode: "now"}); status("Paused " + job.job_id + " (state " + r.state + ")"); await load(); }
      catch (error) { status(error.message, true); } finally { pause.disabled = false; } };
    const resume = document.createElement("button"); resume.textContent = "Resume";
    resume.onclick = async () => { resume.disabled = true;
      try { await api("/api/jobs/" + encodeURIComponent(job.job_id) + "/resume", {}); status("Resume started for " + job.job_id); }
      catch (error) { status(error.message, true); } finally { resume.disabled = false; } };
    row.append(detail, run, pause, resume);
    box.append(row);
  }
  status(data.total + " job(s) in the durable ledger.");
}
async function loadQuiet() {
  const q = await api("/api/quiet");
  el("quiet-state").textContent = q.active ? "QUIET ACTIVE — heavy jobs are refused/queued; search and reads stay available. Resume: " + q.resume_mode : (q.enabled ? "Quiet enabled but outside its window." : "Quiet mode off.");
}
el("quiet-on").onclick = () => api("/api/quiet", {enabled: true, resume_mode: "manual"}).then(loadQuiet).catch(error => status(error.message, true));
el("quiet-off").onclick = () => api("/api/quiet", {enabled: false}).then(loadQuiet).catch(error => status(error.message, true));
loadQuiet().catch(error => status(error.message, true));
el("refresh").onclick = () => load().catch(error => status(error.message, true));
load().catch(error => status(error.message, true));
