'use client';
import { useEffect, useState } from 'react';
import StaffShell from '@/components/StaffShell';
import { staffListUsers, staffUnbanUser, staffRemoveUser } from '@/lib/api';

/** Staff users: see users, unban them, remove them. Staff can
 *  NEVER ban — the ban button does not exist here and the server
 *  rejects any ban attempt from a staff token. */
export default function StaffUsersPage() {
  const [q, setQ] = useState('');
  const [users, setUsers] = useState<{ email: string; plan_slug: string; created_at: string; banned: boolean; suspended: boolean }[]>([]);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  async function load() {
    try {
      const d = await staffListUsers(q || undefined);
      setUsers(d.users);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load users.');
    }
  }

  useEffect(() => { load(); }, []);

  async function unban(email: string) {
    setError(''); setMessage('');
    try {
      await staffUnbanUser(email);
      setMessage(`Unbanned ${email}.`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not unban.');
    }
  }

  async function remove(email: string) {
    if (!window.confirm(`Remove ${email}? Their account will be deleted. This cannot be undone.`)) return;
    setError(''); setMessage('');
    try {
      await staffRemoveUser(email);
      setMessage(`Removed ${email}.`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not remove.');
    }
  }

  return (
    <StaffShell active="users">
      <h1 className="text-xl font-semibold">Users</h1>
      <p className="mt-1 text-sm text-white/60">You can unban and remove users. Only the Super Admin can ban.</p>
      {error && <p className="mt-2 text-sm text-red-400">{error}</p>}
      {message && <p className="mt-2 text-sm text-green-400">{message}</p>}
      <div className="mt-4 flex gap-2">
        <input className="rounded-lg border border-[#23252c] bg-[#15161b] px-3 py-2 text-sm" placeholder="Search email..." value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') load(); }} />
        <button onClick={load} className="rounded-lg border border-[#23252c] px-3 py-2 text-sm">Search</button>
      </div>
      <div className="mt-4 space-y-2">
        {users.map((u) => (
          <div key={u.email} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[#23252c] bg-[#15161b] p-3 text-sm">
            <div>
              <b>{u.email}</b> <span className="text-white/60">— {u.plan_slug}</span>
              {u.banned && <span className="ml-2 text-red-400">Banned</span>}
              {u.suspended && <span className="ml-2 text-yellow-400">Suspended</span>}
            </div>
            <div className="flex gap-2">
              {u.banned && <button onClick={() => unban(u.email)} className="rounded-lg bg-[#c9f24b] text-black px-3 py-1 text-sm font-semibold">Unban</button>}
              <button onClick={() => remove(u.email)} className="rounded-lg border border-red-500/50 px-3 py-1 text-sm text-red-400">Remove</button>
            </div>
          </div>
        ))}
        {users.length === 0 && <p className="text-sm text-white/50">No users found.</p>}
      </div>
    </StaffShell>
  );
}
