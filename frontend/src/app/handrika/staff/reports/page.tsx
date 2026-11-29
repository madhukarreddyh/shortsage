'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import { adminStaffReports, adminStaffReportReview, type StaffReport } from '@/lib/api';

/** Admin staff reports: daily / weekly / monthly reports from
 *  every member, with review notes. */
export default function AdminStaffReports() {
  const [reports, setReports] = useState<StaffReport[]>([]);
  const [filter, setFilter] = useState('');
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  async function load() {
    try {
      const d = await adminStaffReports(filter || undefined);
      setReports(d.reports);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load reports.');
    }
  }

  useEffect(() => { load(); }, [filter]);

  async function review(id: string) {
    setError(''); setMessage('');
    try {
      await adminStaffReportReview(id, notes[id] || '');
      setMessage('Report reviewed.');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save.');
    }
  }

  return (
    <AdminShell active="staff-reports" title="Staff reports" description="Daily, weekly and monthly work reports.">
      {error && <p className="mb-3 text-sm text-red-400">{error}</p>}
      {message && <p className="mb-3 text-sm text-green-400">{message}</p>}
      <div className="mb-4 flex gap-2">
        {['', 'daily', 'weekly', 'monthly'].map((f) => (
          <button key={f} onClick={() => setFilter(f)} className={`rounded-lg px-3 py-1 text-sm ${filter === f ? 'bg-[#c9f24b] text-black font-semibold' : 'border border-[#23252c]'}`}>
            {f === '' ? 'All' : f}
          </button>
        ))}
      </div>
      <div className="space-y-3">
        {reports.map((r) => (
          <div key={r.id} className="rounded-xl border border-[#23252c] bg-[#15161b] p-4 text-sm">
            <b>{r.name}</b> <span className="text-white/60">({r.email})</span> — {r.kind} {r.period} — <b>{r.status}</b>
            <p className="mt-1 whitespace-pre-wrap text-white/70">{r.completed}</p>
            {r.pending && <p className="text-white/50">Pending: {r.pending}</p>}
            {r.notes && <p className="text-white/50">Notes: {r.notes}</p>}
            {r.review_comment && <p className="text-green-400">Reviewed: {r.review_comment}</p>}
            {r.status === 'submitted' && (
              <div className="mt-2 flex gap-2">
                <input className="min-w-0 flex-1 rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-1" placeholder="Review notes" value={notes[r.id] || ''} onChange={(e) => setNotes((n) => ({ ...n, [r.id]: e.target.value }))} />
                <button onClick={() => review(r.id)} className="rounded-lg bg-[#c9f24b] text-black px-3 py-1 font-semibold">Mark reviewed</button>
              </div>
            )}
          </div>
        ))}
        {reports.length === 0 && <p className="text-sm text-white/50">No reports yet.</p>}
      </div>
    </AdminShell>
  );
}
