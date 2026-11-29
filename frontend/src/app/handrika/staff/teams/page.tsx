'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import { adminStaffTeams, adminStaffCreateTeam, adminStaffUpdateTeam, adminStaffDeleteTeam, adminStaffAddTeamMember, adminStaffRemoveTeamMember, STAFF_ALL_PERMISSIONS as ALL_PERMISSIONS, type StaffTeam } from '@/lib/api';

/** Admin staff teams: a team has a lead, members, and its own
 *  permissions — a member gets the union of their role's
 *  permissions and their teams' permissions. */
export default function AdminStaffTeams() {
  const [teams, setTeams] = useState<StaffTeam[]>([]);
  const [newId, setNewId] = useState('');
  const [newName, setNewName] = useState('');
  const [newLead, setNewLead] = useState('');
  const [addEmail, setAddEmail] = useState<Record<string, string>>({});
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  async function load() {
    try {
      const d = await adminStaffTeams();
      setTeams(d.teams);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load teams.');
    }
  }

  useEffect(() => { load(); }, []);

  async function create() {
    setError(''); setMessage('');
    try {
      await adminStaffCreateTeam({ id: newId, name: newName, lead_email: newLead || null });
      setMessage(`Team ${newName} created.`);
      setNewId(''); setNewName(''); setNewLead('');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not create the team.');
    }
  }

  async function togglePerm(team: StaffTeam, perm: string) {
    const perms = team.permissions.includes(perm) ? team.permissions.filter((p) => p !== perm) : [...team.permissions, perm];
    try {
      const d = await adminStaffUpdateTeam(team.id, { permissions: perms });
      setTeams((prev) => prev.map((t) => (t.id === team.id ? d.team : t)));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save.');
    }
  }

  return (
    <AdminShell active="staff-teams" title="Staff teams" description="Teams group staff by work — Customer Support, Finance, Managers and more.">
      {error && <p className="mb-3 text-sm text-red-400">{error}</p>}
      {message && <p className="mb-3 text-sm text-green-400">{message}</p>}
      <div className="mb-4 rounded-xl border border-[#23252c] bg-[#15161b] p-4">
        <h2 className="font-semibold">New team</h2>
        <div className="mt-2 flex flex-wrap gap-2">
          <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="id (e.g. support)" value={newId} onChange={(e) => setNewId(e.target.value)} />
          <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="Name" value={newName} onChange={(e) => setNewName(e.target.value)} />
          <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-2 text-sm" placeholder="Lead email (optional)" type="email" value={newLead} onChange={(e) => setNewLead(e.target.value)} />
          <button onClick={create} disabled={!newId || !newName} className="rounded-lg bg-[#c9f24b] text-black px-4 py-2 text-sm font-semibold disabled:opacity-50">Create team</button>
        </div>
      </div>
      <div className="space-y-3">
        {teams.map((t) => (
          <div key={t.id} className="rounded-xl border border-[#23252c] bg-[#15161b] p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <b>{t.name}</b>
              <span className="text-sm text-white/50">Lead: {t.lead_email ?? 'none'} — {t.member_emails.length} member(s)</span>
            </div>
            <div className="mt-2 flex flex-wrap gap-2">
              {t.member_emails.map((email) => (
                <span key={email} className="rounded-full border border-[#23252c] px-2 py-1 text-xs">
                  {email}
                  <button className="ml-2 text-red-400" onClick={async () => { try { const d = await adminStaffRemoveTeamMember(t.id, email); setTeams((prev) => prev.map((x) => (x.id === t.id ? d.team : x))); } catch (e) { setError(e instanceof Error ? e.message : 'Could not remove.'); } }}>x</button>
                </span>
              ))}
            </div>
            <div className="mt-2 flex gap-2">
              <input className="rounded-lg border border-[#23252c] bg-[var(--ss-canvas)] px-3 py-1 text-sm" placeholder="Add member email" value={addEmail[t.id] || ''} onChange={(e) => setAddEmail((a) => ({ ...a, [t.id]: e.target.value }))} />
              <button onClick={async () => { const email = (addEmail[t.id] || '').trim(); if (!email) return; try { const d = await adminStaffAddTeamMember(t.id, email); setTeams((prev) => prev.map((x) => (x.id === t.id ? d.team : x))); setAddEmail((a) => ({ ...a, [t.id]: '' })); } catch (e) { setError(e instanceof Error ? e.message : 'Could not add.'); } }} className="rounded-lg bg-[#c9f24b] text-black px-3 py-1 text-sm font-semibold">Add</button>
              <button onClick={async () => { if (!window.confirm(`Delete team ${t.name}?`)) return; try { await adminStaffDeleteTeam(t.id); await load(); } catch (e) { setError(e instanceof Error ? e.message : 'Could not delete.'); } }} className="rounded-lg border border-red-500/50 px-3 py-1 text-sm text-red-400">Delete team</button>
            </div>
            <div className="mt-2 flex flex-wrap gap-2">
              {ALL_PERMISSIONS.map((p) => (
                <label key={p} className="flex items-center gap-1 text-xs">
                  <input type="checkbox" checked={t.permissions.includes(p)} onChange={() => togglePerm(t, p)} /> {p}
                </label>
              ))}
            </div>
          </div>
        ))}
        {teams.length === 0 && <p className="text-sm text-white/50">No teams yet.</p>}
      </div>
    </AdminShell>
  );
}
