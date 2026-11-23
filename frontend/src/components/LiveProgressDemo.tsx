'use client';
import { useState } from 'react';
import LiveProgress from '@/components/LiveProgress';
import { createDemoJob } from '@/lib/api';

/** Dashboard demo: start a demo job and watch it live. Demo jobs move
 *  only when the user presses "Advance one stage" — real jobs move only
 *  when the worker reports real progress. */
export default function LiveProgressDemo() {
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function start() {
    setBusy(true); setError('');
    try {
      const job = await createDemoJob('Demo video — my first long video', undefined, 900, 500);
      setJobId(job.id);
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not start the demo job.'); }
    setBusy(false);
  }

  if (jobId) return <LiveProgress jobId={jobId} downloadHref="/dashboard" />;
  return (
    <div>
      <p className="mt-2 text-gray-400">Watch a video process live — every real stage, the true percent, elapsed time and estimated time left. No fake progress: the bar only moves when real work finishes.</p>
      <button className="btn-primary mt-4 justify-center" onClick={start} disabled={busy}>{busy ? 'Starting…' : 'Start a live demo job'}</button>
      {error && <p role="alert" className="mt-3 text-sm text-red-300">{error}</p>}
    </div>
  );
}
