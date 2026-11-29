'use client';
import { useCallback, useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  adminGetWorkspace, adminGetWorkspaceAudit, adminGrantWorkspaceMinutes, adminListWorkspaces,
  adminMigrationStatus, adminRestoreWorkspace, adminRevokeWorkspace, adminRollbackMigration,
  adminRunMigration, adminSetWorkspaceSeats, seatsLine,
  type AdminWorkspaceDetail, type AdminWorkspaceRow, type WorkspaceAuditEvent,
  type WorkspaceMigrationStatus,
} from '@/lib/api';
import { bucketMinutesLeft, bucketSourceLabel, formatBucketExpiry } from '@/lib/topup';

const PAGE_SIZE = 20;

/** Admin — team workspaces. List (search + status filter +
 *  pagination), detail (members, invites, usage, buckets), revoke /
 *  restore (reason required), seat override, and the migration
 *  panel (Run migration / Rollback, both confirm-first). Reusing the
 *  existing admin shell: cookie session, credentials: 'include',
 *  adminMe() — the shell handles the sign-in check. */
export default function AdminWorkspaces() {
  const [rows, setRows] = useState<AdminWorkspaceRow[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [search, setSearch] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);

  // Migration panel.
  const [migration, setMigration] = useState<WorkspaceMigrationStatus | null>(null);
  const [migrationError, setMigrationError] = useState('');
  const [confirmMigrate, setConfirmMigrate] = useState(false);
  const [confirmRollback, setConfirmRollback] = useState(false);

  // Detail panel for the selected workspace.
  const [selectedId, setSelectedId] = useState('');
  const [detail, setDetail] = useState<AdminWorkspaceDetail | null>(null);
  const [audit, setAudit] = useState<WorkspaceAuditEvent[]>([]);
  const [detailError, setDetailError] = useState('');
  const [revokeReason, setRevokeReason] = useState('');
  const [seatOverride, setSeatOverride] = useState('');
  const [grantMinutes, setGrantMinutes] = useState('');
  const [grantReason, setGrantReason] = useState('');

  const load = useCallback(async (pageOffset: number, q: string, status: string) => {
    setLoading(true);
    try {
      const data = await adminListWorkspaces({
        limit: PAGE_SIZE, offset: pageOffset,
        search: q || undefined, status: status || undefined,
      });
      setRows(data.workspaces);
      setTotal(data.total);
      setOffset(pageOffset);
      setError('');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load workspaces.');
    }
    setLoading(false);
  }, []);

  async function loadMigration() {
    try {
      setMigration(await adminMigrationStatus());
      setMigrationError('');
    } catch (e) {
      setMigrationError(e instanceof Error ? e.message : 'Could not load the migration status.');
    }
  }

  // Debounce the search box so typing does not fire a request per keystroke.
  useEffect(() => {
    const t = setTimeout(() => setDebouncedSearch(search.trim()), 400);
    return () => clearTimeout(t);
  }, [search]);

  useEffect(() => { load(0, debouncedSearch, statusFilter); }, [debouncedSearch, statusFilter, load]);
  useEffect(() => { loadMigration(); }, []);

  async function selectWorkspace(id: string) {
    setSelectedId(id);
    setDetail(null); setAudit([]); setDetailError('');
    setRevokeReason(''); setSeatOverride(''); setGrantMinutes(''); setGrantReason('');
    try {
      const d = await adminGetWorkspace(id);
      setDetail(d);
      setSeatOverride(d.workspace.seat_limit === null ? '' : String(d.workspace.seat_limit));
    } catch (e) {
      setDetailError(e instanceof Error ? e.message : 'Could not load this workspace.');
      return;
    }
    try {
      setAudit(await adminGetWorkspaceAudit(id, 50));
    } catch { /* Audit never blocks the detail view. */ }
  }

  async function refreshDetail(id: string) {
    try {
      const d = await adminGetWorkspace(id);
      setDetail(d);
      setAudit(await adminGetWorkspaceAudit(id, 50).catch(() => []));
    } catch (e) {
      setDetailError(e instanceof Error ? e.message : 'Could not refresh this workspace.');
    }
  }

  async function doRevoke() {
    if (!selectedId) return;
    const reason = revokeReason.trim();
    if (!reason) { setError('A reason is required to revoke a workspace.'); return; }
    setBusy(true); setError(''); setMessage('');
    try {
      await adminRevokeWorkspace(selectedId, reason);
      setMessage('Workspace revoked. Members lose access immediately; nothing is deleted.');
      setRevokeReason('');
      await refreshDetail(selectedId);
      await load(offset, debouncedSearch, statusFilter);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Revoke failed.');
    }
    setBusy(false);
  }

  async function doRestore() {
    if (!selectedId) return;
    const reason = revokeReason.trim();
    if (!reason) { setError('A reason is required to restore a workspace.'); return; }
    setBusy(true); setError(''); setMessage('');
    try {
      await adminRestoreWorkspace(selectedId, reason);
      setMessage('Workspace restored. Members have access again.');
      setRevokeReason('');
      await refreshDetail(selectedId);
      await load(offset, debouncedSearch, statusFilter);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Restore failed.');
    }
    setBusy(false);
  }

  async function doSetSeats() {
    if (!selectedId) return;
    const raw = seatOverride.trim();
    const value = raw === '' ? null : Math.max(1, Math.floor(Number(raw)));
    if (raw !== '' && !Number.isFinite(value)) { setError('Enter a number of seats, or leave it blank for the plan limit.'); return; }
    setBusy(true); setError(''); setMessage('');
    try {
      await adminSetWorkspaceSeats(selectedId, value);
      setMessage(value === null
        ? 'Seat override cleared — the workspace uses the owner’s plan seats again.'
        : `Seat limit set to ${value} for this workspace.`);
      await refreshDetail(selectedId);
      await load(offset, debouncedSearch, statusFilter);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Seat override failed.');
    }
    setBusy(false);
  }

  async function doGrant() {
    if (!selectedId) return;
    const minutes = Math.max(0, Math.floor(Number(grantMinutes)));
    if (minutes <= 0) { setError('Enter minutes above 0.'); return; }
    if (!grantReason.trim()) { setError('A grant needs a reason.'); return; }
    setBusy(true); setError(''); setMessage('');
    try {
      await adminGrantWorkspaceMinutes(selectedId, { minutes, source: 'admin_grant', reason: grantReason.trim() });
      setMessage(`Granted ${minutes} extra minutes to this workspace.`);
      setGrantMinutes(''); setGrantReason('');
      await refreshDetail(selectedId);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Grant failed.');
    }
    setBusy(false);
  }

  async function doMigrate() {
    setBusy(true); setError(''); setMessage(''); setMigrationError('');
    try {
      const summary = await adminRunMigration();
      setMigration(summary);
      setMessage(summary.already_migrated
        ? 'Migration already ran — nothing new was created.'
        : `Migration done: ${summary.workspaces_created ?? 0} personal workspaces created, ${summary.projects_moved ?? 0} projects moved.`);
      setConfirmMigrate(false);
      await load(offset, debouncedSearch, statusFilter);
    } catch (e) {
      setMigrationError(e instanceof Error ? e.message : 'Migration failed.');
    }
    setBusy(false);
  }

  async function doRollback() {
    setBusy(true); setError(''); setMessage(''); setMigrationError('');
    try {
      const summary = await adminRollbackMigration();
      setMigration(summary);
      setMessage(`Rollback done: ${summary.workspaces_removed ?? 0} personal workspaces removed, ${summary.projects_restored ?? 0} projects restored.`);
      setConfirmRollback(false);
      await load(offset, debouncedSearch, statusFilter);
    } catch (e) {
      setMigrationError(e instanceof Error ? e.message : 'Rollback failed. Check the blockers below — resolve them by hand (remove members, revoke links) and try again.');
    }
    setBusy(false);
  }

  const page = Math.floor(offset / PAGE_SIZE) + 1;
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const usage = detail?.usage ?? null;

  return (
    <AdminShell active="workspaces" title="Workspaces" description="Every team room: members, seats, usage, revoke / restore, seat overrides and the migration panel.">
      <p className="mt-2 text-[var(--ss-muted)]">
        A workspace is a shared room for a team. The pool of processing minutes belongs to the room and runs on the owner’s plan.
        Search filters by workspace name or owner email on the server.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      {/* Migration panel */}
      <section className="card mt-6 p-5">
        <h2 className="section-title">Migration</h2>
        {migrationError && <p role="alert" className="mt-3 text-sm text-red-300">{migrationError}</p>}
        {migration === null && !migrationError && <p className="mt-3 text-sm text-[var(--ss-muted)]">Loading migration status…</p>}
        {migration !== null && (
          <p className="mt-3 text-sm text-[var(--ss-muted)]">
            {migration.migrated
              ? `Migration has run${migration.migrated_at ? ` on ${new Date(migration.migrated_at).toLocaleString()}` : ''}: ${migration.workspaces_created ?? 0} personal workspaces created, ${migration.projects_moved ?? 0} projects moved.`
              : migration.rollback
                ? `Migration was rolled back${migration.rolled_back_at ? ` on ${new Date(migration.rolled_back_at).toLocaleString()}` : ''}.`
                : 'Migration has not run yet — no personal workspaces have been created.'}
          </p>
        )}
        <div className="mt-4 flex flex-wrap gap-2">
          {!confirmMigrate && (
            <button type="button" className="btn-primary" disabled={busy} onClick={() => { setConfirmMigrate(true); setConfirmRollback(false); }}>
              Run migration
            </button>
          )}
          {!confirmRollback && (
            <button type="button" className="btn-ghost" disabled={busy} onClick={() => { setConfirmRollback(true); setConfirmMigrate(false); }}>
              Rollback
            </button>
          )}
        </div>
        {confirmMigrate && (
          <div className="mt-4 rounded-lg border border-amber-500/40 bg-amber-500/5 p-4">
            <p className="text-sm font-semibold">Run the migration?</p>
            <p className="mt-1 text-sm text-[var(--ss-muted)]">This creates one personal workspace per existing user and moves their projects into it. It is idempotent — running it again creates nothing new.</p>
            <div className="mt-3 flex gap-2">
              <button type="button" className="btn-primary" disabled={busy} onClick={doMigrate}>Yes, run migration</button>
              <button type="button" className="btn-ghost" disabled={busy} onClick={() => setConfirmMigrate(false)}>Cancel</button>
            </div>
          </div>
        )}
        {confirmRollback && (
          <div className="mt-4 rounded-lg border border-red-500/40 bg-red-500/5 p-4">
            <p className="text-sm font-semibold">Roll back the migration?</p>
            <p className="mt-1 text-sm text-[var(--ss-muted)]">This removes the migration-created personal workspaces and puts their projects back. Team workspaces are never touched. A workspace that gained a second member, a pending invite or a share link blocks the rollback.</p>
            <div className="mt-3 flex gap-2">
              <button type="button" className="rounded-lg bg-red-600 px-4 py-2 text-sm font-semibold text-white hover:bg-red-500 disabled:opacity-50" disabled={busy} onClick={doRollback}>Yes, roll back</button>
              <button type="button" className="btn-ghost" disabled={busy} onClick={() => setConfirmRollback(false)}>Cancel</button>
            </div>
          </div>
        )}
      </section>

      {/* List */}
      <section className="card mt-6 p-5">
        <h2 className="section-title">All workspaces ({total})</h2>
        <div className="mt-4 flex flex-wrap gap-3">
          <input id="workspaces-search" className="input min-w-52 flex-1" type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search by name or owner email" autoComplete="off" />
          <select id="workspaces-status" className="input w-44" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
            <option value="">All statuses</option>
            <option value="active">Active</option>
            <option value="revoked">Revoked</option>
            <option value="deleted">Deleted</option>
          </select>
        </div>
        {loading && <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading…</p>}
        {!loading && rows.length === 0 && <p className="mt-4 text-sm text-[var(--ss-muted)]">No workspaces match.</p>}
        {rows.length > 0 && (
          <table className="mt-4 w-full text-sm">
            <thead>
              <tr className="text-left text-xs uppercase tracking-wide text-[var(--ss-faint)]">
                <th className="py-2 pr-3">Name</th>
                <th className="py-2 pr-3">Kind</th>
                <th className="py-2 pr-3">Owner</th>
                <th className="py-2 pr-3">Status</th>
                <th className="py-2 pr-3">Seats</th>
                <th className="py-2 pr-3">Projects</th>
                <th className="py-2 pr-3">Created</th>
                <th className="py-2">Action</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((w) => (
                <tr key={w.id} className="border-t border-[var(--ss-line)]">
                  <td className="py-2 pr-3 font-semibold">{w.name}</td>
                  <td className="py-2 pr-3">{w.kind}</td>
                  <td className="py-2 pr-3">{w.owner_email}</td>
                  <td className="py-2 pr-3">
                    <span className={w.status === 'active' ? 'text-green-300' : w.status === 'revoked' ? 'text-amber-300' : 'text-red-300'}>
                      {w.status}
                    </span>
                  </td>
                  <td className="py-2 pr-3 tabular-nums">{seatsLine(w.seats_used, w.seat_limit)}</td>
                  <td className="py-2 pr-3 tabular-nums">{w.project_count}</td>
                  <td className="py-2 pr-3">{w.created_at ? new Date(w.created_at).toLocaleDateString() : '—'}</td>
                  <td className="py-2">
                    <button type="button" className="btn-primary px-3 py-1 text-xs" disabled={busy} onClick={() => selectWorkspace(w.id)}>
                      Details
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {pageCount > 1 && (
          <div className="mt-4 flex items-center gap-3 text-sm">
            <button type="button" className="btn-primary" disabled={offset === 0 || loading} onClick={() => load(offset - PAGE_SIZE, debouncedSearch, statusFilter)}>Previous</button>
            <span className="text-[var(--ss-muted)]">Page {page} of {pageCount}</span>
            <button type="button" className="btn-primary" disabled={offset + PAGE_SIZE >= total || loading} onClick={() => load(offset + PAGE_SIZE, debouncedSearch, statusFilter)}>Next</button>
          </div>
        )}
      </section>

      {/* Detail */}
      {selectedId && (
        <section className="card mt-6 p-5">
          <h2 className="section-title">Workspace detail</h2>
          {detailError && <p role="alert" className="mt-3 text-sm text-red-300">{detailError}</p>}
          {!detail && !detailError && <p className="mt-3 text-sm text-[var(--ss-muted)]">Loading…</p>}
          {detail && (
            <div>
              <p className="mt-3 text-sm">
                <span className="font-semibold">{detail.workspace.name}</span>
                {' · '}{detail.workspace.kind}
                {' · '}Owner: {detail.workspace.owner_email}
                {' · '}{seatsLine(detail.workspace.seats_used, detail.workspace.seat_limit)}
                {' · '}{detail.project_count} {detail.project_count === 1 ? 'project' : 'projects'}
                {' · '}Status: {detail.workspace.status}
              </p>

              <h3 className="mt-6 text-base font-semibold">Members ({detail.members.length})</h3>
              <ul className="mt-3 space-y-2 text-sm">
                {detail.members.map((m) => (
                  <li key={m.email} className="flex flex-wrap items-baseline justify-between gap-2 rounded-lg border border-[var(--ss-line)] p-3">
                    <span><span className="font-semibold">{m.email}</span>{' · '}{m.role}{m.can_post_social ? ' · can post' : ''}</span>
                    <span className="text-[var(--ss-muted)] tabular-nums">
                      {m.cap_minutes === null ? 'No cap' : `Cap ${m.cap_minutes} min (${m.cap_remaining ?? 0} left)`}
                      {' · '}{m.cap_used} min used
                    </span>
                  </li>
                ))}
              </ul>

              <h3 className="mt-6 text-base font-semibold">Invites ({detail.invites.length})</h3>
              {detail.invites.length === 0 && <p className="mt-3 text-sm text-[var(--ss-muted)]">No invites.</p>}
              {detail.invites.length > 0 && (
                <ul className="mt-3 space-y-2 text-sm">
                  {detail.invites.map((inv) => (
                    <li key={inv.id} className="rounded-lg border border-[var(--ss-line)] p-3">
                      <span className="font-semibold">{inv.email}</span>
                      {' · '}{inv.role}{' · '}{inv.status}
                      {' · '}expires {inv.expires_at ? new Date(inv.expires_at).toLocaleDateString() : '—'}
                    </li>
                  ))}
                </ul>
              )}

              {usage && (
                <div>
                  <h3 className="mt-6 text-base font-semibold">Usage</h3>
                  <p className="mt-3 text-sm">
                    Minutes this week: <span className="font-semibold tabular-nums">{usage.weekly.used} of {usage.weekly.limit === null ? 'Unlimited' : usage.weekly.limit}</span>
                    {' · '}Extra minutes: <span className="font-semibold tabular-nums">{usage.extra_minutes}</span>
                    {' · '}Storage: <span className="font-semibold">{usage.storage.used_bytes} of {usage.storage.limit_bytes} bytes</span>
                  </p>
                  {usage.buckets.length > 0 && (
                    <ul className="mt-3 space-y-2 text-sm">
                      {usage.buckets.map((b) => (
                        <li key={b.id} className="rounded-lg border border-[var(--ss-line)] p-3">
                          <span className="font-semibold">{bucketSourceLabel(b.source)}</span>
                          {' · '}<span className="text-[var(--ss-muted)]">{bucketMinutesLeft(b)} of {Math.floor(b.minutes_total)} processing minutes left</span>
                          <span className="text-xs text-[var(--ss-faint)]"> · {formatBucketExpiry(b.expires_at)}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                  {usage.members.length > 0 && (
                    <ul className="mt-3 space-y-2 text-sm">
                      {usage.members.map((m) => (
                        <li key={m.email} className="flex flex-wrap items-baseline justify-between gap-2 rounded-lg border border-[var(--ss-line)] p-3">
                          <span><span className="font-semibold">{m.email}</span>{' · '}{m.role}</span>
                          <span className="tabular-nums">{m.used} min used{m.cap_minutes !== null && ` · cap ${m.cap_minutes} (${m.cap_remaining ?? 0} left)`}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}

              <h3 className="mt-6 text-base font-semibold">Revoke / restore</h3>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">Revoking freezes the workspace: members lose access immediately and projects cannot change. Nothing is deleted. Restoring returns everything as it was. A reason is required — both actions are audit-logged.</p>
              <div className="mt-3">
                <label className="label" htmlFor="revoke-reason">Reason (required)</label>
                <input id="revoke-reason" className="input" value={revokeReason} onChange={(e) => setRevokeReason(e.target.value)} placeholder="e.g. Abuse report — investigating" />
              </div>
              <div className="mt-3 flex flex-wrap gap-2">
                {detail.workspace.status === 'revoked' ? (
                  <button type="button" className="btn-primary" disabled={busy || !revokeReason.trim()} onClick={doRestore}>Restore workspace</button>
                ) : (
                  <button type="button" className="rounded-lg bg-red-600 px-4 py-2 text-sm font-semibold text-white hover:bg-red-500 disabled:opacity-50" disabled={busy || !revokeReason.trim()} onClick={doRevoke}>Revoke workspace</button>
                )}
              </div>

              <h3 className="mt-6 text-base font-semibold">Seat override</h3>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">
                Overrides the owner’s plan seats for this workspace only. Leave it blank to use the plan seats.
                Lowering it below the current member count removes nobody — it blocks the next invite accept until the count fits.
              </p>
              <div className="mt-3 flex flex-wrap items-end gap-2">
                <div>
                  <label className="label" htmlFor="seat-override">Seat limit (blank = plan seats)</label>
                  <input id="seat-override" type="number" min={1} className="input w-40" value={seatOverride} onChange={(e) => setSeatOverride(e.target.value)} placeholder="Plan seats" />
                </div>
                <button type="button" className="btn-primary" disabled={busy} onClick={doSetSeats}>Save seat limit</button>
              </div>

              <h3 className="mt-6 text-base font-semibold">Grant extra minutes</h3>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">Bonus minutes land in the workspace bucket, never on any member’s personal balance. A reason is required — every grant is audit-logged.</p>
              <div className="mt-3 grid gap-3 sm:grid-cols-2">
                <div>
                  <label className="label" htmlFor="grant-minutes">Minutes</label>
                  <input id="grant-minutes" type="number" min={1} className="input" value={grantMinutes} onChange={(e) => setGrantMinutes(e.target.value)} placeholder="e.g. 30" />
                </div>
                <div>
                  <label className="label" htmlFor="grant-reason">Reason (required)</label>
                  <input id="grant-reason" className="input" value={grantReason} onChange={(e) => setGrantReason(e.target.value)} placeholder="e.g. Goodwill — failed render" />
                </div>
              </div>
              <button type="button" className="btn-primary mt-3" disabled={busy} onClick={doGrant}>Grant minutes</button>

              <h3 className="mt-6 text-base font-semibold">Recent activity</h3>
              {audit.length === 0 && <p className="mt-3 text-sm text-[var(--ss-muted)]">No workspace events yet.</p>}
              {audit.length > 0 && (
                <ul className="mt-3 space-y-2 text-sm">
                  {audit.slice(0, 20).map((ev) => (
                    <li key={`${ev.ts}-${ev.event}`} className="rounded-lg border border-[var(--ss-line)] p-3">
                      <span className="font-semibold">{ev.event}</span>
                      {' · '}<span className="text-[var(--ss-muted)]">{ev.detail}</span>
                      <span className="text-xs text-[var(--ss-faint)]"> · {ev.at ? new Date(ev.at).toLocaleString() : ''}{ev.email ? ` · ${ev.email}` : ''}</span>
                    </li>
                  ))}
                </ul>
              )}

              <button type="button" className="btn-ghost mt-6" onClick={() => { setSelectedId(''); setDetail(null); setAudit([]); }}>Close detail</button>
            </div>
          )}
        </section>
      )}
    </AdminShell>
  );
}
