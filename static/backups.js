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
  const data = await api("/api/backups");
  const box = el("vaults"); box.replaceChildren();
  if (!data.vaults.length) { box.textContent = "No vaults yet under " + data.root + "."; }
  for (const vault of data.vaults) {
    const row = document.createElement("div");
    const label = document.createElement("span");
    label.textContent = vault.name + " · " + (vault.created_at || "") +
      " · documents " + vault.documents + " · chunks " + vault.chunks +
      (vault.rehearsal ? " · rehearsal " + (vault.rehearsal.ok ? "PASSED" : "FAILED") : " · no rehearsal yet");
    row.append(label);
    const verify = document.createElement("button"); verify.textContent = "Verify";
    verify.onclick = async () => { verify.disabled = true;
      try { el("detail").textContent = JSON.stringify(await api("/api/backups/" + encodeURIComponent(vault.name) + "/verify", {}), null, 2); }
      catch (error) { status(error.message, true); } finally { verify.disabled = false; } };
    const preview = document.createElement("button"); preview.textContent = "Restore preview";
    preview.onclick = async () => { preview.disabled = true;
      try { el("detail").textContent = JSON.stringify(await api("/api/backups/" + encodeURIComponent(vault.name) + "/restore-preview"), null, 2); }
      catch (error) { status(error.message, true); } finally { preview.disabled = false; } };
    row.append(verify, preview);
    box.append(row);
  }
  const job = await api("/api/backups/status");
  el("job").textContent = "Backup job: " + job.stage + (job.vault ? " · " + job.vault : "") + (job.error ? " · " + job.error : "");
  status("Vault root: " + data.root);
}
el("refresh").onclick = () => load().catch(error => status(error.message, true));
el("create").onclick = async () => { el("create").disabled = true;
  try { const r = await api("/api/backups", {}); status(r.started ? "Backup started — refresh to watch it." : ("Not started: " + (r.reason || r.stage))); await load(); }
  catch (error) { status(error.message, true); } finally { el("create").disabled = false; } };
load().catch(error => status(error.message, true));
