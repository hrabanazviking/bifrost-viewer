"""Background batch: extract entities + relations from every chunk with llama.

Resumable — skips chunks already done or quarantined in
kg_extraction_progress; chunks that failed transiently are retried
up to MAX_ATTEMPTS rounds, then quarantined (visible, never silent).

Hardening H4: model replies are parsed strictly (fence-strip, then
json.loads on the whole reply — no regex {...} extraction) and
validated against KG_SCHEMA (entity/relation kind allow-lists +
relation endpoints must reference entities in the same payload)
before anything is stored. A failed chunk gets ONE re-ask carrying
the validation error; persistent failures are quarantined with a
durable record in kg_extraction_quarantine.

Run with: uv run kg_extract.py [--limit N] [--workers W]
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx
import psycopg
import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, BarColumn, TimeRemainingColumn, TextColumn

PROJECT = Path(__file__).parent.resolve()
load_dotenv(PROJECT / ".env")

DB_URL = os.environ["VIEWER_DB_URL"]
OLLAMA_URL = os.environ["VIEWER_OLLAMA_URL"]
CHAT_MODEL = os.environ["VIEWER_CHAT_MODEL"]

console = Console()
app = typer.Typer(no_args_is_help=False, add_completion=False)


SYSTEM = (
    "You extract a small knowledge graph from a single text excerpt.\n"
    "Return STRICT JSON only, no preamble, no code fences. Schema:\n"
    '{"entities": [{"name": str, "kind": str}], '
    '"relations": [{"subject": str, "predicate": str, "object": str}]}\n'
    "Kinds: person, place, deity, artifact, concept, event, group, work, other.\n"
    "Predicates: short verbs/phrases (lowercase, snake_case if multi-word). "
    "Examples: wields, son_of, located_in, member_of, killed, created, ruled, "
    "associated_with, part_of. Use 0-8 entities and 0-8 relations per excerpt. "
    "Use Title Case names. Skip pronouns and generic phrases. Subject and object "
    "of every relation MUST appear in entities."
)

# Allow-lists adopted from the SYSTEM prompt above (H4): the entity
# kinds it names, and its example predicates as the relation-kind
# allow-list. Anything outside these is rejected before storage.
ENTITY_KINDS = frozenset({
    "person", "place", "deity", "artifact", "concept", "event",
    "group", "work", "other",
})
RELATION_PREDICATES = frozenset({
    "wields", "son_of", "located_in", "member_of", "killed",
    "created", "ruled", "associated_with", "part_of",
})

# Bounded retry: one processing round = first attempt + one re-ask.
# A chunk is quarantined once its failed rounds reach MAX_ATTEMPTS.
MAX_ATTEMPTS = 3


def _load_validate_schema():
    """Reuse the S-008 validator from scripts/providers.py (the house
    pattern: validate_schema :230 / parse_structured :263), loaded by
    file location the same way tests/test_providers.py loads it."""
    try:
        spec = importlib.util.spec_from_file_location(
            "providers", PROJECT / "scripts" / "providers.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.validate_schema
    except Exception:
        return None


def _validate_schema_local(instance, schema, path="$"):
    """Fallback: the same schema subset as providers.validate_schema
    (type / enum / required / properties / items), used only if
    scripts/providers.py cannot be loaded."""
    checks = {
        "object": lambda v: isinstance(v, dict),
        "array": lambda v: isinstance(v, list),
        "string": lambda v: isinstance(v, str),
        "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "boolean": lambda v: isinstance(v, bool),
        "null": lambda v: v is None,
    }
    errors = []
    if not isinstance(schema, dict):
        return [f"{path}: schema is not an object"]
    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: {instance!r} not in enum {schema['enum']!r}")
    declared = schema.get("type")
    if declared is not None:
        types = declared if isinstance(declared, list) else [declared]
        if not any(checks.get(t, lambda v: False)(instance) for t in types):
            errors.append(
                f"{path}: expected type {declared!r}, got {type(instance).__name__}")
            return errors
    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                errors.append(f"{path}: missing required property {key!r}")
        for key, sub in schema.get("properties", {}).items():
            if key in instance:
                errors.extend(_validate_schema_local(instance[key], sub, f"{path}.{key}"))
    if isinstance(instance, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(instance):
            errors.extend(_validate_schema_local(item, schema["items"], f"{path}[{i}]"))
    return errors


validate_schema = _load_validate_schema() or _validate_schema_local

KG_SCHEMA = {
    "type": "object",
    "required": ["entities", "relations"],
    "properties": {
        "entities": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["name", "kind"],
                "properties": {
                    "name": {"type": "string"},
                    "kind": {"type": "string", "enum": sorted(ENTITY_KINDS)},
                },
            },
        },
        "relations": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["subject", "predicate", "object"],
                "properties": {
                    "subject": {"type": "string"},
                    "predicate": {"type": "string",
                                   "enum": sorted(RELATION_PREDICATES)},
                    "object": {"type": "string"},
                },
            },
        },
    },
}


def schema_apply():
    with psycopg.connect(DB_URL) as conn, conn.cursor() as cur:
        cur.execute((PROJECT / "kg_schema.sql").read_text())
        conn.commit()


def normalize(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().lower())


def strip_fences(raw: str) -> str:
    """Remove one surrounding markdown code fence, if present. Only
    fences are stripped — prose around the JSON is NOT rescued."""
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        lines = lines[1:]  # opening fence (``` or ```json)
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


def canonicalize(data: dict) -> dict:
    """Light canonicalization the store path always applied (kind
    lowercased, predicate lowercased + snake_cased, names stripped),
    done BEFORE validation so case variants of allowed values pass
    and everything else is judged on its canonical form."""
    for e in data.get("entities", []):
        if isinstance(e, dict):
            if isinstance(e.get("name"), str):
                e["name"] = e["name"].strip()
            if isinstance(e.get("kind"), str):
                e["kind"] = e["kind"].strip().lower()
    for r in data.get("relations", []):
        if isinstance(r, dict):
            for k in ("subject", "object"):
                if isinstance(r.get(k), str):
                    r[k] = r[k].strip()
            if isinstance(r.get("predicate"), str):
                r["predicate"] = re.sub(r"\s+", "_", r["predicate"].strip().lower())
    return data


def validate_payload(data) -> list:
    """All validation errors for a parsed payload; empty = storable.
    Schema shape/kinds via the S-008 validator + KG_SCHEMA, then the
    semantic checks a schema subset cannot express."""
    if not isinstance(data, dict):
        return ["$: payload is not a JSON object"]
    errors = validate_schema(data, KG_SCHEMA)
    if errors:
        return errors
    names = set()
    for i, e in enumerate(data["entities"]):
        if not e["name"]:
            errors.append(f"$.entities[{i}].name: empty entity name")
        elif len(e["name"]) > 200:
            errors.append(f"$.entities[{i}].name: longer than 200 chars")
        names.add(normalize(e["name"]))
    for i, r in enumerate(data["relations"]):
        s, o = normalize(r["subject"]), normalize(r["object"])
        if s not in names:
            errors.append(
                f"$.relations[{i}].subject: {r['subject']!r} not in entities")
        if o not in names:
            errors.append(
                f"$.relations[{i}].object: {r['object']!r} not in entities")
        if s and s == o:
            errors.append(f"$.relations[{i}]: subject and object are the same")
    return errors


def parse_response(raw: str) -> dict:
    """Strict parse + validate. Raises ValueError with the reason on
    ANY failure — callers must never store a payload this rejects."""
    if raw is None or not str(raw).strip():
        raise ValueError("empty reply")
    text = strip_fences(str(raw))
    if not text:
        raise ValueError("empty reply after fence-strip")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"invalid JSON: {e}") from e
    if not isinstance(data, dict):
        raise ValueError("payload is not a JSON object")
    data = canonicalize(data)
    errors = validate_payload(data)
    if errors:
        raise ValueError("schema violation: " + "; ".join(errors[:5]))
    return data


def fetch_reply(client: httpx.Client, text: str,
                repair_error: str | None = None) -> str:
    """One raw model reply. With repair_error set, the prompt carries
    the previous rejection reason (the repair ladder's re-ask)."""
    user = "Excerpt:\n\n" + text[:3500] + "\n\nJSON:"
    if repair_error:
        user += (
            "\n\nYour previous reply was REJECTED: " + repair_error[:500]
            + "\nReturn STRICT JSON only, exactly matching the schema, "
            "using only the listed kinds and predicates."
        )
    body = {
        "model": CHAT_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": user},
        ],
        "stream": False,
        "format": "json",
        "options": {"num_predict": 700, "temperature": 0.1},
    }
    r = client.post(f"{OLLAMA_URL}/api/chat", json=body, timeout=300)
    r.raise_for_status()
    return r.json()["message"]["content"]


def call_llm(client: httpx.Client, text: str) -> dict:
    """Single strict attempt; raises ValueError on a bad reply."""
    return parse_response(fetch_reply(client, text))


def process_chunk(text: str, fetch) -> tuple[dict | None, str, str | None, str | None]:
    """Repair ladder for one chunk. ``fetch(text, repair_error)`` -> raw
    reply str. Returns (parsed, outcome, error, last_raw): outcome is
    'stored' (first attempt valid) or 'repaired' (re-ask valid); on
    failure parsed is None and error/last_raw describe the last reply.
    Only a validated payload is ever returned as parsed."""
    raw = fetch(text, None)
    try:
        return parse_response(raw), "stored", None, raw
    except ValueError as e1:
        raw2 = fetch(text, str(e1))
        try:
            return parse_response(raw2), "repaired", None, raw2
        except ValueError as e2:
            return None, "failed", str(e2), raw2


def upsert_entity(cur: psycopg.Cursor, name: str, kind: str | None) -> int | None:
    name = name.strip()
    if not name or len(name) > 200:
        return None
    n_norm = normalize(name)
    k = (kind or "other").strip().lower()[:32] or "other"
    cur.execute(
        """
        INSERT INTO kg_entities (name, name_norm, kind, mentions)
        VALUES (%s, %s, %s, 1)
        ON CONFLICT (name_norm, kind)
        DO UPDATE SET mentions = kg_entities.mentions + 1
        RETURNING id
        """,
        (name, n_norm, k),
    )
    return cur.fetchone()[0]


def persist(chunk_id: int, parsed: dict):
    """Store a VALIDATED payload and mark the chunk done. Callers must
    only pass payloads that came out of parse_response."""
    with psycopg.connect(DB_URL) as conn, conn.cursor() as cur:
        ent_ids: dict[str, int] = {}
        for e in parsed["entities"][:12]:
            eid = upsert_entity(cur, e["name"], e["kind"])
            if eid is not None:
                ent_ids[normalize(e["name"])] = eid
        for rel in parsed["relations"][:12]:
            sid = ent_ids.get(normalize(rel["subject"]))
            oid = ent_ids.get(normalize(rel["object"]))
            if sid is None or oid is None or sid == oid:
                continue
            cur.execute(
                "INSERT INTO kg_relations (subject_id, predicate, object_id, chunk_id) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (sid, rel["predicate"], oid, chunk_id),
            )
        cur.execute(
            "INSERT INTO kg_extraction_progress (chunk_id, status) VALUES (%s, 'done') "
            "ON CONFLICT (chunk_id) DO UPDATE SET status='done', error=NULL, processed_at=now()",
            (chunk_id,),
        )
        conn.commit()


def failure_status(attempts: int) -> str:
    """Progress status after a failed round with this attempt count."""
    return "quarantined" if attempts >= MAX_ATTEMPTS else "failed"


def is_retryable(status: str | None, attempts: int) -> bool:
    """Mirror of the pending_chunks selection rule (kept in one place
    so the SQL and the tests cannot drift apart)."""
    return status is None or (status == "failed" and attempts < MAX_ATTEMPTS)


def quarantine_record(chunk_id: int, attempts: int, error: str | None,
                      raw_reply: str | None) -> dict:
    """The durable, inspectable quarantine record: the raw reply is
    represented by its sha256, never stored in full."""
    return {
        "chunk_id": chunk_id,
        "attempts": attempts,
        "last_error": (error or "parse_failed")[:500],
        "reply_sha256": hashlib.sha256((raw_reply or "").encode()).hexdigest(),
    }


def record_failure(chunk_id: int, error: str | None,
                   raw_reply: str | None) -> str:
    """Record one failed round: bump attempts; at MAX_ATTEMPTS the
    chunk is quarantined with its record. Returns the new status."""
    with psycopg.connect(DB_URL) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO kg_extraction_progress (chunk_id, status, error, attempts) "
            "VALUES (%s, 'failed', %s, 1) "
            "ON CONFLICT (chunk_id) DO UPDATE SET "
            "status='failed', error=EXCLUDED.error, "
            "attempts=kg_extraction_progress.attempts + 1, processed_at=now() "
            "RETURNING attempts",
            (chunk_id, (error or "parse_failed")[:500]),
        )
        attempts = cur.fetchone()[0]
        status = failure_status(attempts)
        if status == "quarantined":
            rec = quarantine_record(chunk_id, attempts, error, raw_reply)
            cur.execute(
                "INSERT INTO kg_extraction_quarantine "
                "(chunk_id, attempts, last_error, reply_sha256) "
                "VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (chunk_id) DO UPDATE SET attempts=EXCLUDED.attempts, "
                "last_error=EXCLUDED.last_error, reply_sha256=EXCLUDED.reply_sha256, "
                "quarantined_at=now()",
                (rec["chunk_id"], rec["attempts"], rec["last_error"],
                 rec["reply_sha256"]),
            )
            cur.execute(
                "UPDATE kg_extraction_progress SET status='quarantined', "
                "processed_at=now() WHERE chunk_id=%s",
                (chunk_id,),
            )
        conn.commit()
        return status


def pending_chunks(limit: int | None) -> list[tuple[int, str, int]]:
    """Chunks needing a round: never attempted, or failed with
    attempts left. Done and quarantined chunks are never reselected."""
    q = (
        "SELECT c.id, c.text, COALESCE(p.attempts, 0) FROM chunks c "
        "LEFT JOIN kg_extraction_progress p ON p.chunk_id = c.id "
        "WHERE p.chunk_id IS NULL "
        f"OR (p.status = 'failed' AND p.attempts < {int(MAX_ATTEMPTS)}) "
        "ORDER BY c.id"
    )
    if limit:
        q += f" LIMIT {int(limit)}"
    with psycopg.connect(DB_URL) as conn, conn.cursor() as cur:
        cur.execute(q)
        return cur.fetchall()


def worker(chunk_id: int, text: str, prior_attempts: int = 0) -> dict:
    outcome = {"chunk_id": chunk_id, "outcome": "failed",
               "retried": prior_attempts > 0, "error": None}
    try:
        with httpx.Client(http2=False) as client:
            fetch = lambda t, err: fetch_reply(client, t, err)  # noqa: E731
            parsed, result, error, raw = process_chunk(text, fetch)
    except Exception as e:  # transport/HTTP failure: a failed round
        parsed, result, error, raw = None, "failed", str(e)[:500], None
    if parsed is not None:
        try:
            persist(chunk_id, parsed)
            outcome["outcome"] = result  # 'stored' | 'repaired'
            return outcome
        except Exception as e:
            error, raw = str(e)[:500], None
    try:
        outcome["outcome"] = record_failure(chunk_id, error, raw)
    except Exception:
        pass
    outcome["error"] = error
    return outcome


@app.command()
def run(
    limit: int | None = typer.Option(None, help="Process at most N chunks"),
    workers: int = typer.Option(2, help="Concurrent ollama requests (keep low for a 6GB GPU)"),
):
    schema_apply()
    todo = pending_chunks(limit)
    if not todo:
        console.print("[green]nothing to do — all chunks processed[/]")
        return {"stored": 0, "repaired": 0, "retried": 0,
                "quarantined": 0, "failed": 0}
    console.print(f"[bold]chunks pending:[/] {len(todo)}  [dim](workers={workers}, model={CHAT_MODEL})[/]")
    t0 = time.time()
    report = {"stored": 0, "repaired": 0, "retried": 0,
              "quarantined": 0, "failed": 0}
    with Progress(
        SpinnerColumn(), TextColumn("[progress.description]{task.description}"),
        BarColumn(), TextColumn("{task.completed}/{task.total}"),
        TimeRemainingColumn(),
    ) as prog:
        task = prog.add_task("extracting", total=len(todo))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(worker, cid, txt, prior)
                       for cid, txt, prior in todo]
            for fut in as_completed(futures):
                res = fut.result()
                report[res["outcome"]] += 1
                if res["retried"]:
                    report["retried"] += 1
                done_ct = report["stored"] + report["repaired"]
                bad_ct = report["failed"] + report["quarantined"]
                prog.update(task, advance=1,
                            description=f"extracting (ok {done_ct} fail {bad_ct})")
    dt = time.time() - t0
    console.print(
        f"[green]done[/] in {dt/60:.1f} min · stored {report['stored']} · "
        f"repaired {report['repaired']} · retried {report['retried']} · "
        f"quarantined {report['quarantined']} · failed {report['failed']} "
        f"[dim](failed chunks retry next run, up to {MAX_ATTEMPTS} attempts)[/]")
    return report


@app.command()
def stats():
    schema_apply()
    with psycopg.connect(DB_URL) as conn, conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM chunks"); total = cur.fetchone()[0]
        cur.execute("SELECT status, COUNT(*) FROM kg_extraction_progress GROUP BY status")
        by_status = dict(cur.fetchall())
        cur.execute("SELECT COUNT(*) FROM kg_entities"); n_e = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM kg_relations"); n_r = cur.fetchone()[0]
        cur.execute(
            "SELECT kind, COUNT(*) FROM kg_entities GROUP BY kind ORDER BY 2 DESC LIMIT 12"
        )
        kinds = cur.fetchall()
        cur.execute(
            "SELECT predicate, COUNT(*) FROM kg_relations GROUP BY predicate ORDER BY 2 DESC LIMIT 12"
        )
        preds = cur.fetchall()
    done = by_status.get("done", 0); failed = by_status.get("failed", 0)
    quarantined = by_status.get("quarantined", 0)
    console.print(f"[bold]chunks[/] {total}  [bold]done[/] {done}  [bold]failed[/] {failed}  "
                  f"[bold]quarantined[/] {quarantined}  "
                  f"[dim]({100*done/max(1,total):.1f}%)[/]")
    console.print(f"[bold]entities[/] {n_e}  [bold]relations[/] {n_r}")
    if kinds:
        console.print("[bold]top kinds:[/] " + "  ".join(f"{k}:{c}" for k, c in kinds))
    if preds:
        console.print("[bold]top predicates:[/] " + "  ".join(f"{p}:{c}" for p, c in preds))


if __name__ == "__main__":
    app()
