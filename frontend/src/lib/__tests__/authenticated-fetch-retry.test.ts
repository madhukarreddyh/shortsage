/** authenticatedFetch transient-retry tests (Node built-in runner).
 *
 * The problem: on a flaky mobile connection the app failed at once
 * with "could not reach the server" whenever a single request was
 * dropped, even though the server was up. The fix retries transient
 * failures inside authenticatedFetch — a dropped connection (fetch
 * throws a TypeError) or the server waking up (502/503/504) — twice
 * (~1s, then ~2s) before failing with the honest error. A 4xx is
 * never retried (the server answered), and neither is a payment or
 * billing POST (a lost answer must never run an order or a
 * subscription twice).
 *
 * These tests stub global fetch and call the REAL authenticatedFetch
 * from api.ts — no browser, no backend needed.
 *
 * Run:  node --import ./src/lib/__tests__/register-ts-loader.mjs \
 *         --test src/lib/__tests__/authenticated-fetch-retry.test.ts
 * (from frontend/).
 */
import { test, beforeEach, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { authenticatedFetch, ApiError } from '../api';

const originalFetch = globalThis.fetch;

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

/** A scripted fetch: each entry is either a Response to return or
 *  an Error to throw, consumed in order. Counts every call. */
function scriptedFetch(script: Array<Response | Error>) {
  let calls = 0;
  const stub = async (_url: string | URL | Request, _init?: RequestInit): Promise<Response> => {
    calls += 1;
    const next = script[Math.min(calls - 1, script.length - 1)];
    if (next instanceof Error) throw next;
    return next;
  };
  globalThis.fetch = stub as typeof fetch;
  return { get calls() { return calls; } };
}

beforeEach(() => {
  globalThis.fetch = originalFetch;
});

afterEach(() => {
  globalThis.fetch = originalFetch;
});

test('a dropped connection (TypeError) is retried and succeeds', async () => {
  const fake = scriptedFetch([
    new TypeError('fetch failed'),
    jsonResponse(200, { ok: true, value: 42 }),
  ]);
  const data = (await authenticatedFetch('/api/user/me')) as { value: number };
  assert.equal(data.value, 42);
  assert.equal(fake.calls, 2, 'one failed attempt + one retry');
});

test('a 503 (server waking up) is retried and succeeds', async () => {
  const fake = scriptedFetch([
    jsonResponse(503, { detail: 'Service unavailable' }),
    jsonResponse(200, { ok: true }),
  ]);
  const data = (await authenticatedFetch('/api/user/me')) as { ok: boolean };
  assert.equal(data.ok, true);
  assert.equal(fake.calls, 2, 'one 503 + one retry');
});

test('a 502 is retried and succeeds', async () => {
  const fake = scriptedFetch([
    jsonResponse(502, { detail: 'Bad gateway' }),
    jsonResponse(200, { ok: true }),
  ]);
  await authenticatedFetch('/api/user/me');
  assert.equal(fake.calls, 2);
});

test('a 4xx is NOT retried', async () => {
  const fake = scriptedFetch([jsonResponse(422, { detail: 'Bad input' })]);
  await assert.rejects(
    () => authenticatedFetch('/api/user/me'),
    (e: unknown) => e instanceof ApiError && e.status === 422,
  );
  assert.equal(fake.calls, 1, 'a 422 must be answered once, never retried');
});

test('a 404 is NOT retried', async () => {
  const fake = scriptedFetch([jsonResponse(404, { detail: 'Not found' })]);
  await assert.rejects(
    () => authenticatedFetch('/api/user/me'),
    (e: unknown) => e instanceof ApiError && e.status === 404,
  );
  assert.equal(fake.calls, 1);
});

test('a persistent network failure fails honestly after 2 retries', async () => {
  const fake = scriptedFetch([new TypeError('fetch failed')]);
  await assert.rejects(
    () => authenticatedFetch('/api/user/me'),
    (e: unknown) => e instanceof TypeError,
  );
  assert.equal(fake.calls, 3, 'initial attempt + 2 retries, then fail');
});

test('a payment POST is NEVER auto-retried on a dropped connection', async () => {
  const fake = scriptedFetch([new TypeError('fetch failed')]);
  await assert.rejects(
    () => authenticatedFetch('/api/billing/subscribe', {
      method: 'POST',
      body: JSON.stringify({ plan_id: 'creator', period: 'monthly' }),
    }),
    (e: unknown) => e instanceof TypeError,
  );
  assert.equal(fake.calls, 1, 'a subscribe POST must run exactly once');
});

test('a top-up order POST is NEVER auto-retried on a 503', async () => {
  const fake = scriptedFetch([jsonResponse(503, { detail: 'Service unavailable' })]);
  await assert.rejects(
    () => authenticatedFetch('/api/billing/topup', {
      method: 'POST',
      body: JSON.stringify({ pack_id: 'topup-60' }),
    }),
    (e: unknown) => e instanceof ApiError && e.status === 503,
  );
  assert.equal(fake.calls, 1, 'a top-up order POST must run exactly once');
});

test('a payment GET is still retried (only payment POSTs are excluded)', async () => {
  const fake = scriptedFetch([
    new TypeError('fetch failed'),
    jsonResponse(200, { plan_slug: 'starter' }),
  ]);
  const data = (await authenticatedFetch('/api/billing/me')) as { plan_slug: string };
  assert.equal(data.plan_slug, 'starter');
  assert.equal(fake.calls, 2, 'a billing read may be retried');
});
