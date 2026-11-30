# Operations scripts

open_brain.py resolves configuration, starts the service, waits for readiness,
and reads the private owner credential before opening a token fragment URL. Do not print or commit the configured token.
watch_inbox.py supervises the bundled ingest CLI. It owns input movement,
retry metadata and collision-safe archives; parsing, embedding and database writes
remain the ingest component's responsibility. Source, private dotenv and durable
inbox locations are independently configurable. This script uses stdlib and python-dotenv.

setup_append_role.py is an owner-run provisioning command. Stop Bifröst before
rerunning it, since it rotates the private worker database password. It refuses
unowned existing roles and inherited destructive privileges. It never migrates or
changes knowledge rows. Credentials are written outside Git with mode 0600.

The watcher delegates child cancellation/bounded output to inbox_child.py and
atomic last-good metadata/single-owner locking to inbox_state.py. Configurable
limits live in inbox.defaults.json, overridden with INGEST_WATCH_* variables.
Malformed inputs stay blocked until changed; dependency/configuration failures
back off the whole inbox. Per-URL completion survives interruption. Health and
trusted parser progress live in private hidden inbox JSON files.

inventory.py is the read-only installation inventory (roadmap slice S-001).
It emits a JSON inventory of the actual installed Second Brain — repository
checkouts, service units, configuration presence (never values, apart from
whitelisted model/port identities), knowledge-database counts, graph-cache
baselines, watchers/collectors, filesystems and hardware. It writes nothing:
git runs with GIT_OPTIONAL_LOCKS=0 and the database session is opened
read-only. Run it with `uv run --frozen python scripts/inventory.py`.
