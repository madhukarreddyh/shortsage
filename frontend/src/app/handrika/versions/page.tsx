'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  adminListVersions, adminRollback, getAdminSession,
  type VersionEntry, type RollbackResult,
} from '@/lib/api';

/** Admin — versions & rollback. A snapshot stores the admin settings
 *  (plans + flags) at that moment. Rolling back restores ONLY those
 *  settings. It NEVER touches user data: no credits, subscriptions,
 *  payments, projects, clips or accounts are changed. Build entries
 *  have no restorable settings and cannot be rolled back. */
export default function AdminVersions() {
  const [entries, setEntries] = useState<VersionEntry[]>([]);
  const [confirmId, setConfirmId] = useState('');
  const [result, setResult] = useState<RollbackResult | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      setEntries(await adminListVersions(session.token));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load versions.');
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function rollback(snapshotId: string) {
    setBusy(true); setError(''); setMessage(''); setResult(null);
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      const res = await adminRollback(session.token, snapshotId);
      setResult(res);
      setMessage(res.detail);
      setConfirmId('');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Rollback failed.');
    }
    setBusy(false);
  }

  return (
    <AdminShell active="versions" title="Versions & rollback" description="Build history and settings snapshots — roll back plans and flags.">
      <p className="mt-2 text-gray-400">
        A snapshot stores the admin settings (plans + feature flags) at that moment. Rolling back restores <strong className="text-gray-200">only those settings</strong>.
        It never touches user data — no credits, subscriptions, payments, projects, clips or accounts are changed. Build entries are a record of what was deployed and cannot be rolled back.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
      {result && (
        <div className="card mt-6 p-5" role="status">
          <h2 className="text-xl font-bold">Rollback done</h2>
          <p className="mt-2 text-sm text-gray-300">{result.detail}</p>
          <p className="mt-2 text-sm text-gray-400">Restored: {result.restored.length > 0 ? result.restored.join(', ') : 'nothing'}.</p>
          <p className="mt-1 text-sm text-gray-400">Not touched: {result.not_touched.join(', ')}.</p>
        </div>
      )}

      <section className="card mt-6 p-5">
        <h2 className="text-xl font-bold">History ({entries.length})</h2>
        {entries.length === 0 && <p className="mt-4 text-sm text-gray-400">No builds or snapshots yet.</p>}
        {entries.length > 0 && (
          <div className="mt-4 space-y-3">
            {entries.map((e) => (
              <div key={e.id} className="rounded-lg border border-[#262B3D] p-4">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <p className="font-semibold">
                      {e.kind === 'snapshot' ? 'Snapshot' : 'Build'}
                      {e.version ? ` — v${e.version}` : ''}
                      {e.phase ? ` (Phase ${e.phase})` : ''}
                    </p>
                    <p className="mt-1 text-sm text-gray-400">
                      {new Date(e.created_at).toLocaleString()}
                      {e.note ? ` · ${e.note}` : ''}
                    </p>
                    {e.covers && <p className="mt-1 text-xs text-gray-500">Covers: {e.covers.join(', ')}</p>}
                  </div>
                  {e.kind === 'snapshot' && confirmId !== e.id && (
                    <button type="button" className="btn-ghost px-3 py-1.5 text-sm" onClick={() => setConfirmId(e.id)} disabled={busy}>Roll back to this</button>
                  )}
                  {e.kind === 'snapshot' && confirmId === e.id && (
                    <span className="flex flex-wrap items-center gap-2">
                      <span className="text-sm text-amber-300">Restore plans + flags from this snapshot?</span>
                      <button id={`rollback-${e.id}`} type="button" className="btn-primary px-3 py-1.5 text-sm" onClick={() => rollback(e.id)} disabled={busy}>Yes, roll back</button>
                      <button type="button" className="btn-ghost px-3 py-1.5 text-sm" onClick={() => setConfirmId('')}>Cancel</button>
                    </span>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>
    </AdminShell>
  );
}
