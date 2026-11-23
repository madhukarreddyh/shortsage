'use client';
import AdminShell from '@/components/AdminShell';
import { useState } from 'react';
import { adminFetchStorageOverview, type AdminStorageOverview } from '@/lib/api';

/** Same units as the backend's human_bytes (1024-based). Display only —
 *  every number on this page comes from GET /api/admin/storage/overview,
 *  computed live server-side; nothing here is calculated from a client
 *  guess and no sample numbers exist anywhere on the page. */
function humanBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

export default function AdminStorage() {
  const [token, setToken] = useState('');
  const [overview, setOverview] = useState<AdminStorageOverview | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [search, setSearch] = useState('');

  async function load() {
    // No typed token needed when signed in: the API layer falls back
    // to the admin session token from /handrika/login.
    setBusy(true); setError(''); setMessage('');
    try {
      setOverview(await adminFetchStorageOverview(token.trim()));
      setMessage('Loaded live numbers from the server.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load.');
      setOverview(null);
    }
    setBusy(false);
  }

  const q = search.trim().toLowerCase();
  const users = overview?.users.filter((u) => !q || u.email.toLowerCase().includes(q)) ?? [];

  return (
    <AdminShell active="storage" title="Storage" description="Live system-wide storage — totals and per-user usage, computed from disk on every load.">
      <p className="mt-2 text-gray-400">Every number below is computed live by the server from the files on disk — totals are the sum of the per-user rows, and a project added or deleted moves the numbers on the next load. Users at or over their plan limit are highlighted: they cannot upload or render until they free space or upgrade.</p>

      <div className="card mt-6 p-5">
        <label className="label" htmlFor="admin-token">Admin token</label>
        <div className="flex flex-col gap-3 sm:flex-row">
          <input id="admin-token" type="password" className="input flex-1" value={token} onChange={(e) => setToken(e.target.value)} placeholder="ADMIN_TOKEN from backend .env" autoComplete="off" />
          <button className="btn-primary justify-center" onClick={load} disabled={busy}>{busy ? 'Loading…' : 'Load'}</button>
        </div>
        {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
        {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
      </div>

      {overview && (
        <>
          <section className="mt-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <div className="card p-5">
              <p className="text-xs uppercase tracking-wide text-gray-500">Total used</p>
              <p className="mt-1 text-2xl font-bold tabular-nums">{humanBytes(overview.total_used_bytes)}</p>
              <p className="mt-1 text-sm text-gray-400">of {humanBytes(overview.total_limit_bytes)} total limit ({overview.total_percent_used.toFixed(2)}%)</p>
            </div>
            <div className="card p-5">
              <p className="text-xs uppercase tracking-wide text-gray-500">Users</p>
              <p className="mt-1 text-2xl font-bold tabular-nums">{overview.user_count}</p>
              <p className="mt-1 text-sm text-gray-400">subscription records + project owners</p>
            </div>
            <div className="card p-5">
              <p className="text-xs uppercase tracking-wide text-gray-500">Storage full</p>
              <p className={`mt-1 text-2xl font-bold tabular-nums ${overview.storage_full_count > 0 ? 'text-red-300' : ''}`}>{overview.storage_full_count}</p>
              <p className="mt-1 text-sm text-gray-400">users at or over their plan limit</p>
            </div>
            <div className="card p-5">
              <p className="text-xs uppercase tracking-wide text-gray-500">Auto-delete sweeper</p>
              <p className="mt-1 text-2xl font-bold">{overview.sweeper.enabled ? 'On' : 'Off'}</p>
              <p className="mt-1 text-sm text-gray-400">
                every {overview.sweeper.interval_hours}h · last sweep:{' '}
                {overview.last_sweep?.at ? new Date(overview.last_sweep.at).toLocaleString() : 'never'}
              </p>
            </div>
          </section>

          {overview.last_sweep && (
            <p className="mt-4 text-sm text-gray-400">Last sweep ({overview.last_sweep.event}): {overview.last_sweep.detail}</p>
          )}

          <section className="card mt-6 p-5">
            <h2 className="text-xl font-bold">Per-user storage ({overview.users.length})</h2>
            <input id="storage-search" className="input mt-4" type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search by email" autoComplete="off" />
            {users.length === 0 && <p className="mt-4 text-sm text-gray-400">No users match.</p>}
            {users.length > 0 && (
              <div className="overflow-x-auto">
                <table className="mt-4 w-full text-sm">
                  <thead>
                    <tr className="text-left text-xs uppercase tracking-wide text-gray-500">
                      <th className="py-2 pr-3">Email</th>
                      <th className="py-2 pr-3">Plan</th>
                      <th className="py-2 pr-3">Used</th>
                      <th className="py-2 pr-3">Limit</th>
                      <th className="py-2 pr-3">% used</th>
                      <th className="py-2 pr-3">Projects</th>
                      <th className="py-2">Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {users.map((u) => (
                      <tr key={u.email} className={`border-t border-[#262B3D] ${u.storage_full ? 'bg-red-500/10' : ''}`}>
                        <td className="py-2 pr-3 font-semibold">{u.email}</td>
                        <td className="py-2 pr-3">{u.plan_name}</td>
                        <td className="py-2 pr-3 tabular-nums">{humanBytes(u.used_bytes)}</td>
                        <td className="py-2 pr-3 tabular-nums">{humanBytes(u.limit_bytes)}</td>
                        <td className="py-2 pr-3 tabular-nums">{u.percent_used.toFixed(2)}%</td>
                        <td className="py-2 pr-3 tabular-nums">{u.project_count}</td>
                        <td className="py-2">
                          {u.storage_full
                            ? <span className="font-semibold text-red-300">Storage full</span>
                            : <span className="text-green-300">OK</span>}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <p className="mt-3 text-xs text-gray-500">Totals above are the sums of these rows. Limits come from each user&apos;s current plan — an admin plan change takes effect on the next load.</p>
          </section>
        </>
      )}
    </AdminShell>
  );
}
