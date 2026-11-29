'use client';
import { useEffect, useState } from 'react';
import StaffShell from '@/components/StaffShell';
import { staffCheckIn, staffCheckOut, staffMyAttendance, type StaffAttendance } from '@/lib/api';

/** Staff attendance: check in / check out for my shift, and my
 *  own history for the month. Late = after shift start + 15 min;
 *  less than half the shift = half day. */
export default function StaffAttendancePage() {
  const [records, setRecords] = useState<StaffAttendance[]>([]);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  async function load() {
    try {
      const d = await staffMyAttendance();
      setRecords(d.records);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load attendance.');
    }
  }

  useEffect(() => { load(); }, []);

  async function checkIn() {
    setError(''); setMessage('');
    try {
      const d = await staffCheckIn();
      setMessage(`Checked in (${d.record.status}).`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not check in.');
    }
  }

  async function checkOut() {
    setError(''); setMessage('');
    try {
      const d = await staffCheckOut();
      setMessage(`Checked out — ${d.record.minutes_worked ?? 0} minutes worked (${d.record.status}).`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not check out.');
    }
  }

  return (
    <StaffShell active="attendance">
      <h1 className="text-xl font-semibold">Attendance</h1>
      {error && <p className="mt-2 text-sm text-red-400">{error}</p>}
      {message && <p className="mt-2 text-sm text-green-400">{message}</p>}
      <div className="mt-4 flex gap-2">
        <button onClick={checkIn} className="rounded-lg bg-[#c9f24b] text-black px-4 py-2 text-sm font-semibold">Check in</button>
        <button onClick={checkOut} className="rounded-lg border border-[#23252c] px-4 py-2 text-sm font-semibold">Check out</button>
      </div>
      <div className="mt-4 space-y-2">
        {records.map((r) => (
          <div key={r.id} className="rounded-xl border border-[#23252c] bg-[#15161b] p-3 text-sm">
            <b>{r.date}</b> — {r.shift} — {r.status}
            <span className="text-white/60"> — in {new Date(r.check_in).toLocaleTimeString()}{r.check_out ? `, out ${new Date(r.check_out).toLocaleTimeString()}` : ', still working'}{r.minutes_worked != null ? `, ${r.minutes_worked} minutes` : ''}</span>
          </div>
        ))}
        {records.length === 0 && <p className="text-sm text-white/50">No attendance records yet.</p>}
      </div>
    </StaffShell>
  );
}
