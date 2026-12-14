-- Control database only. Keep out of the collector SQLite migrations.
-- These triggers execute in the existing pointer statement's transaction.
-- Each receipt includes its full base when needed. The parent's extra copy
-- is omitted because it is a separate journal row.
CREATE TABLE IF NOT EXISTS rs_checkpoint_journal (
    generation TEXT PRIMARY KEY NOT NULL,
    recorded_at TEXT NOT NULL,
    receipt TEXT NOT NULL CHECK (json_valid(receipt)),
    CHECK (coalesce(
        json_extract(receipt, '$.generation') = generation
        AND length(generation) = 36
        AND length(json_extract(receipt, '$.sha256')) = 64
        AND json_extract(receipt, '$.bytes') > 0
        AND json_extract(receipt, '$.key') = 'collector-state/checkpoints/' ||
          CASE WHEN json_extract(receipt, '$.compression') = 'gzip'
               THEN json_extract(receipt, '$.stored_sha256') || '-' || generation || '.sqlite.gz'
               ELSE json_extract(receipt, '$.sha256') || '-' || generation || '.sqlite' END
        AND (json_type(receipt, '$.format') IS NULL OR (
            json_extract(receipt, '$.format') IN ('sqlite_block_delta.v1','sqlite_block_delta.v2')
            AND json_array_length(receipt, '$.changed_blocks') > 0
            AND json_type(receipt, '$.base.key') = 'text'
            AND length(json_extract(receipt, '$.base.sha256')) = 64
        )),0))
) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS rs_checkpoint_log_first
BEFORE INSERT ON rs_state
WHEN NEW.key = 'collector_checkpoint'
BEGIN
    -- A stale conditional INSERT selects zero rows. Other writers must
    -- never bypass the compare-and-swap by ignoring or replacing the head.
    SELECT RAISE(ABORT, 'Cannot insert over an existing checkpoint')
    WHERE EXISTS (SELECT 1 FROM rs_state WHERE key = 'collector_checkpoint');
    INSERT INTO rs_checkpoint_journal(generation, recorded_at, receipt)
    VALUES (json_extract(NEW.value,'$.generation'), NEW.updated_at, json_remove(NEW.value,'$.previous'));
END;

CREATE TRIGGER IF NOT EXISTS rs_checkpoint_log_next
BEFORE UPDATE OF value, key ON rs_state
WHEN NEW.key = 'collector_checkpoint' AND (OLD.key <> NEW.key OR OLD.value <> NEW.value)
BEGIN
    INSERT INTO rs_checkpoint_journal(generation, recorded_at, receipt)
    VALUES (json_extract(NEW.value,'$.generation'), NEW.updated_at, json_remove(NEW.value,'$.previous'));
END;

CREATE TRIGGER IF NOT EXISTS rs_checkpoint_journal_reject_replacement
BEFORE INSERT ON rs_checkpoint_journal
WHEN EXISTS (SELECT 1 FROM rs_checkpoint_journal WHERE generation = NEW.generation)
BEGIN
    SELECT RAISE(ABORT, 'Checkpoint journal is append-only');
END;

CREATE TRIGGER IF NOT EXISTS rs_checkpoint_journal_reject_edit
BEFORE UPDATE ON rs_checkpoint_journal
BEGIN
    SELECT RAISE(ABORT, 'Checkpoint journal is append-only');
END;

CREATE TRIGGER IF NOT EXISTS rs_checkpoint_journal_reject_delete
BEFORE DELETE ON rs_checkpoint_journal
BEGIN
    SELECT RAISE(ABORT, 'Checkpoint journal is append-only');
END;

-- Capture only generations actually attested by the existing pointer. A
-- shared base can appear up to three times. Legacy slot-only saves do not
-- provide the immutable generation identity needed for a journal entry.
WITH live AS (
    SELECT value FROM rs_state WHERE key = 'collector_checkpoint'
), chain(snapshot) AS (
    SELECT value FROM live
    UNION ALL SELECT json_extract(value, '$.base') FROM live
    UNION ALL SELECT json_extract(value, '$.previous') FROM live
    UNION ALL SELECT json_extract(value, '$.previous.base') FROM live
), entries AS (
    SELECT DISTINCT json_extract(snapshot, '$.generation') AS generation,
                    json_extract(snapshot, '$.at') AS recorded_at,
                    json_remove(snapshot, '$.previous') AS receipt
    FROM chain WHERE json_type(snapshot, '$.generation') = 'text'
)
INSERT INTO rs_checkpoint_journal(generation, recorded_at, receipt)
SELECT generation, recorded_at, receipt FROM entries e
WHERE NOT EXISTS (SELECT 1 FROM rs_checkpoint_journal j WHERE j.generation=e.generation);
