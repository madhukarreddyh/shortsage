'use client';
import { useState } from 'react';
import Link from 'next/link';
import type { LimitDetail } from '@/lib/limits';
import { formatResetTime, formatResetsIn, isMinuteLimitCode, isSafetyLimitCode } from '@/lib/limits';

/** A blocked action, explained in plain language with the
 *  backend's own message. Safety limits show a short inline notice
 *  with a "Why am I seeing this?" link — the numbers behind them
 *  are never listed. Minute limits (weekly / too-long
 *  video / storage full) open as a bottom sheet: the exact
 *  shortage (when the caller knows it), the reset time from the
 *  server, and the right next step — Buy minutes for paid plans,
 *  Upgrade for Free users. The sheet is dismissible; the inline
 *  message stays underneath it. */
export default function LimitErrorNotice({ detail }: { detail: LimitDetail | null }) {
  const [dismissed, setDismissed] = useState(false);
  if (!detail) return null;
  const safety = isSafetyLimitCode(detail.code);
  const minuteBlock = isMinuteLimitCode(detail.code)
    || detail.action === 'topup'
    || detail.action === 'upgrade';
  const shortage = detail.needed != null && detail.available != null && detail.needed > detail.available
    ? detail.needed - detail.available
    : null;

  return (
    <>
      <div role="alert" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
        <p>{detail.message}</p>
        {shortage != null && (
          <p className="mt-1 text-xs">
            This needs {detail.needed} processing minutes, but you have {detail.available} left — {shortage} short.
          </p>
        )}
        {detail.resets_at && (
          <p className="mt-1 text-xs">You can try again after {formatResetTime(detail.resets_at)}.</p>
        )}
        <p className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
          {safety && (
            <Link href="/acceptable-use" className="font-semibold underline">Why am I seeing this?</Link>
          )}
          {detail.action === 'upgrade' && (
            <Link href="/dashboard/upgrade" className="font-semibold underline">Upgrade plan</Link>
          )}
          {detail.action === 'topup' && (
            <Link href="/dashboard/topup" className="font-semibold underline">Buy minutes</Link>
          )}
          {detail.action === 'delete_clips' && (
            <span>Delete some clips from this project, then try again.</span>
          )}
          {detail.action === 'wait' && (
            <span>Please wait a little while, then try again.</span>
          )}
        </p>
      </div>

      {minuteBlock && !safety && !dismissed && (
        <div className="fixed inset-x-0 bottom-0 z-50 px-3 pb-3 sm:px-6 sm:pb-6" role="dialog" aria-label="Out of processing minutes">
          <div className="mx-auto w-full max-w-lg rounded-2xl border border-[var(--ss-line)] bg-[var(--ss-surface)] p-5 shadow-2xl">
            <div className="flex items-start justify-between gap-3">
              <h2 className="text-base font-semibold">Not enough processing minutes</h2>
              <button
                type="button"
                onClick={() => setDismissed(true)}
                aria-label="Close"
                className="rounded-lg px-2 py-1 text-lg leading-none text-[var(--ss-muted)] hover:bg-[var(--ss-raised)]"
              >
                ×
              </button>
            </div>
            <p className="mt-2 text-sm text-[var(--ss-muted)]">{detail.message}</p>
            {shortage != null && (
              <p className="mt-2 text-sm text-[var(--ss-muted)]">
                This needs <strong className="text-[var(--ss-text)]">{detail.needed} processing minutes</strong>, but you have{' '}
                <strong className="text-[var(--ss-text)]">{detail.available} left</strong> — {shortage} short.
              </p>
            )}
            {detail.resets_at && (
              <p className="mt-2 text-sm text-[var(--ss-muted)]">
                Your minutes reset {formatResetsIn(detail.resets_at) ? `${formatResetsIn(detail.resets_at).toLowerCase()} ` : ''}(at {formatResetTime(detail.resets_at)}).
              </p>
            )}
            <p className="mt-2 text-sm text-[var(--ss-muted)]">
              Extra minutes are used after your plan minutes, oldest expiry first.
            </p>
            <div className="mt-4 flex flex-wrap gap-2">
              {detail.action === 'topup' && (
                <Link href="/dashboard/topup" className="btn-brand">Buy minutes</Link>
              )}
              {detail.action === 'upgrade' && (
                <Link href="/dashboard/upgrade" className="btn-brand">Upgrade plan</Link>
              )}
              {detail.action !== 'topup' && detail.action !== 'upgrade' && (
                <>
                  <Link href="/dashboard/topup" className="btn-brand">Buy minutes</Link>
                  <Link href="/dashboard/upgrade" className="btn-outline">Upgrade plan</Link>
                </>
              )}
              <button type="button" onClick={() => setDismissed(true)} className="btn-outline">Close</button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
