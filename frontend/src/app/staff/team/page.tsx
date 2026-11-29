'use client';
import { useEffect, useState } from 'react';
import StaffShell from '@/components/StaffShell';
import { staffMyTeam, type StaffTeam, type StaffMember, type StaffReport, type StaffAttendance } from '@/lib/api';

/** My team (team leads only): members, today's attendance, and
 *  the team's latest reports. */
export default function StaffTeamPage() {
  const [team, setTeam] = useState<StaffTeam | null>(null);
  const [members, setMembers] = useState<StaffMember[]>([]);
  const [reports, setReports] = useState<StaffReport[]>([]);
  const [attendance, setAttendance] = useState<StaffAttendance[]>([]);
  const [error, setError] = useState('');

  useEffect(() => {
    staffMyTeam().then((d) => {
      setTeam(d.team);
      setMembers(d.members);
      setReports(d.reports);
      setAttendance(d.attendance_today);
    }).catch((e) => setError(e instanceof Error ? e.message : 'Could not load your team.'));
  }, []);

  return (
    <StaffShell active="team">
      <h1 className="text-xl font-semibold">My team</h1>
      {error && <p className="mt-2 text-sm text-red-400">{error}</p>}
      {!team ? (
        <p className="mt-4 text-sm text-white/60">You are not a team lead. Ask the admin to make you the lead of a team.</p>
      ) : (
        <div className="mt-4 space-y-4">
          <div className="rounded-xl border border-[#23252c] bg-[#15161b] p-4">
            <h2 className="font-semibold">{team.name}</h2>
            <p className="text-sm text-white/60">{team.description}</p>
            <h3 className="mt-3 font-semibold">Members</h3>
            {members.map((m) => (
              <p key={m.email} className="text-sm">{m.name} ({m.email}) — {m.role_name} — {m.online ? 'online' : 'offline'} — shift {m.shift ?? 'not set'}</p>
            ))}
          </div>
          <div className="rounded-xl border border-[#23252c] bg-[#15161b] p-4">
            <h3 className="font-semibold">Today&apos;s attendance</h3>
            {attendance.map((a) => (
              <p key={a.id} className="text-sm">{a.name} — {a.status} — in {new Date(a.check_in).toLocaleTimeString()}</p>
            ))}
            {attendance.length === 0 && <p className="text-sm text-white/50">Nobody checked in yet today.</p>}
          </div>
          <div className="rounded-xl border border-[#23252c] bg-[#15161b] p-4">
            <h3 className="font-semibold">Latest reports</h3>
            {reports.map((r) => (
              <div key={r.id} className="mt-2 text-sm">
                <b>{r.name} — {r.kind} {r.period}</b>
                <p className="whitespace-pre-wrap text-white/70">{r.completed}</p>
              </div>
            ))}
            {reports.length === 0 && <p className="text-sm text-white/50">No reports yet.</p>}
          </div>
        </div>
      )}
    </StaffShell>
  );
}
