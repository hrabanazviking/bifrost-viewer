# H9 — Crash-loop guard + dead-token loud failure (record)

Baseline (Phase A): `docs/hardening/baseline_robustness.md` §(a)/(d)-R5 +
`docs/hardening/BASELINE.md` operations-truth — both long-running user
services carried `StartLimitIntervalSec=0` + `Restart=on-failure`
(unbounded crash respawn, the systemd twin of the 0021 loop), and the
.env `VIEWER_TOKEN` is a legacy key whose grace expired ~59 days before
Phase A, failing silently with 401s for any tooling that trusts it.

## 1. Crash-loop guard — unit changes (repo + live)

Values chosen: `StartLimitIntervalSec=300` + `StartLimitBurst=5`, in the
`[Unit]` section of both units (StartLimit* only takes effect there on
systemd ≥ 230). Justification: with `RestartSec=5`, a hard crash loop
now stops after 5 starts in 5 minutes and the unit stays down LOUDLY
(failed state, visible in `systemctl --user status`) instead of
spinning forever; a service that crashes only occasionally (fewer than
5 starts per 5 min) still self-heals via `Restart=on-failure`.

Before (identical in repo `systemd/` and live `~/.config/systemd/user/`):

    [Unit]
    After=network.target
    StartLimitIntervalSec=0

After (both units, repo and live):

    [Unit]
    After=network.target
    StartLimitIntervalSec=300
    StartLimitBurst=5

Drift check before the change: `diff` of repo vs live copies — SAME for
both units (no drift found). After the change: diff again — repo and
live match (`BIFROST-MATCH`, `WATCHER-MATCH`).

Verify: `systemd-analyze verify` on both repo copies and both live
files — exit 0, no diagnostics for these units (the only output was
unrelated `CPUAccounting=` deprecation notices for system
`xfs_scrub` units).

Live application: plain file edits to the live unit files +
`systemctl --user daemon-reload` (exit 0). NEITHER service was
restarted — the guard takes effect for future starts; daemon-reload
alone changes no running process. Post-checks (same session):

    systemctl --user is-active bifrost.service ingest-watcher.service
    -> active / active
    systemctl --user show ... -p StartLimitIntervalUSec -p StartLimitBurst
    -> bifrost: 5min / 5 ; ingest-watcher: 5min / 5
    curl http://127.0.0.1:8731/api/health -> HTTP 401
    (401 = viewer answering, token required — expected unauthenticated)

## 2. Dead-token loud failure — warning design

- `security/store.py`: new `SecurityStore.is_expired_legacy_token(token)`
  — True only when the token's hash matches the store's `legacy` key row
  and its `expires` is in the past. Owner/AI/unknown/empty tokens are
  never classified as legacy-expired (False ≠ "valid").
- `viewer.py`: new `warn_if_env_token_legacy_expired(store=None,
  token=None)`, called once from the FastAPI `lifespan` startup. When
  the env token classifies as legacy-expired it logs at WARNING:

      VIEWER_TOKEN in env is a legacy key past its grace period; live
      auth uses the security store launcher_token — tooling must not
      rely on the env token

  No token value is ever logged; classification errors are caught and
  logged as a generic warning so the check can never break startup.
  NO auth behaviour changes: `authenticate()` is untouched.

## 3. Tests

`tests/test_hardening_h9.py` (6 tests, real SecurityStore in tmp_path,
legacy expiry forced via `UPDATE keys SET expires=0.1 WHERE id='legacy'`,
the existing test_security.py pattern):

- warning fires for an expired-legacy env token, names the grace period
  + launcher_token, and never contains the token value;
- no warning for a still-valid legacy token;
- no warning for the owner (launcher) token;
- no warning when the env token is absent/empty;
- store classification unit checks (valid/owner/unknown/empty/expired);
- auth behaviour unchanged: valid legacy authenticates, expired legacy
  still raises AccessError, owner scopes unchanged.

Results: H9 + test_security.py — 42 passed. Full repo suite:
**476 passed, 7 skipped** (`uv run --frozen python -m pytest tests/ -q`).

Note: the warning goes live at bifrost.service's next natural restart
(the service was deliberately NOT restarted by this slice).
