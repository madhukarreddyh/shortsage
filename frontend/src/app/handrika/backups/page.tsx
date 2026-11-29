'use client';
import AdminShell from '@/components/AdminShell';
import { useEffect, useState } from 'react';
import {
  adminFetchBackups, adminRunBackup, adminUpdateBackupSettings,
  adminVerifyBackup, adminRestoreBackup, type BackupHistory,
} from '@/lib/api';

/** Weekly automatic backups (durable system). History + schedule +
 *  manual trigger + restore. Video BYTES are in a backup only when
 *  R2 is configured — otherwise the backup holds the database rows,
 *  the JSON stores and the uploads manifest, and restore reports
 *  exactly which video files are missing. Nothing here is a sample:
 *  every row comes from GET /api/admin/backups. */
function humanBytes(n: number | null | undefined): string {
  if (n === null || n === undefined) return '—';
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];

export default function AdminBackups() {
  const [history, setHistory] = useState<BackupHistory | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [restoreTarget, setRestoreTarget] = useState('');
  const [restoreReport, setRestoreReport] = useState<unknown>(null);
  const [verifyReport, setVerifyReport] = useState<unknown>(null);
  const [day, setDay] = useState(6);
  const [hour, setHour] = useState(3);
  const [minute, setMinute] = useState(0);
  const [enabled, setEnabled] = useState(true);
  const [keepLast, setKeepLast] = useState(8);

  async function load() {
    setBusy(true); setError(''); setMessage('');
    try {
      const h = await adminFetchBackups();
      setHistory(h);
      setDay(h.settings.day_of_week); setHour(h.settings.hour);
      setMinute(h.settings.minute); setEnabled(h.settings.enabled);
      setKeepLast(h.settings.keep_last);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load backups.');
      setHistory(null);
    }
    setBusy(false);
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function runManual() {
    setBusy(true); setError(''); setMessage(''); setRestoreReport(null); setVerifyReport(null);
    try {
      const r = (await adminRunBackup()) as { name: string; status: string };
      setMessage(`Backup ${r.name} finished with status: ${r.status}.`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Backup failed.');
    }
    setBusy(false);
  }

  async function saveSettings() {
    setBusy(true); setError(''); setMessage('');
    try {
      await adminUpdateBackupSettings({
        day_of_week: day, hour, minute, enabled, keep_last: keepLast,
      });
      setMessage('Schedule saved — it applies on the next cycle, no restart needed.');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save settings.');
    }
    setBusy(false);
  }

  async function verify(name: string) {
    setBusy(true); setError(''); setVerifyReport(null);
    try {
      setVerifyReport(await adminVerifyBackup(name));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Verification failed.');
    }
    setBusy(false);
  }

  async function restore(name: string) {
    setBusy(true); setError(''); setRestoreReport(null);
    try {
      const report = await adminRestoreBackup(name);
      setRestoreReport(report);
      setRestoreTarget('');
      setMessage(`Restore of ${name} finished — see the report below.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Restore failed.');
    }
    setBusy(false);
  }

  return (
    <AdminShell active="backups" title="Backups" description="Weekly automatic backups of the database, JSON stores and the uploads manifest — plus manual runs and restore.">
      <p className="mt-2 text-[var(--ss-muted)]">
        A backup holds the database tables ({history?.coverage.db_tables.join(', ') ?? '…'}), every JSON store under backend/data
        except secrets and credentials, and the uploads manifest (file list with sha256). Video BYTES are in the backup only when R2 is
        configured — see <a className="underline" href="/handrika/storage">Storage → R2</a>. Without R2, restore brings back the rows and
        settings and tells you exactly which video files are missing. Backups are verified (sha256 + live row counts) after every run;
        a failed verification is marked failed and alerts the admin.
      </p>

      {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <div className="card mt-6 p-5">
        <div className="flex flex-wrap items-center gap-3">
          <button className="btn-primary" onClick={runManual} disabled={busy}>Run a backup now</button>
          <button className="btn" onClick={load} disabled={busy}>Refresh</button>
          {history && (
            <p className="text-sm text-[var(--ss-muted)]">
              Schedule: {history.schedule} · {history.settings.enabled ? 'enabled' : 'paused'} · next run:{' '}
              {new Date(history.next_run_at).toLocaleString()} · storage backend: {history.storage.backend}
              {history.storage.r2_configured ? ' (R2 — video bytes included)' : ' (local — manifest only)'}
            </p>
          )}
        </div>
        {history?.history_source === 'local' && (
          <p className="mt-3 text-sm text-amber-300">
            History is coming from the local registry, not the database{history.db_error ? ` (${history.db_error.message})` : ''} —
            the durable database tables have not been created yet. Backups still run; their rows are recorded locally.
          </p>
        )}
      </div>

      {history && (
        <section className="card mt-6 p-5">
          <h2 className="section-title">Schedule</h2>
          <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
            <label className="text-sm">Day
              <select className="input mt-1 w-full" value={day} onChange={(e) => setDay(Number(e.target.value))}>
                {DAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}
              </select>
            </label>
            <label className="text-sm">Hour (0–23)
              <input className="input mt-1 w-full" type="number" min={0} max={23} value={hour} onChange={(e) => setHour(Number(e.target.value))} />
            </label>
            <label className="text-sm">Minute (0–59)
              <input className="input mt-1 w-full" type="number" min={0} max={59} value={minute} onChange={(e) => setMinute(Number(e.target.value))} />
            </label>
            <label className="text-sm">Keep last (1–52)
              <input className="input mt-1 w-full" type="number" min={1} max={52} value={keepLast} onChange={(e) => setKeepLast(Number(e.target.value))} />
            </label>
            <label className="flex items-end gap-2 text-sm pb-2">
              <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} /> Automatic backups enabled
            </label>
          </div>
          <p className="mt-3 text-xs text-[var(--ss-faint)]">Timezone is {history.settings.timezone}. Changes apply on the next cycle — no server restart.</p>
          <button className="btn mt-4" onClick={saveSettings} disabled={busy}>Save schedule</button>
        </section>
      )}

      <section className="card mt-6 p-5">
        <h2 className="section-title">Backup history ({history?.backups.length ?? 0})</h2>
        {!history && <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading…</p>}
        {history && history.backups.length === 0 && (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">No backups yet — run one with the button above, or wait for the next scheduled run.</p>
        )}
        {history && history.backups.length > 0 && (
          <div className="overflow-x-auto">
            <table className="mt-4 w-full text-sm">
              <thead>
                <tr className="text-left text-xs uppercase tracking-wide text-[var(--ss-faint)]">
                  <th className="py-2 pr-3">Name</th>
                  <th className="py-2 pr-3">Kind</th>
                  <th className="py-2 pr-3">Status</th>
                  <th className="py-2 pr-3">Size</th>
                  <th className="py-2 pr-3">Created</th>
                  <th className="py-2 pr-3">Verified</th>
                  <th className="py-2 pr-3">Location</th>
                  <th className="py-2">Actions</th>
                </tr>
              </thead>
              <tbody>
                {history.backups.map((b) => (
                  <tr key={b.name} className="border-t border-[var(--ss-line)]">
                    <td className="py-2 pr-3 font-mono text-xs">{b.name}</td>
                    <td className="py-2 pr-3">{b.kind}</td>
                    <td className={`py-2 pr-3 font-semibold ${b.status === 'ok' ? 'text-green-300' : b.status === 'partial' ? 'text-amber-300' : 'text-red-300'}`}>{b.status}</td>
                    <td className="py-2 pr-3 tabular-nums">{humanBytes(b.size_bytes)}</td>
                    <td className="py-2 pr-3">{new Date(b.created_at).toLocaleString()}</td>
                    <td className="py-2 pr-3">{b.verified_at ? new Date(b.verified_at).toLocaleString() : '—'}</td>
                    <td className="py-2 pr-3 font-mono text-xs break-all">{b.location}</td>
                    <td className="py-2">
                      <div className="flex gap-2">
                        <button className="btn btn-sm" onClick={() => verify(b.name)} disabled={busy}>Verify</button>
                        {restoreTarget === b.name ? (
                          <>
                            <button className="btn btn-sm border-red-500/60 text-red-300" onClick={() => restore(b.name)} disabled={busy}>Confirm restore</button>
                            <button className="btn btn-sm" onClick={() => setRestoreTarget('')} disabled={busy}>Cancel</button>
                          </>
                        ) : (
                          <button className="btn btn-sm" onClick={() => { setRestoreTarget(b.name); setRestoreReport(null); }} disabled={busy}>Restore…</button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {restoreTarget && (
          <p className="mt-3 text-sm text-amber-300">Restore overwrites live JSON stores and upserts database rows from this backup. Video files the backup does not hold are reported missing, not restored. Press “Confirm restore” to go ahead.</p>
        )}
      </section>

      {verifyReport !== null && (
        <section className="card mt-6 p-5">
          <h2 className="section-title">Verification report</h2>
          <pre className="mt-3 overflow-x-auto whitespace-pre-wrap break-words rounded-lg bg-black/20 p-3 text-xs">{JSON.stringify(verifyReport, null, 2)}</pre>
        </section>
      )}

      {restoreReport !== null && (
        <section className="card mt-6 p-5">
          <h2 className="section-title">Restore report</h2>
          <pre className="mt-3 overflow-x-auto whitespace-pre-wrap break-words rounded-lg bg-black/20 p-3 text-xs">{JSON.stringify(restoreReport, null, 2)}</pre>
        </section>
      )}

      {history && history.runs.length > 0 && (
        <section className="card mt-6 p-5">
          <h2 className="section-title">Recent runs</h2>
          <ul className="mt-3 space-y-1 text-sm">
            {history.runs.map((r) => (
              <li key={r.name} className="flex gap-3">
                <span className="tabular-nums text-[var(--ss-muted)]">{new Date(r.created_at).toLocaleString()}</span>
                <span className="font-mono text-xs">{r.name}</span>
                <span className={r.status === 'ok' ? 'text-green-300' : r.status === 'partial' ? 'text-amber-300' : 'text-red-300'}>{r.status}</span>
                {r.errors.length > 0 && <span className="text-red-300">{r.errors.join('; ')}</span>}
              </li>
            ))}
          </ul>
        </section>
      )}
    </AdminShell>
  );
}
