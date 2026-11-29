'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import { adminStaffLeave, adminStaffLeaveCurrent, adminStaffLeaveReview, type StaffLeave } from '@/lib/api';

/** Admin leave: who is on leave now, pending requests to approve
 *  or reject (a reason is required to reject). */
export default function AdminStaffLeave() {
  const [leaves, setLeaves] = useState<StaffLeave[]>([]);
  const [onLeave, setOnLeave] = useState<StaffLeave[]>([]);
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  async function load() {
    try {
      const [l, c] = await Promise.all([adminStaffLeave(), adminStaffLeaveCurrent()]);
      setLeaves(l.leaves);
      setOnLeave(c.on_leave);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load leave.');
    }
  }

  useEffect(() => { load(); }, []);

  async function review(id: string, approve: boolean) {
    setError(''); setMessage('');
    try {
      await adminStaffLeaveReview(id, approve, notes[id] || '');
      setMessage(approve ? 'Leave approved.' : 'Leave rejected.');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save.');
    }
  }

  return (
    <AdminShell active="staff-leave" title="Staff leave" description="Approve or reject leave requests.">
      {error && <p className="mb-3 text-sm text-red-400">{error}</p>}
      {message && <p className="mb-3 text-sm text-green-400">{message}</p>}
      <h2 className="font-semibold">On leave now</h2>
      <div className="mt-2 space-y-1">
        {onLeave.map((l) => <p key={l.id} className="text-sm">{l.name} ({l.email}) — {l.from_date} to {l.to_date}</p>)}
        {onLeave.length === 0 && <p className="text-sm text-white/50">Nobody on leave now.</p>}
      </div>
      <h2 className="mt-4 font-semibold">All requests</h2>
      <div className="mt-2 space-y-2">
        {leaves.map((l) => (
          <div key={l.id} className="rounded-xl border border-[#23252c] bg-[#15161b] p-3 text-sm">
            <b>{l.name}</b> <span className="text-white/60">({l.email})</span> — {l.from_date} to {l.to_date} — <b>{l.status}</b>
            <p className="text-white/70">{l.reason}</p>
            {l.status === 'pending' && (
              <div className="mt-2 flex flex-wrap gap-2">
                <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-1" placeholder="Notes (needed to reject)" value={notes[l.id] || ''} onChange={(e) => setNotes((n) => ({ ...n, [l.id]: e.target.value }))} />
                <button onClick={() => review(l.id, true)} className="rounded-lg bg-[#c9f24b] text-black px-3 py-1 font-semibold">Approve</button>
                <button onClick={() => review(l.id, false)} disabled={!(notes[l.id] || '').trim()} className="rounded-lg border border-red-500/50 px-3 py-1 text-red-400 disabled:opacity-50">Reject</button>
              </div>
            )}
          </div>
        ))}
        {leaves.length === 0 && <p className="text-sm text-white/50">No leave requests yet.</p>}
      </div>
    </AdminShell>
  );
}
