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
    row.append(detail, run);
    box.append(row);
  }
  status(data.total + " job(s) in the durable ledger.");
}
el("refresh").onclick = () => load().catch(error => status(error.message, true));
load().catch(error => status(error.message, true));
