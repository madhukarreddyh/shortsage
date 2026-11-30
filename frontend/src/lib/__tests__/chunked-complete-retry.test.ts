/** Chunked-upload /complete retry tests (Node built-in runner).
 *
 * The bug: uploadVideoChunked() called /complete exactly once. On a
 * dropping connection, if /complete failed, the upload stayed paused
 * forever even though every chunk was already on the server. The fix
 * retries /complete (3 attempts, backoff) on a network failure or a
 * 429/5xx, and a resume whose session is already complete fetches
 * the stored result instead of telling the user to start over.
 *
 * These tests run the REAL uploadVideoChunked against a tiny local
 * fake chunked-upload server — no browser, no backend needed. One
 * shared fake server for all tests: api.ts reads
 * NEXT_PUBLIC_API_URL once at import time, so the URL must stay
 * fixed; each test just changes the server's behaviour.
 *
 * Run:  node --import ./src/lib/__tests__/register-ts-loader.mjs \
 *         --test src/lib/__tests__/chunked-complete-retry.test.ts
 * (from frontend/).
 */
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { once } from 'node:events';

const CHUNK_SIZE = 5 * 1024 * 1024;

type Behaviour = {
  /** How the NEXT /complete call should fail: 'drop' (kill the
   *  socket once — fetch throws a TypeError), 'drop-always' (kill
   *  every /complete call, so all retries are exhausted),
   *  '503' (retryable HTTP), or '422' (a server reason, e.g.
   *  storage full — NOT retried). */
  completeFailMode: 'drop' | 'drop-always' | '503' | '422' | 'none';
  /** Chunks the server already has when the session is fetched. */
  prereceived: number[];
  /** Whether the session is already complete when fetched. */
  precompleted: boolean;
};

const behaviour: Behaviour = { completeFailMode: 'none', prereceived: [], precompleted: false };
let completeCalls = 0;
let chunkPuts = 0;
const received = new Set<number>();

const server = http.createServer((req, res) => {
  const url = new URL(req.url ?? '/', 'http://127.0.0.1');
  const parts = url.pathname.split('/').filter(Boolean);
  const session = {
    upload_id: 'up_test1', filename: 'clip.mp4',
    total_size: 2 * CHUNK_SIZE + 100, chunk_size: CHUNK_SIZE,
    total_chunks: 3, received: [...received].sort((a, b) => a - b),
    completed: behaviour.precompleted,
  };
  if (req.method === 'POST' && parts.join('/') === 'api/upload/chunks/init') {
    let body = '';
    req.on('data', (c: Buffer) => { body += c.toString(); });
    req.on('end', () => {
      const parsed = JSON.parse(body || '{}');
      session.total_size = parsed.total_size ?? session.total_size;
      session.total_chunks = Math.ceil(session.total_size / CHUNK_SIZE);
      res.writeHead(201, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify(session));
    });
    return;
  }
  if (req.method === 'GET' && parts.join('/') === 'api/upload/chunks/up_test1') {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify(session));
    return;
  }
  // NOTE: /complete must be matched BEFORE the chunk-PUT route —
  // its path has the same shape (5 parts) and 'complete' would
  // otherwise be read as a chunk index.
  if (req.method === 'POST' && parts.join('/') === 'api/upload/chunks/up_test1/complete') {
    completeCalls += 1;
    if (behaviour.completeFailMode === 'drop' && completeCalls === 1) {
      // Connection drop: kill the socket without answering, so
      // fetch throws a TypeError — the exact failure on slow 4G.
      req.socket.destroy();
      return;
    }
    if (behaviour.completeFailMode === 'drop-always') {
      // Every /complete call drops, so every retry is exhausted.
      req.socket.destroy();
      return;
    }
    if (behaviour.completeFailMode === '503' && completeCalls === 1) {
      res.writeHead(503, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ detail: 'Service unavailable (fake)' }));
      return;
    }
    if (behaviour.completeFailMode === '422') {
      // A server reason (storage full, bad file, plan cap) — the
      // client must surface this message, not "Connection dropped",
      // and must NOT retry it.
      res.writeHead(422, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ detail: 'Storage full. Delete old projects or upgrade for more space. (fake)' }));
      return;
    }
    req.resume();
    req.on('end', () => {
      res.writeHead(202, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        project: { id: 'proj_test1', name: 'clip' },
        job: { id: 'job_test1' }, queue_position: 1,
        storage_backend: 'local', quality: '720p',
      }));
    });
    return;
  }
  if (req.method === 'POST' && parts.length === 5 && parts[0] === 'api'
      && parts[1] === 'upload' && parts[2] === 'chunks') {
    const index = Number(parts[4]);
    req.resume();
    req.on('end', () => {
      chunkPuts += 1;
      received.add(index);
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ...session, received: [...received].sort((a, b) => a - b) }));
    });
    return;
  }
  res.writeHead(404, { 'Content-Type': 'application/json' });
  res.end(JSON.stringify({ detail: 'not found' }));
});

function reset(b: Partial<Behaviour>) {
  behaviour.completeFailMode = b.completeFailMode ?? 'none';
  behaviour.prereceived = b.prereceived ?? [];
  behaviour.precompleted = b.precompleted ?? false;
  completeCalls = 0;
  chunkPuts = 0;
  received.clear();
  for (const i of behaviour.prereceived) received.add(i);
}

before(async () => {
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const port = (server.address() as { port: number }).port;
  process.env.NEXT_PUBLIC_API_URL = `http://127.0.0.1:${port}`;
});

after(() => {
  server.close();
});

function makeFile(bytes: number): File {
  return new File([new Uint8Array(bytes)], 'clip.mp4', { type: 'video/mp4' });
}

test('failed /complete (dropped connection) is retried and succeeds', async () => {
  reset({ completeFailMode: 'drop' });
  const { uploadVideoChunked } = await import('../api');
  const result = await uploadVideoChunked(makeFile(2 * CHUNK_SIZE + 100), {});
  assert.equal((result as { project: { id: string } }).project.id, 'proj_test1');
  assert.equal(completeCalls, 2, 'complete must be called twice (fail once, retry once)');
  assert.equal(chunkPuts, 3, 'all chunks must be uploaded first');
});

test('failed /complete (503) is retried and succeeds', async () => {
  reset({ completeFailMode: '503' });
  const { uploadVideoChunked } = await import('../api');
  const result = await uploadVideoChunked(makeFile(2 * CHUNK_SIZE + 100), {});
  assert.equal((result as { project: { id: string } }).project.id, 'proj_test1');
  assert.equal(completeCalls, 2, 'complete must be retried after a 503');
});

test('resume with all chunks present goes straight to /complete', async () => {
  reset({ prereceived: [0, 1, 2] });
  const { uploadVideoChunked } = await import('../api');
  const result = await uploadVideoChunked(
    makeFile(2 * CHUNK_SIZE + 100), { resumeUploadId: 'up_test1' });
  assert.equal((result as { project: { id: string } }).project.id, 'proj_test1');
  assert.equal(chunkPuts, 0, 'no chunk must be re-uploaded');
  assert.equal(completeCalls, 1, 'complete must be called once');
});

test('resume of an already-completed session returns the stored result', async () => {
  reset({ prereceived: [0, 1, 2], precompleted: true });
  const { uploadVideoChunked } = await import('../api');
  const result = await uploadVideoChunked(
    makeFile(2 * CHUNK_SIZE + 100), { resumeUploadId: 'up_test1' });
  assert.equal((result as { project: { id: string } }).project.id, 'proj_test1');
  assert.equal(chunkPuts, 0, 'no chunk must be re-uploaded');
  assert.equal(completeCalls, 1, 'complete fetches the stored result');
});

test('a server 422 on /complete surfaces the real reason (not "Connection dropped")', async () => {
  reset({ completeFailMode: '422' });
  const { uploadVideoChunked } = await import('../api');
  let caught: unknown;
  try {
    await uploadVideoChunked(makeFile(2 * CHUNK_SIZE + 100), {});
  } catch (e) {
    caught = e;
  }
  assert.ok(caught instanceof Error, 'must throw');
  const err = caught as { message: string; status?: number; uploadId?: string };
  assert.match(err.message, /Storage full/, 'the server message must survive');
  assert.equal(err.status, 422, 'the server status must be carried so the form can tell it from a drop');
  assert.equal(err.uploadId, 'up_test1', 'Resume must still be offered (chunks are saved)');
  assert.equal(completeCalls, 1, 'a 422 must NOT be retried');
});

test('a dropped connection on /complete carries no status (it IS a drop)', async () => {
  // Every /complete call drops, so all retries are exhausted and
  // the error must have no status — the form shows "Connection
  // dropped" for this, and a server message only when the server
  // actually answered (see the 422 test above).
  reset({ completeFailMode: 'drop-always' });
  const { uploadVideoChunked } = await import('../api');
  let caught: unknown;
  try {
    await uploadVideoChunked(makeFile(2 * CHUNK_SIZE + 100), {});
  } catch (e) {
    caught = e;
  }
  assert.ok(caught instanceof Error, 'must throw');
  const err = caught as { message: string; status?: number; uploadId?: string };
  assert.equal(err.status, undefined, 'a network drop has no server status');
  assert.equal(err.uploadId, 'up_test1', 'Resume must still be offered');
});
