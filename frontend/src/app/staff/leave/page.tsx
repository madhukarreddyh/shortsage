'use client';
import { useEffect, useState } from 'react';
import StaffShell from '@/components/StaffShell';
import { staffRequestLeave, staffMyLeave, type StaffLeave } from '@/lib/api';

/** Staff leave: request leave, see my requests and their status. */
export default function StaffLeavePage() {
  const [leaves, setLeaves] = useState<StaffLeave[]>([]);
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  async function load() {
    try {
      const d = await staffMyLeave();
      setLeaves(d.leave);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load leave.');
    }
  }

  useEffect(() => { load(); }, []);

  async function submit() {
    setError(''); setMessage('');
    try {
      await staffRequestLeave({ from_date: from, to_date: to, reason });
      setMessage('Leave requested.');
      setFrom(''); setTo(''); setReason('');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not request leave.');
    }
  }

  return (
    <StaffShell active="leave">
      <h1 className="text-xl font-semibold">Leave</h1>
      {error && <p className="mt-2 text-sm text-red-400">{error}</p>}
      {message && <p className="mt-2 text-sm text-green-400">{message}</p>}
      <div className="mt-4 flex flex-wrap gap-2 rounded-xl border border-[#23252c] bg-[#15161b] p-4">
        <label className="text-sm">From <input type="date" className="mt-1 block rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
        <label className="text-sm">To <input type="date" className="mt-1 block rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2" value={to} onChange={(e) => setTo(e.target.value)} /></label>
        <label className="text-sm flex-1">Reason <input className="mt-1 block w-full rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2" value={reason} onChange={(e) => setReason(e.target.value)} /></label>
        <button onClick={submit} disabled={!from || !to || !reason.trim()} className="self-end rounded-lg bg-[#c9f24b] text-black px-4 py-2 text-sm font-semibold disabled:opacity-50">Request leave</button>
      </div>
      <div className="mt-4 space-y-2">
        {leaves.map((l) => (
          <div key={l.id} className="rounded-xl border border-[#23252c] bg-[#15161b] p-3 text-sm">
            <b>{l.from_date} to {l.to_date}</b> — {l.status}
            <p className="text-white/60">{l.reason}{l.reviewer_notes ? ` — admin: ${l.reviewer_notes}` : ''}</p>
          </div>
        ))}
        {leaves.length === 0 && <p className="text-sm text-white/50">No leave requests yet.</p>}
      </div>
    </StaffShell>
  );
}
