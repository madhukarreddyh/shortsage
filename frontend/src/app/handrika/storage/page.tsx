'use client';
import AdminShell from '@/components/AdminShell';
import { useEffect, useState } from 'react';
import {
  adminFetchStorageOverview, adminFetchR2, adminUpdateR2, adminClearR2,
  adminTestR2, type AdminStorageOverview, type R2Settings,
} from '@/lib/api';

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
  const [overview, setOverview] = useState<AdminStorageOverview | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [search, setSearch] = useState('');
  const [r2, setR2] = useState<R2Settings | null>(null);
  const [r2Note, setR2Note] = useState('');
  const [r2Reachable, setR2Reachable] = useState<boolean | null>(null);
  const [r2Account, setR2Account] = useState('');
  const [r2KeyId, setR2KeyId] = useState('');
  const [r2Secret, setR2Secret] = useState('');
  const [r2Bucket, setR2Bucket] = useState('');

  async function loadR2() {
    try {
      const s = await adminFetchR2();
      setR2(s);
      setR2Note(s.storage.note);
      setR2Reachable(s.storage.r2_reachable);
    } catch (e) {
      setR2Note(e instanceof Error ? e.message : 'Could not load R2 settings.');
    }
  }

  async function saveR2() {
    setBusy(true); setError(''); setMessage('');
    try {
      const s = await adminUpdateR2({
        R2_ACCOUNT_ID: r2Account || undefined,
        R2_ACCESS_KEY_ID: r2KeyId || undefined,
        R2_SECRET_ACCESS_KEY: r2Secret || undefined,
        R2_BUCKET: r2Bucket || undefined,
      });
      setR2(s); setR2Account(''); setR2KeyId(''); setR2Secret(''); setR2Bucket('');
      setMessage('R2 settings saved (stored encrypted, never shown back). Reloading status…');
      await loadR2();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save R2 settings.');
    }
    setBusy(false);
  }

  async function testR2() {
    setBusy(true); setError(''); setMessage('');
    try {
      const t = await adminTestR2();
      setR2Reachable(t.reachable);
      setMessage(t.reachable ? `R2 bucket ${t.bucket ?? ''} is reachable.` : `R2 bucket is NOT reachable: ${t.error ?? 'unknown error'}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'R2 test failed.');
    }
    setBusy(false);
  }

  async function clearR2() {
    setBusy(true); setError(''); setMessage('');
    try {
      const s = await adminClearR2();
      setR2(s);
      setMessage('Stored R2 credentials deleted. (Environment variables, if any, still apply.)');
      await loadR2();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not clear R2 settings.');
    }
    setBusy(false);
  }

  async function load() {
    setBusy(true); setError(''); setMessage('');
    try {
      setOverview(await adminFetchStorageOverview());
      setMessage('Loaded live numbers from the server.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load.');
      setOverview(null);
    }
    setBusy(false);
  }

  useEffect(() => { load(); loadR2(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);


  const q = search.trim().toLowerCase();
  const users = overview?.users.filter((u) => !q || u.email.toLowerCase().includes(q)) ?? [];

  return (
    <AdminShell active="storage" title="Storage" description="Live system-wide storage — totals and per-user usage, computed from disk on every load.">
      <p className="mt-2 text-[var(--ss-muted)]">Every number below is computed live by the server from the files on disk — totals are the sum of the per-user rows, and a project added or deleted moves the numbers on the next load. Users at or over their plan limit are highlighted: they cannot upload or render until they free space or upgrade.</p>

      <div className="card mt-6 p-5">
        {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
        {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
      </div>

      {overview && (
        <>
          <section className="mt-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <div className="card p-5">
              <p className="text-xs uppercase tracking-wide text-[var(--ss-faint)]">Total used</p>
              <p className="mt-1 stat-num tabular-nums">{humanBytes(overview.total_used_bytes)}</p>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">of {humanBytes(overview.total_limit_bytes)} total limit ({overview.total_percent_used.toFixed(2)}%)</p>
            </div>
            <div className="card p-5">
              <p className="text-xs uppercase tracking-wide text-[var(--ss-faint)]">Users</p>
              <p className="mt-1 stat-num tabular-nums">{overview.user_count}</p>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">subscription records + project owners</p>
            </div>
            <div className="card p-5">
              <p className="text-xs uppercase tracking-wide text-[var(--ss-faint)]">Storage full</p>
              <p className={`mt-1 font-display text-2xl font-semibold tabular-nums ${overview.storage_full_count > 0 ? 'text-red-300' : ''}`}>{overview.storage_full_count}</p>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">users at or over their plan limit</p>
            </div>
            <div className="card p-5">
              <p className="text-xs uppercase tracking-wide text-[var(--ss-faint)]">Auto-delete sweeper</p>
              <p className="mt-1 stat-num">{overview.sweeper.enabled ? 'On' : 'Off'}</p>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">
                every {overview.sweeper.interval_hours}h · last sweep:{' '}
                {overview.last_sweep?.at ? new Date(overview.last_sweep.at).toLocaleString() : 'never'}
              </p>
            </div>
          </section>

          {overview.last_sweep && (
            <p className="mt-4 text-sm text-[var(--ss-muted)]">Last sweep ({overview.last_sweep.event}): {overview.last_sweep.detail}</p>
          )}

          <section className="card mt-6 p-5">
            <h2 className="section-title">Cloudflare R2 (video storage + backup bytes)</h2>
            <p className="mt-2 text-sm text-[var(--ss-muted)]">
              When all four values below are set, new uploads go to R2 and backups include the video bytes.
              Until then local disk is used and backups hold the manifest only. Values are stored encrypted on the server
              and are never shown back — each field only reports set / not set. To get them: in Cloudflare Dashboard → R2 →
              create a bucket, then Manage R2 API Tokens → create a token with Object Read &amp; Write on that bucket.
              The account ID is on the R2 overview page; the endpoint is https://&lt;account-id&gt;.r2.cloudflarestorage.com.
            </p>
            {r2Note && <p className="mt-3 text-sm text-[var(--ss-muted)]">{r2Note}</p>}
            {r2Reachable !== null && (
              <p className={`mt-2 text-sm font-semibold ${r2Reachable ? 'text-green-300' : 'text-red-300'}`}>
                Bucket {r2Reachable ? 'reachable' : 'NOT reachable'}
              </p>
            )}
            <div className="mt-4 grid gap-4 sm:grid-cols-2">
              <label className="text-sm">Account ID {r2 && (r2.values.R2_ACCOUNT_ID ? <span className="text-green-300">(set{r2.sources.R2_ACCOUNT_ID === 'env' ? ' via environment' : ' — stored'})</span> : <span className="text-red-300">(not set)</span>)}
                <input className="input mt-1 w-full" value={r2Account} onChange={(e) => setR2Account(e.target.value)} placeholder="Leave blank to keep the stored value" autoComplete="off" />
              </label>
              <label className="text-sm">Access Key ID {r2 && (r2.values.R2_ACCESS_KEY_ID ? <span className="text-green-300">(set{r2.sources.R2_ACCESS_KEY_ID === 'env' ? ' via environment' : ' — stored'})</span> : <span className="text-red-300">(not set)</span>)}
                <input className="input mt-1 w-full" value={r2KeyId} onChange={(e) => setR2KeyId(e.target.value)} placeholder="Leave blank to keep the stored value" autoComplete="off" />
              </label>
              <label className="text-sm">Secret Access Key {r2 && (r2.values.R2_SECRET_ACCESS_KEY ? <span className="text-green-300">(set{r2.sources.R2_SECRET_ACCESS_KEY === 'env' ? ' via environment' : ' — stored'})</span> : <span className="text-red-300">(not set)</span>)}
                <input className="input mt-1 w-full" type="password" value={r2Secret} onChange={(e) => setR2Secret(e.target.value)} placeholder="Leave blank to keep the stored value" autoComplete="off" />
              </label>
              <label className="text-sm">Bucket {r2 && (r2.values.R2_BUCKET ? <span className="text-green-300">(set{r2.sources.R2_BUCKET === 'env' ? ' via environment' : ' — stored'})</span> : <span className="text-red-300">(not set)</span>)}
                <input className="input mt-1 w-full" value={r2Bucket} onChange={(e) => setR2Bucket(e.target.value)} placeholder="Leave blank to keep the stored value" autoComplete="off" />
              </label>
            </div>
            <div className="mt-4 flex flex-wrap gap-3">
              <button className="btn-primary" onClick={saveR2} disabled={busy}>Save R2 settings</button>
              <button className="btn" onClick={testR2} disabled={busy || !r2?.configured}>Test bucket connection</button>
              <button className="btn" onClick={clearR2} disabled={busy}>Delete stored credentials</button>
            </div>
            <p className="mt-3 text-xs text-[var(--ss-faint)]">Saving an empty field keeps the stored value. To clear a single value, use the API. Deleting stored credentials does not remove environment variables. Existing local files stay local — move them with backend/scripts/migrate_uploads_to_r2.py (dry-run first).</p>
          </section>

          <section className="card mt-6 p-5">
            <h2 className="section-title">Per-user storage ({overview.users.length})</h2>
            <input id="storage-search" className="input mt-4" type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search by email" autoComplete="off" />
            {users.length === 0 && <p className="mt-4 text-sm text-[var(--ss-muted)]">No users match.</p>}
            {users.length > 0 && (
              <div className="overflow-x-auto">
                <table className="mt-4 w-full text-sm">
                  <thead>
                    <tr className="text-left text-xs uppercase tracking-wide text-[var(--ss-faint)]">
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
                      <tr key={u.email} className={`border-t border-[var(--ss-line)] ${u.storage_full ? 'bg-red-500/10' : ''}`}>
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
            <p className="mt-3 text-xs text-[var(--ss-faint)]">Totals above are the sums of these rows. Limits come from each user&apos;s current plan — an admin plan change takes effect on the next load.</p>
          </section>
        </>
      )}
    </AdminShell>
  );
}
