/** Minutes-estimate tests (Node built-in runner).
 *
 * The bug: the upload form estimated whole processing minutes with
 * Math.ceil(durationSec / 60) on the FLOAT duration from the browser
 * video element. Encoders almost never write an exact whole number
 * of seconds — a "1:00" file is really 60.04s — so ceil(60.04/60)
 * = 2, while the server charges the float (60.04s = 1.0 minutes).
 * The fix rounds the duration to the nearest second BEFORE the
 * ceil, so the estimate agrees with the charge.
 *
 * Run:  node --test src/lib/__tests__/video-minutes.test.ts
 * (from frontend/).
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { estimateVideoMinutes } from '../videoMinutes';

/** What the server charges for the same duration
 * (backend/app/usage_limits.py: round(duration_sec / 60, 2)). */
function serverCharge(durationSec: number): number {
  return Math.round((durationSec / 60) * 100) / 100;
}

test('a 1:00 video (really 60.04s) estimates 1 minute, matching the charge', () => {
  assert.equal(estimateVideoMinutes(60.04), 1);
  assert.equal(serverCharge(60.04), 1.0);
});

test('a 60.1s video estimates 1 minute', () => {
  assert.equal(estimateVideoMinutes(60.1), 1);
  assert.equal(serverCharge(60.1), 1.0);
});

test('an exact 60s video estimates 1 minute', () => {
  assert.equal(estimateVideoMinutes(60), 1);
});

test('a 59s video estimates 1 minute', () => {
  assert.equal(estimateVideoMinutes(59), 1);
});

test('a 61s video estimates 2 minutes (genuinely over a minute)', () => {
  assert.equal(estimateVideoMinutes(61), 2);
});

test('a 60.6s video estimates 2 minutes (rounds to 61s first)', () => {
  assert.equal(estimateVideoMinutes(60.6), 2);
});

test('a 60.49s video estimates 1 minute (rounds to 60s first)', () => {
  assert.equal(estimateVideoMinutes(60.49), 1);
});

test('a 2:00 video (really 120.04s) estimates 2 minutes', () => {
  assert.equal(estimateVideoMinutes(120.04), 2);
  assert.equal(serverCharge(120.04), 2.0);
});

test('a 121s video estimates 3 minutes', () => {
  assert.equal(estimateVideoMinutes(121), 3);
});

test('a very short video still estimates at least 1 minute', () => {
  assert.equal(estimateVideoMinutes(0.5), 1);
  assert.equal(estimateVideoMinutes(0), 1);
});

test('an unknown duration estimates null', () => {
  assert.equal(estimateVideoMinutes(null), null);
});
