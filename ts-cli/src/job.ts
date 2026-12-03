// The job runner: every scheduled job goes through runJob, which
//  - holds a lock file so two runs can't overlap,
//  - records the run (start, end, outcome) in the database,
//  - sends a push notification (ntfy) when a run fails,
//  - re-arms a dead man's switch (ntfy) after every run, so a schedule that
//    stops firing raises an alert instead of going quiet,
//  - sets a non-zero exit code on failure.
import { closeSync, openSync, readFileSync, rmSync, writeSync } from 'node:fs';
import type { Db } from './db.ts';

export interface JobContext {
  dryRun: boolean;
  /** Most items the job may post or send in this run. */
  max: number;
  log: (message: string) => void;
}

export interface RunOptions {
  db: Db;
  lockPath: string;
  dryRun: boolean;
  max: number;
  notify?: (message: string) => Promise<void>;
  /** Called after every run, failed or not, dry or not: tracks whether runs happen at all. */
  heartbeat?: () => Promise<void>;
  log?: (message: string) => void;
}

export class LockedError extends Error {}

export function acquireLock(path: string): () => void {
  let fd: number;
  try {
    fd = openSync(path, 'wx');
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code !== 'EEXIST') throw err;
    const pid = Number(readFileSync(path, 'utf8'));
    if (pid && isAlive(pid)) throw new LockedError(`another run (pid ${pid}) holds ${path}`);
    rmSync(path, { force: true }); // stale lock from a crashed run
    fd = openSync(path, 'wx');
  }
  writeSync(fd, String(process.pid));
  closeSync(fd);
  return () => rmSync(path, { force: true });
}

function isAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

/** Runs `fn` as job `name`. Returns true on success. */
export async function runJob(
  name: string,
  fn: (ctx: JobContext) => Promise<string | undefined>,
  { db, lockPath, dryRun, max, notify, heartbeat, log = console.log }: RunOptions,
): Promise<boolean> {
  const release = acquireLock(lockPath);
  const run = await db.run.create({ data: { job: name, dryRun } });
  try {
    const detail = await fn({ dryRun, max, log });
    await db.run.update({
      where: { id: run.id },
      data: { finishedAt: new Date(), ok: true, detail: detail ?? null },
    });
    return true;
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    await db.run.update({
      where: { id: run.id },
      data: { finishedAt: new Date(), ok: false, detail: message },
    });
    log(`${name} failed: ${message}`);
    await notify?.(`${name} failed: ${message}`).catch(() => {});
    process.exitCode = 1;
    return false;
  } finally {
    await heartbeat?.().catch(() => log("dead man's switch could not be re-armed"));
    release();
  }
}

/** Push notification via ntfy (https://ntfy.sh) if NTFY_URL is set. */
export function ntfyNotifier(
  url = process.env.NTFY_URL,
  fetchFn: typeof fetch = fetch,
): ((message: string) => Promise<void>) | undefined {
  if (!url) return undefined;
  return async (message) => {
    await fetchFn(url, { method: 'POST', body: message, headers: { Title: 'Job failed' } });
  };
}

/**
 * Dead man's switch via ntfy scheduled messages (ntfy server 2.16 or later).
 * Each call schedules an alert `after` from now (NTFY_DEADMAN_AFTER, an ntfy
 * duration such as "26h"; ntfy.sh allows at most 3 days) under a fixed sequence
 * id, which replaces the alert the previous run scheduled. While runs keep
 * coming, no alert is ever delivered; when they stop, the last one is.
 * Off unless both NTFY_URL and NTFY_DEADMAN_AFTER are set.
 */
export function ntfyHeartbeat(
  sequenceId: string,
  {
    after = process.env.NTFY_DEADMAN_AFTER,
    url = process.env.NTFY_URL,
    fetchFn = fetch,
    now = () => new Date(),
  }: { after?: string; url?: string; fetchFn?: typeof fetch; now?: () => Date } = {},
): (() => Promise<void>) | undefined {
  if (!url || !after) return undefined;
  const sid = sequenceId.replace(/[^A-Za-z0-9_-]/g, '-').slice(0, 64);
  return async () => {
    const last = `${now().toISOString().slice(0, 16).replace('T', ' ')} UTC`;
    const res = await fetchFn(`${url.replace(/\/+$/, '')}/${sid}`, {
      method: 'POST',
      body: `${sequenceId}: no run since ${last}. Its schedule may have stopped.`,
      headers: { In: after, Title: 'Job missed its schedule', Priority: 'high' },
    });
    if (!res.ok) throw new Error(`ntfy answered ${res.status}`);
  };
}
