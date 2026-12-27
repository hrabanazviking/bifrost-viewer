"""H6 — embedding identity: recorded once, enforced at ingest.

The corpus's vectors live in ONE model's space. That identity was
previously stored nowhere (Phase A finding): a config change to the
embed model would silently mix vector spaces. This module is the
live-path counterpart of the S-008 EmbeddingIdentity refusal
pattern (scripts/providers.py): an exact identity (model +
dimension) is recorded in the `embedding_identity` provenance
table, and ingest refuses — hard error naming both models —
before any vector is stored when the configured model differs
from the recorded one. On a fresh DB (no identity recorded) the
configured identity is recorded instead (source='recorded-at-ingest').

Dependency-free (stdlib only) so tests can load it by path.
"""
from __future__ import annotations

IDENTITY_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS embedding_identity (
    id          BIGSERIAL PRIMARY KEY,
    model       TEXT NOT NULL,
    dims        INT NOT NULL,
    source      TEXT NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


class EmbeddingIdentityMismatch(RuntimeError):
    """Configured embed model/dims differ from the recorded identity."""


def mismatch_message(recorded_model, configured_model) -> str:
    return (f"embedding identity mismatch: corpus was embedded with "
            f"{recorded_model!r} (recorded in embedding_identity) but the "
            f"configured embed model is {configured_model!r}; refusing to "
            f"store vectors from a different model space")


def check_identity(recorded_model, recorded_dims, configured_model,
                   configured_dims=None) -> None:
    """Raise EmbeddingIdentityMismatch unless the identities agree."""
    if recorded_model != configured_model:
        raise EmbeddingIdentityMismatch(
            mismatch_message(recorded_model, configured_model))
    if configured_dims is not None and recorded_dims is not None \
            and int(recorded_dims) != int(configured_dims):
        raise EmbeddingIdentityMismatch(
            f"embedding dimension mismatch: recorded identity is "
            f"{recorded_model!r} at {recorded_dims} dims but the configured "
            f"model {configured_model!r} produces {configured_dims} dims; "
            f"refusing to store vectors from a different model space")


def fetch_identity(cur):
    """Latest recorded identity row as (model, dims, source) or None."""
    cur.execute(
        "SELECT model, dims, source FROM embedding_identity "
        "ORDER BY id DESC LIMIT 1")
    row = cur.fetchone()
    return tuple(row) if row else None


def ensure_embedding_identity(cur, configured_model, configured_dims,
                              source="recorded-at-ingest") -> dict:
    """Enforce-or-record the corpus embedding identity.

    Creates the provenance table if absent (probed first, so a
    least-privilege role that already has the table — e.g. the
    append-only API worker — needs no DDL privilege). If an identity is
    recorded, the configured model/dims must match it exactly or
    EmbeddingIdentityMismatch is raised. If none is recorded, the
    configured identity is recorded with `source`. The caller owns
    the transaction/commit.
    """
    cur.execute("SELECT to_regclass('embedding_identity')")
    row = cur.fetchone()
    if row is None or row[0] is None:
        cur.execute(IDENTITY_TABLE_DDL)
    recorded = fetch_identity(cur)
    if recorded is not None:
        rec_model, rec_dims, rec_source = recorded
        check_identity(rec_model, rec_dims, configured_model, configured_dims)
        return {"action": "matched", "model": rec_model, "dims": rec_dims,
                "source": rec_source}
    cur.execute(
        "INSERT INTO embedding_identity (model, dims, source) VALUES (%s, %s, %s)",
        (configured_model, configured_dims, source))
    return {"action": "recorded", "model": configured_model,
            "dims": configured_dims, "source": source}
