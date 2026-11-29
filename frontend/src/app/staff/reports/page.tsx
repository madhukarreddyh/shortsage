'use client';
import { useEffect, useState } from 'react';
import StaffShell from '@/components/StaffShell';
import { staffSubmitReport, staffMyReports, type StaffReport } from '@/lib/api';

/** Staff reports: daily / weekly / monthly — what was completed,
 *  what is pending, and why. The admin reviews them. */
export default function StaffReportsPage() {
  const [reports, setReports] = useState<StaffReport[]>([]);
  const [kind, setKind] = useState('daily');
  const [period, setPeriod] = useState(new Date().toISOString().slice(0, 10));
  const [completed, setCompleted] = useState('');
  const [pending, setPending] = useState('');
  const [notes, setNotes] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  async function load() {
    try {
      const d = await staffMyReports();
      setReports(d.reports);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load reports.');
    }
  }

  useEffect(() => { load(); }, []);

  async function submit() {
    setError(''); setMessage('');
    try {
      await staffSubmitReport({
        kind, period,
        completed: completed.split('\n').map((x) => x.trim()).filter(Boolean),
        pending: pending.split('\n').map((x) => x.trim()).filter(Boolean),
        notes,
      });
      setMessage('Report submitted.');
      setCompleted(''); setPending(''); setNotes('');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not submit the report.');
    }
  }

  return (
    <StaffShell active="reports">
      <h1 className="text-xl font-semibold">My reports</h1>
      {error && <p className="mt-2 text-sm text-red-400">{error}</p>}
      {message && <p className="mt-2 text-sm text-green-400">{message}</p>}
      <div className="mt-4 flex flex-col gap-3 rounded-xl border border-[#23252c] bg-[#15161b] p-4">
        <div className="flex flex-wrap gap-2">
          <select className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" value={kind} onChange={(e) => setKind(e.target.value)}>
            <option value="daily">Daily</option>
            <option value="weekly">Weekly</option>
            <option value="monthly">Monthly</option>
          </select>
          <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" value={period} onChange={(e) => setPeriod(e.target.value)} placeholder="2026-11-28" />
        </div>
        <label className="text-sm">What did you complete? (one item per line)
          <textarea className="mt-1 block w-full rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2" rows={3} value={completed} onChange={(e) => setCompleted(e.target.value)} />
        </label>
        <label className="text-sm">What is still pending, and why? (one item per line)
          <textarea className="mt-1 block w-full rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2" rows={2} value={pending} onChange={(e) => setPending(e.target.value)} />
        </label>
        <label className="text-sm">Notes
          <input className="mt-1 block w-full rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2" value={notes} onChange={(e) => setNotes(e.target.value)} />
        </label>
        <button onClick={submit} disabled={!completed.trim()} className="self-start rounded-lg bg-[#c9f24b] text-black px-4 py-2 text-sm font-semibold disabled:opacity-50">Submit report</button>
      </div>
      <div className="mt-4 space-y-2">
        {reports.map((r) => (
          <div key={r.id} className="rounded-xl border border-[#23252c] bg-[#15161b] p-3 text-sm">
            <b>{r.kind} — {r.period}</b> — {r.status}
            <p className="whitespace-pre-wrap text-white/70">{r.completed}</p>
            {r.pending && <p className="text-white/50">Pending: {r.pending}</p>}
            {r.review_comment && <p className="text-green-400">Admin: {r.review_comment}</p>}
          </div>
        ))}
        {reports.length === 0 && <p className="text-sm text-white/50">No reports yet.</p>}
      </div>
    </StaffShell>
  );
}
