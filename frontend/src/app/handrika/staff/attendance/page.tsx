'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import { adminStaffAttendanceDaily, adminStaffPresence, type StaffAttendance } from '@/lib/api';

/** Admin attendance: live online/offline per member with their
 *  shift, plus today's check-ins and who is absent. */
export default function AdminStaffAttendance() {
  const [date, setDate] = useState(new Date().toISOString().slice(0, 10));
  const [records, setRecords] = useState<StaffAttendance[]>([]);
  const [absent, setAbsent] = useState<{ email: string; name: string; shift: string; status: string }[]>([]);
  const [presence, setPresence] = useState<{ email: string; name: string; online: boolean; shift: string | null }[]>([]);
  const [error, setError] = useState('');

  async function load() {
    try {
      const [d, p] = await Promise.all([adminStaffAttendanceDaily(date), adminStaffPresence()]);
      setRecords(d.records);
      setAbsent(d.absent);
      setPresence(p.members.map((m) => ({ email: m.email, name: m.name, online: m.online, shift: m.shift })));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load attendance.');
    }
  }

  useEffect(() => { load(); }, [date]);

  return (
    <AdminShell active="staff-attendance" title="Staff attendance" description="Who is online now, who checked in, who is absent.">
      {error && <p className="mb-3 text-sm text-red-400">{error}</p>}
      <div className="mb-4">
        <label className="text-sm">Date <input type="date" className="rounded-lg border border-[#23252c] bg-[#15161b] px-3 py-2" value={date} onChange={(e) => setDate(e.target.value)} /></label>
      </div>
      <h2 className="font-semibold">Live now</h2>
      <div className="mt-2 space-y-1">
        {presence.map((p) => (
          <p key={p.email} className="text-sm">{p.name} ({p.email}) — {p.online ? <span className="text-green-400">online</span> : 'offline'} — shift {p.shift ?? 'not set'}</p>
        ))}
      </div>
      <h2 className="mt-4 font-semibold">Checked in ({date})</h2>
      <div className="mt-2 space-y-1">
        {records.map((r) => (
          <p key={r.id} className="text-sm">{r.name} — {r.status} — in {new Date(r.check_in).toLocaleTimeString()}{r.check_out ? `, out ${new Date(r.check_out).toLocaleTimeString()}` : ''}{r.minutes_worked != null ? `, ${r.minutes_worked} min` : ''}</p>
        ))}
        {records.length === 0 && <p className="text-sm text-white/50">Nobody checked in.</p>}
      </div>
      <h2 className="mt-4 font-semibold">Absent</h2>
      <div className="mt-2 space-y-1">
        {absent.map((a) => (
          <p key={a.email} className="text-sm">{a.name} ({a.email}) — shift {a.shift ?? 'not set'}</p>
        ))}
        {absent.length === 0 && <p className="text-sm text-white/50">Nobody absent.</p>}
      </div>
    </AdminShell>
  );
}
