'use client';
import { useCallback, useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  adminBanUser, adminListUsers, adminUnbanUser, getAdminSession, type AdminUser, type AdminUsersStats,
} from '@/lib/api';

const PAGE_SIZE = 20;

/** Admin — users dashboard. Every number comes from the live
 *  GET /api/admin/users response: stat cards from `stats`, the table
 *  from the paginated `users` list, search via the API `search`
 *  param. No hardcoded counts, no sample data. Ban/unban (Part 6)
 *  call the admin endpoints — a ban always asks for the reason
 *  first, because the server refuses a ban without one. */
export default function AdminUsers() {
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [stats, setStats] = useState<AdminUsersStats | null>(null);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [search, setSearch] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [message, setMessage] = useState('');
  // Ban flow: which user's Ban button was pressed + the reason the
  // admin typed. The server refuses a ban without a reason (422),
  // so Confirm stays disabled until one is entered.
  const [banTarget, setBanTarget] = useState('');
  const [banReason, setBanReason] = useState('');
  const [busy, setBusy] = useState(false);

  // Debounce the search box so typing does not fire a request per keystroke.
  useEffect(() => {
    const t = setTimeout(() => setDebouncedSearch(search.trim()), 400);
    return () => clearTimeout(t);
  }, [search]);

  const load = useCallback(async (pageOffset: number, q: string) => {
    setLoading(true);
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      const data = await adminListUsers(session.token, { limit: PAGE_SIZE, offset: pageOffset, search: q || undefined });
      setUsers(data.users);
      setStats(data.stats);
      setTotal(data.total);
      setOffset(data.offset);
      setError('');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load users.');
    }
    setLoading(false);
  }, []);

  // New search starts back at page one.
  useEffect(() => { load(0, debouncedSearch); }, [debouncedSearch, load]);

  async function ban(email: string) {
    const reason = banReason.trim();
    if (!reason) { setError('A ban reason is required — say why this account is being banned.'); return; }
    setBusy(true); setError(''); setMessage('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      await adminBanUser(session.token, email, reason);
      setMessage(`Banned ${email}. They can no longer sign in or call the API until unbanned.`);
      setBanTarget(''); setBanReason('');
      await load(offset, debouncedSearch);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Ban failed.');
    }
    setBusy(false);
  }

  async function unban(email: string) {
    setBusy(true); setError(''); setMessage('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      await adminUnbanUser(session.token, email);
      setMessage(`Unbanned ${email}. The account works again — sign-in and API calls are restored.`);
      await load(offset, debouncedSearch);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Unban failed.');
    }
    setBusy(false);
  }

  const page = Math.floor(offset / PAGE_SIZE) + 1;
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));

  return (
    <AdminShell active="users" title="Users" description="Every real account, with plan, status, storage and credits — all from the server.">
      <p className="mt-2 text-gray-400">
        Users come from Supabase Auth, joined server-side with their plan, anti-cheat status, ban status, on-disk storage and credit balance. Search filters by email on the server.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      {stats && (
        <section className="mt-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <div className="card p-5">
            <p className="text-sm text-gray-400">Total users</p>
            <p className="mt-1 text-3xl font-bold tabular-nums">{stats.total}</p>
          </div>
          <div className="card p-5">
            <p className="text-sm text-gray-400">VIP users (paid plan)</p>
            <p className="mt-1 text-3xl font-bold tabular-nums">{stats.vip}</p>
          </div>
          <div className="card p-5">
            <p className="text-sm text-gray-400">Free users (Starter)</p>
            <p className="mt-1 text-3xl font-bold tabular-nums">{stats.free}</p>
          </div>
          <div className="card p-5">
            <p className="text-sm text-gray-400">Banned users</p>
            <p className="mt-1 text-3xl font-bold tabular-nums">{stats.banned}</p>
            {stats.blocked > 0 && <p className="mt-1 text-sm text-amber-300">{stats.blocked} temporarily blocked</p>}
          </div>
        </section>
      )}

      <section className="card mt-6 p-5">
        <h2 className="text-xl font-bold">All users ({total})</h2>
        <input id="users-search" className="input mt-4" type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search by email" autoComplete="off" />
        {loading && <p className="mt-4 text-sm text-gray-400">Loading…</p>}
        {!loading && users.length === 0 && <p className="mt-4 text-sm text-gray-400">No users match.</p>}
        {users.length > 0 && (
          <table className="mt-4 w-full text-sm">
            <thead>
              <tr className="text-left text-xs uppercase tracking-wide text-gray-500">
                <th className="py-2 pr-3">Email</th>
                <th className="py-2 pr-3">Plan</th>
                <th className="py-2 pr-3">Status</th>
                <th className="py-2 pr-3">Storage used</th>
                <th className="py-2 pr-3">Credits left</th>
                <th className="py-2 pr-3">Joined</th>
                <th className="py-2">Action</th>
              </tr>
            </thead>
            <tbody>
              {users.map((u) => (
                <tr key={u.email} className="border-t border-[#262B3D]">
                  <td className="py-2 pr-3 font-semibold">{u.email}</td>
                  <td className="py-2 pr-3">{u.plan_name}</td>
                  <td className="py-2 pr-3">
                    <span className={u.status === 'active' ? 'text-green-300' : u.status === 'blocked' ? 'text-amber-300' : 'text-red-300'}>
                      {u.status}
                    </span>
                  </td>
                  <td className="py-2 pr-3 tabular-nums">{u.storage_used}</td>
                  <td className="py-2 pr-3 tabular-nums">{Math.floor(u.credits_balance.minutes_remaining)} min · {u.credits_balance.clips_remaining} clips</td>
                  <td className="py-2 pr-3">{u.joined_at ? new Date(u.joined_at).toLocaleDateString() : '—'}</td>
                  <td className="py-2">
                    {u.status === 'banned' ? (
                      <button type="button" className="btn-primary px-3 py-1 text-xs" disabled={busy} onClick={() => unban(u.email)}>
                        Unban
                      </button>
                    ) : (
                      <button type="button" className="rounded-lg border border-red-500/40 px-3 py-1 text-xs text-red-300 hover:bg-red-500/10" disabled={busy} onClick={() => { setBanTarget(u.email); setBanReason(''); setError(''); setMessage(''); }}>
                        Ban
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {banTarget && (
          <div className="mt-4 rounded-lg border border-red-500/40 bg-red-500/5 p-4">
            <p className="text-sm font-semibold">Ban {banTarget}?</p>
            <p className="mt-1 text-sm text-gray-400">A banned account cannot sign in or call the API until an admin unbans it. The reason is shown to the user, so write it plainly.</p>
            <label className="label mt-3" htmlFor="ban-reason">Reason (required)</label>
            <input id="ban-reason" className="input" value={banReason} onChange={(e) => setBanReason(e.target.value)} placeholder="e.g. Repeated spam uploads" autoFocus />
            <div className="mt-3 flex gap-2">
              <button type="button" className="rounded-lg bg-red-600 px-4 py-2 text-sm font-semibold text-white hover:bg-red-500 disabled:opacity-50" disabled={busy || !banReason.trim()} onClick={() => ban(banTarget)}>
                Confirm ban
              </button>
              <button type="button" className="btn-ghost" disabled={busy} onClick={() => { setBanTarget(''); setBanReason(''); }}>
                Cancel
              </button>
            </div>
          </div>
        )}
        {pageCount > 1 && (
          <div className="mt-4 flex items-center gap-3 text-sm">
            <button type="button" className="btn-primary" disabled={offset === 0 || loading} onClick={() => load(offset - PAGE_SIZE, debouncedSearch)}>Previous</button>
            <span className="text-gray-400">Page {page} of {pageCount}</span>
            <button type="button" className="btn-primary" disabled={offset + PAGE_SIZE >= total || loading} onClick={() => load(offset + PAGE_SIZE, debouncedSearch)}>Next</button>
          </div>
        )}
      </section>
    </AdminShell>
  );
}
