import { existsSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Db } from '../src/db.ts';
import { acquireLock, LockedError, ntfyHeartbeat, ntfyNotifier, runJob } from '../src/job.ts';
import { testDb } from './db.ts';

let dir: string;
let db: Db;

beforeEach(async () => {
  ({ db, dir } = await testDb());
  process.exitCode = 0;
});

afterEach(async () => {
  await db.$disconnect();
  process.exitCode = 0;
});

describe('acquireLock', () => {
  it('refuses a lock held by a live process and takes over a stale one', () => {
    const path = join(dir, 'run.lock');
    const release = acquireLock(path);
    expect(() => acquireLock(path)).toThrow(LockedError);
    release();
    expect(existsSync(path)).toBe(false);

    writeFileSync(path, '999999999'); // no such process
    acquireLock(path)();
  });
});

describe('runJob', () => {
  it('records a successful run', async () => {
    const ok = await runJob('demo', async ({ max }) => `handled ${max}`, {
      db,
      lockPath: join(dir, 'run.lock'),
      dryRun: true,
      max: 3,
      log: () => {},
    });
    expect(ok).toBe(true);
    const [run] = await db.run.findMany();
    expect(run).toMatchObject({ job: 'demo', ok: true, dryRun: true, detail: 'handled 3' });
    expect(existsSync(join(dir, 'run.lock'))).toBe(false);
  });

  it('records a failure, notifies, and sets a non-zero exit code', async () => {
    const notify = vi.fn(async () => {});
    const ok = await runJob(
      'demo',
      async () => {
        throw new Error('upstream down');
      },
      { db, lockPath: join(dir, 'run.lock'), dryRun: false, max: 1, notify, log: () => {} },
    );
    expect(ok).toBe(false);
    expect(process.exitCode).toBe(1);
    expect(notify).toHaveBeenCalledWith('demo failed: upstream down');
    const [run] = await db.run.findMany();
    expect(run).toMatchObject({ ok: false, detail: 'upstream down' });
  });

  it.each([false, true])('re-arms the heartbeat after every run (fails: %s)', async (fails) => {
    const heartbeat = vi.fn(async () => {});
    await runJob(
      'demo',
      async () => {
        if (fails) throw new Error('upstream down');
        return 'done';
      },
      { db, lockPath: join(dir, 'run.lock'), dryRun: false, max: 1, heartbeat, log: () => {} },
    );
    expect(heartbeat).toHaveBeenCalledTimes(1);
  });

  it('keeps a run successful when the heartbeat cannot be sent', async () => {
    const logged: string[] = [];
    const ok = await runJob('demo', async () => 'done', {
      db,
      lockPath: join(dir, 'run.lock'),
      dryRun: false,
      max: 1,
      heartbeat: async () => {
        throw new Error('ntfy down');
      },
      log: (m) => logged.push(m),
    });
    expect(ok).toBe(true);
    expect(logged).toEqual(["dead man's switch could not be re-armed"]);
  });
});

describe('ntfyNotifier', () => {
  it('is disabled without a URL and posts the message with one', async () => {
    expect(ntfyNotifier('')).toBeUndefined();
    const fetchFn = vi.fn(async () => new Response('ok'));
    await ntfyNotifier('https://ntfy.example/topic', fetchFn)?.('boom');
    expect(fetchFn).toHaveBeenCalledWith(
      'https://ntfy.example/topic',
      expect.objectContaining({ method: 'POST', body: 'boom' }),
    );
  });
});

describe('ntfyHeartbeat', () => {
  it('is off without a URL or a delay', () => {
    expect(ntfyHeartbeat('demo-run', { url: 'https://ntfy.example/t', after: '' })).toBeUndefined();
    expect(ntfyHeartbeat('demo-run', { url: '', after: '26h' })).toBeUndefined();
  });

  it('schedules an alert under a fixed sequence id', async () => {
    const fetchFn = vi.fn(async () => new Response('ok'));
    const arm = ntfyHeartbeat('demo run', {
      url: 'https://ntfy.example/t/',
      after: '26h',
      fetchFn,
      now: () => new Date('2026-01-02T03:04:00Z'),
    });
    await arm?.();
    expect(fetchFn).toHaveBeenCalledWith('https://ntfy.example/t/demo-run', {
      method: 'POST',
      body: 'demo run: no run since 2026-01-02 03:04 UTC. Its schedule may have stopped.',
      headers: { In: '26h', Title: 'Job missed its schedule', Priority: 'high' },
    });
  });

  it('fails when ntfy refuses the alert', async () => {
    const fetchFn = vi.fn(async () => new Response('no', { status: 400 }));
    const arm = ntfyHeartbeat('demo-run', { url: 'https://ntfy.example/t', after: '26h', fetchFn });
    await expect(arm?.()).rejects.toThrow('ntfy answered 400');
  });
});
