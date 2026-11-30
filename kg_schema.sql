CREATE TABLE IF NOT EXISTS kg_entities (
    id            BIGSERIAL PRIMARY KEY,
    name          TEXT NOT NULL,
    name_norm     TEXT NOT NULL,
    kind          TEXT,
    mentions      INT NOT NULL DEFAULT 0,
    UNIQUE (name_norm, kind)
);

CREATE INDEX IF NOT EXISTS kg_entities_name_norm_idx ON kg_entities (name_norm);
CREATE INDEX IF NOT EXISTS kg_entities_kind_idx ON kg_entities (kind);

CREATE TABLE IF NOT EXISTS kg_relations (
    id            BIGSERIAL PRIMARY KEY,
    subject_id    BIGINT NOT NULL REFERENCES kg_entities(id) ON DELETE CASCADE,
    predicate     TEXT NOT NULL,
    object_id     BIGINT NOT NULL REFERENCES kg_entities(id) ON DELETE CASCADE,
    chunk_id      BIGINT NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
    UNIQUE (subject_id, predicate, object_id, chunk_id)
);

CREATE INDEX IF NOT EXISTS kg_relations_subject_idx ON kg_relations (subject_id);
CREATE INDEX IF NOT EXISTS kg_relations_object_idx ON kg_relations (object_id);
CREATE INDEX IF NOT EXISTS kg_relations_chunk_idx ON kg_relations (chunk_id);

CREATE TABLE IF NOT EXISTS kg_extraction_progress (
    chunk_id      BIGINT PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    status        TEXT NOT NULL,  -- 'done' | 'failed' | 'quarantined'
    error         TEXT,
    processed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS kg_extraction_progress_status_idx ON kg_extraction_progress (status);

-- H4 (hardening): bounded retry + quarantine for kg_extract.
-- attempts counts failed processing rounds; a chunk whose failed
-- rounds reach the extractor's MAX_ATTEMPTS is quarantined with a
-- durable, inspectable record (raw reply kept only as its sha256).
ALTER TABLE kg_extraction_progress
    ADD COLUMN IF NOT EXISTS attempts INT NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS kg_extraction_quarantine (
    chunk_id       BIGINT PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    attempts       INT NOT NULL,
    last_error     TEXT,
    reply_sha256   TEXT,
    quarantined_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
