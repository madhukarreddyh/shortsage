'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  adminListReleases, adminRollbackRelease,
  type ReleasesResponse, type ReleaseRollbackResult,
} from '@/lib/api';

/** Admin — releases & code rollback (VPS deploys).
 * A release is one deployed version of the code. Rolling back
 * restores the PREVIOUS release directory and restarts the
 * services on it. It NEVER touches data: no projects, uploads,
 * payments, subscriptions, credits or accounts are changed or
 * deleted — a rollback swaps code only. */
export default function AdminReleases() {
  const [data, setData] = useState<ReleasesResponse | null>(null);
  const [confirmVersion, setConfirmVersion] = useState('');
  const [result, setResult] = useState<ReleaseRollbackResult | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      setData(await adminListReleases());
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load releases.');
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function rollback(version: string) {
    setBusy(true); setError(''); setMessage(''); setResult(null);
    try {
      const res = await adminRollbackRelease(version);
      setResult(res);
      setMessage(res.detail);
      setConfirmVersion('');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Rollback failed.');
    }
    setBusy(false);
  }

  const current = data?.current ?? null;
  const previous = data?.previous ?? null;

  return (
    <AdminShell active="releases" title="Releases & rollback" description="Deployed code versions — roll back to a previous release.">
      <p className="mt-2 text-[var(--ss-muted)]">
        A rollback restarts the site on the previous release. It restores <strong className="text-[var(--ss-text)]">code only</strong> — it
        never touches data: no projects, uploads, payments, subscriptions, credits or accounts are changed or deleted.
        If a new version fails its health checks within 5 minutes of deploying, the site rolls itself back automatically
        and the admin inbox is notified.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
      {result && (
        <div className="card mt-6 p-5" role="status">
          <h2 className="section-title">Rollback started</h2>
          <p className="mt-2 text-sm text-[var(--ss-text)]">{result.detail}</p>
          <p className="mt-2 text-sm text-[var(--ss-muted)]">Not touched: {result.not_touched.join(', ')}.</p>
        </div>
      )}

      {data && !data.configured && (
        <div className="card mt-6 p-5">
          <h2 className="section-title">No VPS releases on this host</h2>
          <p className="mt-2 text-sm text-[var(--ss-muted)]">{data.detail}</p>
          {data.history.length > 0 && (
            <p className="mt-2 text-sm text-[var(--ss-muted)]">Release history entries recorded: {data.history.length}.</p>
          )}
        </div>
      )}

      {data && data.configured && (
        <>
          <section className="card mt-6 p-5">
            <h2 className="section-title">Live now</h2>
            {current ? (
              <div className="mt-3">
                <p className="text-lg font-semibold">v{current.version}{current.is_current ? ' — live' : ''}</p>
                <p className="mt-1 text-sm text-[var(--ss-muted)]">
                  Commit: {current.commit ?? 'unknown'}
                  {current.build_time ? ` · Built: ${new Date(current.build_time).toLocaleString()}` : ''}
                  {current.deployed_by ? ` · Deployed by: ${current.deployed_by}` : ''}
                </p>
                {current.file_count !== null && current.file_count !== undefined && (
                  <p className="mt-1 text-sm text-[var(--ss-muted)]">
                    {current.file_count} files shipped
                    {current.files_sha256 ? ` · manifest hash ${current.files_sha256.slice(0, 16)}…` : ''}
                  </p>
                )}
              </div>
            ) : (
              <p className="mt-3 text-sm text-[var(--ss-muted)]">No release is live right now.</p>
            )}
            {previous && (
              <p className="mt-3 text-sm text-[var(--ss-muted)]">
                Previous version: <strong className="text-[var(--ss-text)]">v{previous.version}</strong>
                {previous.build_time ? ` (${new Date(previous.build_time).toLocaleString()})` : ''}
              </p>
            )}
          </section>

          <section className="card mt-6 p-5">
            <h2 className="section-title">Releases ({data.releases.length})</h2>
            {data.releases.length === 0 && <p className="mt-4 text-sm text-[var(--ss-muted)]">No releases yet.</p>}
            {data.releases.length > 0 && (
              <div className="mt-4 space-y-3">
                {data.releases.map((r) => (
                  <div key={r.version} className="rounded-lg border border-[var(--ss-line)] p-4">
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <div>
                        <p className="font-semibold">
                          v{r.version}
                          {r.is_current ? ' — live' : ''}
                        </p>
                        <p className="mt-1 text-sm text-[var(--ss-muted)]">
                          Commit: {r.commit ?? 'unknown'}
                          {r.build_time ? ` · ${new Date(r.build_time).toLocaleString()}` : ''}
                          {r.deployed_by ? ` · by ${r.deployed_by}` : ''}
                        </p>
                      </div>
                      {!r.is_current && confirmVersion !== r.version && (
                        <button type="button" className="btn-ghost px-3 py-1.5 text-sm" onClick={() => setConfirmVersion(r.version)} disabled={busy}>Roll back to this</button>
                      )}
                      {!r.is_current && confirmVersion === r.version && (
                        <span className="flex flex-wrap items-center gap-2">
                          <span className="text-sm text-amber-300">Restart the site on v{r.version}? Data is not touched.</span>
                          <button id={`rollback-${r.version}`} type="button" className="btn-primary px-3 py-1.5 text-sm" onClick={() => rollback(r.version)} disabled={busy}>Yes, roll back</button>
                          <button type="button" className="btn-ghost px-3 py-1.5 text-sm" onClick={() => setConfirmVersion('')}>Cancel</button>
                        </span>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>

          <section className="card mt-6 p-5">
            <h2 className="section-title">History ({data.history.length})</h2>
            {data.history.length === 0 && <p className="mt-4 text-sm text-[var(--ss-muted)]">No deploys or rollbacks recorded yet.</p>}
            {data.history.length > 0 && (
              <div className="mt-4 space-y-3">
                {data.history.map((h) => (
                  <div key={h.id} className="rounded-lg border border-[var(--ss-line)] p-4">
                    <p className="font-semibold">
                      {h.event === 'deploy' ? 'Deployed' : h.event === 'rollback' ? 'Rolled back' : h.event === 'auto_rollback' ? 'Auto-rolled back' : h.event === 'rollback_requested' ? 'Rollback requested' : h.event === 'deploy_failed' ? 'Deploy failed' : 'Watch passed'}
                      {` — v${h.version}`}
                      {h.previous_version ? ` (was v${h.previous_version})` : ''}
                    </p>
                    <p className="mt-1 text-sm text-[var(--ss-muted)]">
                      {new Date(h.created_at).toLocaleString()}
                      {h.deployed_by ? ` · by ${h.deployed_by}` : ''}
                      {h.note ? ` · ${h.note}` : ''}
                    </p>
                  </div>
                ))}
              </div>
            )}
          </section>
        </>
      )}
    </AdminShell>
  );
}
