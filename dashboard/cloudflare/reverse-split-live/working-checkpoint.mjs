import { randomUUID } from 'node:crypto';
import { existsSync, mkdirSync, mkdtempSync, renameSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { backup, DatabaseSync } from 'node:sqlite';

export const WORKING_COPY_KEY = 'collector_working_copy';
export const FEED_STATE_KEY = 'collector_feed_checkpoint_at';
export const FEED_CHECKPOINT_KIND = 'box_r_operations.v1';
const idPattern = /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/;

export function readWorkingCopy(db) {
  const row = db.prepare('SELECT value FROM rs_state WHERE key=?').get(WORKING_COPY_KEY);
  const copy = JSON.parse(row?.value || 'null');
  if (!copy || !idPattern.test(copy.id)) throw new Error('Invalid RS working database identity');
  return copy;
}

// The directory is private to the service and survives its process. An existing
// database may only continue on top of its own archive lineage.
export async function openWorkingCopy(directory, receipt, { restore, initialize, getFeed }) {
  mkdirSync(directory, { recursive: true, mode: 0o700 });
  const path = join(directory, 'research.sqlite');
  const existing = existsSync(path);
  const anchor = receipt?.generation || receipt?.sha256 || null;
  let db, seedDirectory;
  try {
    if (existing) {
      db = new DatabaseSync(path);
      const copy = readWorkingCopy(db);
      if (copy.anchor !== anchor && receipt?.working_copy_id !== copy.id) {
        throw new Error('RS working database and remote archive have different histories; recovery is required');
      }
      db.exec('PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA busy_timeout=2500');
      await initialize(db);
      return { db, path, id: copy.id };
    }
    const published = await getFeed();
    if (published?.state_checkpoint?.kind === FEED_CHECKPOINT_KIND
        && (!receipt || !(Date.parse(receipt.at) >= Date.parse(published.state_at)))) {
      throw new Error('RS working database is missing and the archive predates the published feed; recovery is required');
    }
    // Activate only a fully initialized seed. A crash during a large restore
    // cannot leave a half-written file at the authoritative path.
    seedDirectory = mkdtempSync(join(directory, '.seed-'));
    const seed = join(seedDirectory, 'research.sqlite');
    await restore(seed);
    db = new DatabaseSync(seed);
    db.exec('PRAGMA journal_mode=DELETE; PRAGMA synchronous=FULL');
    await initialize(db);
    const id = randomUUID();
    db.prepare('INSERT INTO rs_state VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at')
      .run(WORKING_COPY_KEY, JSON.stringify({ id, anchor }), new Date().toISOString());
    db.close();
    db = null;
    renameSync(seed, path);
    db = new DatabaseSync(path);
    db.exec('PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA busy_timeout=2500');
    return { db, path, id };
  } catch (error) {
    db?.close();
    throw error;
  } finally {
    if (seedDirectory) rmSync(seedDirectory, { recursive: true, force: true });
  }
}

export async function captureWorkingCopy(path, target) {
  const reader = new DatabaseSync(path, { readOnly: true });
  try {
    // Use a conservative clock for the pinned transaction. WAL lets the
    // collector and feed continue while this fixed snapshot is copied.
    const at = new Date().toISOString();
    reader.exec('BEGIN');
    readWorkingCopy(reader);
    // The backup runs on libuv. Complete the pinned read in a single
    // asynchronous SQLite step, avoiding one main-loop turn per 4 MiB.
    await backup(reader, target, { rate: 0x7fffffff });
    return at;
  } finally {
    reader.close();
  }
}
