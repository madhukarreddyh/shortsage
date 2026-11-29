'use client';
import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { API_BASE, advanceJob, cancelJob, fetchJobProgress, formatDuration, type JobProgress } from '@/lib/api';

type Props = {
  jobId: string;
  /** Shown when the job finishes. Defaults to the project page. */
  downloadHref?: string;
};

/**
 * Live progress — real time, honest percent.
 * Tries SSE (EventSource) first; if the stream errors, falls back to
 * polling GET /api/jobs/{id}/progress every 4 seconds. The percent only
 * moves when the server says a stage actually finished — this component
 * never invents progress, never runs a fake timer.
 */
export default function LiveProgress({ jobId, downloadHref }: Props) {
  const [snap, setSnap] = useState<JobProgress | null>(null);
  const [error, setError] = useState('');
  const [transport, setTransport] = useState<'sse' | 'polling'>('sse');
  const [busy, setBusy] = useState(false);
  const esRef = useRef<EventSource | null>(null);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const snapRef = useRef<JobProgress | null>(null);
  snapRef.current = snap;

  useEffect(() => {
    let stopped = false;
    const isTerminal = (s: JobProgress | null) => !!s && ['done', 'failed', 'cancelled'].includes(s.status);

    function stopAll() {
      esRef.current?.close();
      esRef.current = null;
      if (pollRef.current) clearInterval(pollRef.current);
      pollRef.current = null;
    }

    function startPolling() {
      if (pollRef.current || stopped) return;
      setTransport('polling');
      // 4-second fallback ticks (rate-limit self-429 fix, 2026-11-26):
      // at 2 s the fallback alone cost 30 requests/min — half the
      // Free 60/min general budget. SSE is still the primary transport
      // and updates instantly when the stream is up.
      pollRef.current = setInterval(async () => {
        try {
          const s = await fetchJobProgress(jobId);
          if (stopped) return;
          setSnap(s);
          if (isTerminal(s)) stopAll();
        } catch (e) {
          if (!stopped) setError(e instanceof Error ? e.message : 'Could not load progress.');
        }
      }, 4000);
    }

    // First snapshot via polling so the UI shows instantly, then SSE.
    fetchJobProgress(jobId)
      .then((s) => {
        if (stopped) return;
        setSnap(s);
        if (isTerminal(s)) return;
        const es = new EventSource(`${API_BASE}/api/jobs/${encodeURIComponent(jobId)}/stream`);
        esRef.current = es;
        es.addEventListener('progress', (ev: MessageEvent) => {
          try {
            const next = JSON.parse(ev.data) as JobProgress;
            setSnap(next);
            if (isTerminal(next)) stopAll();
          } catch { /* ignore a malformed event; next poll/SSE event fixes it */ }
        });
        es.onerror = () => {
          // Stream failed (proxy closed it, network blip) — poll instead.
          es.close();
          esRef.current = null;
          startPolling();
        };
      })
      .catch((e) => {
        if (stopped) return;
        setError(e instanceof Error ? e.message : 'Could not load progress.');
        startPolling();
      });

    return () => { stopped = true; stopAll(); };
  }, [jobId]);

  async function advance() {
    setBusy(true); setError('');
    try { setSnap(await advanceJob(jobId)); } catch (e) { setError(e instanceof Error ? e.message : 'Could not advance.'); }
    setBusy(false);
  }

  async function cancel() {
    setBusy(true); setError('');
    try { setSnap(await cancelJob(jobId)); } catch (e) { setError(e instanceof Error ? e.message : 'Could not cancel.'); }
    setBusy(false);
  }

  if (error && !snap) return <div className="card p-6"><p role="alert" className="text-red-300">{error}</p></div>;
  if (!snap) return <div className="card p-6"><p className="text-gray-400">Connecting to live progress…</p></div>;

  const terminal = ['done', 'failed', 'cancelled'].includes(snap.status);
  const failed = snap.status === 'failed';

  return (
    <div className="card p-6" aria-live="polite">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 className="text-lg font-semibold">Live progress — {snap.video_name}</h2>
          <p className="mt-1 text-sm text-gray-300">{snap.message}</p>
          {snap.queue_position != null && snap.queue_position >= 2 && (
            <p className="mt-1 text-sm text-amber-300">You are #{snap.queue_position} in line — jobs run one at a time, and yours starts when the job ahead finishes.</p>
          )}
        </div>
        <span className="rounded-full border border-white/15 px-3 py-1 text-xs text-gray-300">
          {terminal ? 'Finished' : transport === 'sse' ? '● Live (real-time)' : '● Live (polling every 4s)'}
        </span>
      </div>

      <div className="mt-4 h-3 overflow-hidden rounded-full bg-white/10" role="progressbar" aria-valuenow={snap.percent} aria-valuemin={0} aria-valuemax={100} aria-label="Processing progress">
        <div className={`h-full rounded-full transition-all duration-500 ${failed ? 'bg-red-500' : snap.status === 'done' ? 'bg-green-500' : 'bg-[var(--ss-accent)]'}`} style={{ width: `${snap.percent}%` }} />
      </div>
      <div className="mt-2 flex flex-wrap justify-between gap-2 text-sm">
        <span className="font-bold">{snap.percent}%</span>
        <span className="text-gray-400">
          Elapsed {formatDuration(snap.elapsed_seconds)}
          {snap.status !== 'done' && <> · about {formatDuration(snap.eta_seconds)} left (estimated)</>}
        </span>
      </div>

      <ol className="mt-4 space-y-1">
        {snap.stages.map((s) => (
          <li key={s.key} className={`flex items-center gap-2 text-sm ${s.state === 'active' ? 'font-semibold text-white' : s.state === 'done' ? 'text-green-300' : 'text-gray-500'}`}>
            <span aria-hidden>{s.state === 'done' ? '✓' : s.state === 'active' ? '●' : '○'}</span>
            {s.label}
            {s.state === 'active' && snap.stage === 'rendering' && snap.current_clip && snap.total_clips ? ` — clip ${snap.current_clip} of ${snap.total_clips}` : ''}
          </li>
        ))}
      </ol>

      {failed && snap.error && <p role="alert" className="mt-4 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">Failed: {snap.error}</p>}
      {snap.demo && <p className="mt-3 text-xs text-gray-500">Demo job — stages move only when you press “Advance one stage” below (real jobs move only when the worker reports real progress; nothing here is a fake timer).</p>}

      {snap.status === 'done' ? (
        <div className="mt-4 flex flex-wrap gap-3">
          <Link href={downloadHref ?? '/dashboard'} className="btn-primary justify-center">Download your Shorts ↓</Link>
        </div>
      ) : !terminal ? (
        <div className="mt-4 flex flex-wrap gap-3">
          {snap.demo && <button className="btn-primary justify-center" onClick={advance} disabled={busy}>{busy ? 'Advancing…' : 'Advance one stage (demo)'}</button>}
          <button className="btn-ghost" onClick={cancel} disabled={busy}>Cancel job</button>
        </div>
      ) : null}
      {error && <p role="alert" className="mt-3 text-sm text-red-300">{error}</p>}
    </div>
  );
}
