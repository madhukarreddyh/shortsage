'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import { adminStaffActivities, type StaffActivity } from '@/lib/api';

/** Admin staff activities: everything staff did — sign-ins,
 *  check-ins, leave, reports, complaints, salary changes. */
export default function AdminStaffActivities() {
  const [activities, setActivities] = useState<StaffActivity[]>([]);
  const [email, setEmail] = useState('');
  const [error, setError] = useState('');

  async function load() {
    try {
      const d = await adminStaffActivities(email || undefined);
      setActivities(d.activities);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load activities.');
    }
  }

  useEffect(() => { load(); }, []);

  return (
    <AdminShell active="staff-activities" title="Staff activities" description="A log of staff actions.">
      {error && <p className="mb-3 text-sm text-red-400">{error}</p>}
      <div className="mb-4 flex gap-2">
        <input className="rounded-lg border border-[#23252c] bg-[#15161b] px-3 py-2 text-sm" placeholder="Filter by member email" value={email} onChange={(e) => setEmail(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') load(); }} />
        <button onClick={load} className="rounded-lg border border-[#23252c] px-3 py-2 text-sm">Filter</button>
      </div>
      <div className="space-y-1">
        {activities.map((a) => (
          <p key={a.id} className="text-sm">
            <span className="text-white/50">{new Date(a.at).toLocaleString()}</span> — <b>{a.email}</b> — {a.action} — {a.detail}
          </p>
        ))}
        {activities.length === 0 && <p className="text-sm text-white/50">No activities yet.</p>}
      </div>
    </AdminShell>
  );
}
