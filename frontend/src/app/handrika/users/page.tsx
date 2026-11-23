'use client';
import { useCallback, useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  adminAllowTopup, adminBanUser, adminFetchUserBuckets, adminFetchUserOverrides, adminFetchUserSafetyEvents,
  adminGrantMinutes, adminListUsers, adminRevokeMinutes, adminUnbanUser, adminUpdateUserOverrides,
  type AdminUser, type AdminUsersStats, type MinuteBucket, type SafetyEvent, type UserOverrides,
} from '@/lib/api';
import { bucketMinutesLeft, bucketSourceLabel, formatBucketExpiry } from '@/lib/topup';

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
  // Per-user limits: overrides + recent safety events for the
  // selected user. The users list has no numeric id, so the email
  // is used as the user id in the path (same as the ban endpoints).
  const [selectedUser, setSelectedUser] = useState('');
  const [overrides, setOverrides] = useState<UserOverrides | null>(null);
  const [ovWeekly, setOvWeekly] = useState('');
  const [ovClipsDay, setOvClipsDay] = useState('');
  const [ovReason, setOvReason] = useState('');
  const [ovError, setOvError] = useState('');
  const [ovMessage, setOvMessage] = useState('');
  const [ovBusy, setOvBusy] = useState(false);
  const [userEvents, setUserEvents] = useState<SafetyEvent[]>([]);
  const [eventsError, setEventsError] = useState('');
  // Top-up minutes for the selected user: buckets (all sources),
  // grant / revoke forms, and the allow-top-up override. Eligibility
  // is derived from the plan (Free = starter is not eligible);
  // there is no API that reads back a stored allow-topup flag, so
  // the override button shows the last action taken here.
  const [userBuckets, setUserBuckets] = useState<MinuteBucket[]>([]);
  const [bucketsError, setBucketsError] = useState('');
  const [grantMinutes, setGrantMinutes] = useState('');
  const [grantSource, setGrantSource] = useState<'promo' | 'compensation'>('promo');
  const [grantExpiry, setGrantExpiry] = useState('');
  const [grantReason, setGrantReason] = useState('');
  const [grantBusy, setGrantBusy] = useState(false);
  const [grantMsg, setGrantMsg] = useState('');
  const [grantErr, setGrantErr] = useState('');
  const [revokeBucketId, setRevokeBucketId] = useState('');
  const [revokeReason, setRevokeReason] = useState('');
  const [revokeBusy, setRevokeBusy] = useState(false);
  const [revokeMsg, setRevokeMsg] = useState('');
  const [revokeErr, setRevokeErr] = useState('');
  const [allowTopup, setAllowTopup] = useState<boolean | null>(null);
  const [allowBusy, setAllowBusy] = useState(false);

  async function selectUser(email: string) {
    setSelectedUser(email);
    setOverrides(null);
    setUserEvents([]);
    setOvError(''); setOvMessage(''); setEventsError('');
    setOvWeekly(''); setOvClipsDay(''); setOvReason('');
    setUserBuckets([]); setBucketsError('');
    setGrantMinutes(''); setGrantSource('promo'); setGrantExpiry(''); setGrantReason('');
    setGrantMsg(''); setGrantErr('');
    setRevokeBucketId(''); setRevokeReason(''); setRevokeMsg(''); setRevokeErr('');
    setAllowTopup(null);
    try {
      const o = await adminFetchUserOverrides(email);
      setOverrides(o);
      setOvWeekly(o.weekly_minutes == null ? '' : String(o.weekly_minutes));
      setOvClipsDay(o.safety_max_clips_per_day == null ? '' : String(o.safety_max_clips_per_day));
      setOvReason(o.reason ?? '');
    } catch (e) {
      setOvError(e instanceof Error ? e.message : 'Could not load this user’s limits.');
    }
    try {
      setUserEvents(await adminFetchUserSafetyEvents(email));
    } catch (e) {
      setEventsError(e instanceof Error ? e.message : 'Could not load this user’s safety events.');
    }
    try {
      setUserBuckets(await adminFetchUserBuckets(email));
    } catch (e) {
      setBucketsError(e instanceof Error ? e.message : 'Could not load this user’s minute buckets.');
    }
  }

  async function reloadBuckets(email: string) {
    try {
      setUserBuckets(await adminFetchUserBuckets(email));
    } catch (e) {
      setBucketsError(e instanceof Error ? e.message : 'Could not load this user’s minute buckets.');
    }
  }

  async function grant() {
    if (!selectedUser) return;
    const minutes = Math.max(0, Math.floor(Number(grantMinutes)));
    // Blank expiry = omit it, so the server's own default applies —
    // never a hardcoded number of days in this form.
    const expiryDays = grantExpiry.trim() === '' ? undefined : Math.max(0, Math.floor(Number(grantExpiry)));
    if (minutes <= 0) { setGrantErr('Enter minutes above 0.'); return; }
    if (!grantReason.trim()) { setGrantErr('A grant needs a reason.'); return; }
    setGrantBusy(true); setGrantErr(''); setGrantMsg('');
    try {
      await adminGrantMinutes(selectedUser, { minutes, source: grantSource, ...(expiryDays !== undefined ? { expiry_days: expiryDays } : {}), reason: grantReason.trim() });
      setGrantMsg(`Granted ${minutes} ${grantSource === 'promo' ? 'promo' : 'compensation'} minutes to ${selectedUser}${expiryDays !== undefined ? ` (expires in ${expiryDays} days)` : ''}. Bonus minutes are never refundable.`);
      setGrantMinutes(''); setGrantReason('');
      await reloadBuckets(selectedUser);
    } catch (e) {
      setGrantErr(e instanceof Error ? e.message : 'Could not grant minutes.');
    }
    setGrantBusy(false);
  }

  async function revoke() {
    if (!selectedUser) return;
    if (!revokeBucketId) { setRevokeErr('Pick a bucket to revoke.'); return; }
    if (!revokeReason.trim()) { setRevokeErr('A revoke needs a reason.'); return; }
    setRevokeBusy(true); setRevokeErr(''); setRevokeMsg('');
    try {
      await adminRevokeMinutes(selectedUser, { bucket_id: revokeBucketId, reason: revokeReason.trim() });
      setRevokeMsg('Bucket revoked — its remaining minutes are now 0.');
      setRevokeBucketId(''); setRevokeReason('');
      await reloadBuckets(selectedUser);
    } catch (e) {
      setRevokeErr(e instanceof Error ? e.message : 'Could not revoke the bucket.');
    }
    setRevokeBusy(false);
  }

  async function toggleAllowTopup(allow: boolean) {
    if (!selectedUser) return;
    setAllowBusy(true); setOvError(''); setOvMessage('');
    try {
      await adminAllowTopup(selectedUser, allow, allow ? 'Admin allowed top-ups for this user' : 'Admin removed the top-up override for this user');
      setAllowTopup(allow);
      setOvMessage(allow
        ? `Top-ups allowed for ${selectedUser} (override — they can buy top-ups without a paid plan).`
        : `Top-up override removed for ${selectedUser} — the plan rule applies again.`);
    } catch (e) {
      setOvError(e instanceof Error ? e.message : 'Could not change the top-up override.');
    }
    setAllowBusy(false);
  }

  async function saveOverrides() {
    if (!selectedUser) return;
    if (!ovReason.trim()) { setOvError('A reason is required — say why this user gets different limits.'); return; }
    setOvBusy(true); setOvError(''); setOvMessage('');
    try {
      const o = await adminUpdateUserOverrides(selectedUser, {
        weekly_minutes: ovWeekly === '' ? null : Math.max(0, Number(ovWeekly)),
        safety_max_clips_per_day: ovClipsDay === '' ? null : Math.max(0, Number(ovClipsDay)),
        reason: ovReason.trim(),
      });
      setOverrides(o);
      setOvMessage(`Limits saved for ${selectedUser}. Empty fields mean “use the plan’s limit”.`);
    } catch (e) {
      setOvError(e instanceof Error ? e.message : 'Could not save the limits.');
    }
    setOvBusy(false);
  }

  // Debounce the search box so typing does not fire a request per keystroke.
  useEffect(() => {
    const t = setTimeout(() => setDebouncedSearch(search.trim()), 400);
    return () => clearTimeout(t);
  }, [search]);

  const load = useCallback(async (pageOffset: number, q: string) => {
    setLoading(true);
    try {
      const data = await adminListUsers({ limit: PAGE_SIZE, offset: pageOffset, search: q || undefined });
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
      await adminBanUser(email, reason);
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
      await adminUnbanUser(email);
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
      <p className="mt-2 text-[var(--ss-muted)]">
        Users come from Supabase Auth, joined server-side with their plan, anti-cheat status, ban status, on-disk storage and credit balance. Search filters by email on the server.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      {stats && (
        <section className="mt-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <div className="card p-5">
            <p className="text-sm text-[var(--ss-muted)]">Total users</p>
            <p className="mt-1 stat-num tabular-nums">{stats.total}</p>
          </div>
          <div className="card p-5">
            <p className="text-sm text-[var(--ss-muted)]">VIP users (paid plan)</p>
            <p className="mt-1 stat-num tabular-nums">{stats.vip}</p>
          </div>
          <div className="card p-5">
            <p className="text-sm text-[var(--ss-muted)]">Free users</p>
            <p className="mt-1 stat-num tabular-nums">{stats.free}</p>
          </div>
          <div className="card p-5">
            <p className="text-sm text-[var(--ss-muted)]">Banned users</p>
            <p className="mt-1 stat-num tabular-nums">{stats.banned}</p>
            {stats.blocked > 0 && <p className="mt-1 text-sm text-amber-300">{stats.blocked} temporarily blocked</p>}
          </div>
        </section>
      )}

      <section className="card mt-6 p-5">
        <h2 className="section-title">All users ({total})</h2>
        <input id="users-search" className="input mt-4" type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search by email" autoComplete="off" />
        {loading && <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading…</p>}
        {!loading && users.length === 0 && <p className="mt-4 text-sm text-[var(--ss-muted)]">No users match.</p>}
        {users.length > 0 && (
          <table className="mt-4 w-full text-sm">
            <thead>
              <tr className="text-left text-xs uppercase tracking-wide text-[var(--ss-faint)]">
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
                <tr key={u.email} className="border-t border-[var(--ss-line)]">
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
                    <div className="flex flex-wrap gap-2">
                      <button type="button" className="btn-primary px-3 py-1 text-xs" disabled={busy} onClick={() => selectUser(u.email)}>
                        Limits
                      </button>
                      {u.status === 'banned' ? (
                      <button type="button" className="btn-primary px-3 py-1 text-xs" disabled={busy} onClick={() => unban(u.email)}>
                        Unban
                      </button>
                    ) : (
                      <button type="button" className="rounded-lg border border-red-500/40 px-3 py-1 text-xs text-red-300 hover:bg-red-500/10" disabled={busy} onClick={() => { setBanTarget(u.email); setBanReason(''); setError(''); setMessage(''); }}>
                        Ban
                      </button>
                    )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {banTarget && (
          <div className="mt-4 rounded-lg border border-red-500/40 bg-red-500/5 p-4">
            <p className="text-sm font-semibold">Ban {banTarget}?</p>
            <p className="mt-1 text-sm text-[var(--ss-muted)]">A banned account cannot sign in or call the API until an admin unbans it. The reason is shown to the user, so write it plainly.</p>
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
            <span className="text-[var(--ss-muted)]">Page {page} of {pageCount}</span>
            <button type="button" className="btn-primary" disabled={offset + PAGE_SIZE >= total || loading} onClick={() => load(offset + PAGE_SIZE, debouncedSearch)}>Next</button>
          </div>
        )}
      </section>

      {selectedUser && (
        <section className="card mt-6 p-5">
          <h2 className="section-title">Limits for {selectedUser}</h2>
          <p className="mt-1 text-sm text-[var(--ss-muted)]">
            Per-user overrides for weekly processing minutes and the safety clips-per-day limit.
            Empty means “use the plan’s limit”. A reason is required — every override is audit-logged.
          </p>
          {ovError && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{ovError}</p>}
          {ovMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{ovMessage}</p>}
          <div className="mt-4 grid gap-4 sm:grid-cols-2">
            <div>
              <label className="label" htmlFor="ov-weekly">Weekly minutes (override)</label>
              <input id="ov-weekly" type="number" min={0} className="input" value={ovWeekly} onChange={(e) => setOvWeekly(e.target.value)} placeholder="Plan limit" />
            </div>
            <div>
              <label className="label" htmlFor="ov-clips-day">Safety: max clips per day (override)</label>
              <input id="ov-clips-day" type="number" min={0} className="input" value={ovClipsDay} onChange={(e) => setOvClipsDay(e.target.value)} placeholder="Plan limit" />
            </div>
          </div>
          <div className="mt-4">
            <label className="label" htmlFor="ov-reason">Reason (required)</label>
            <input id="ov-reason" className="input" value={ovReason} onChange={(e) => setOvReason(e.target.value)} placeholder="e.g. Goodwill — heavy user, one week only" />
          </div>
          <div className="mt-4 flex gap-2">
            <button type="button" className="btn-primary" onClick={saveOverrides} disabled={ovBusy}>{ovBusy ? 'Saving…' : 'Save overrides'}</button>
            <button type="button" className="btn-ghost" onClick={() => setSelectedUser('')}>Close</button>
          </div>

          <h3 className="mt-6 text-base font-semibold">Recent safety events</h3>
          <p className="mt-1 text-sm text-[var(--ss-muted)]">Every time a fair-use limit blocked this user.</p>
          {eventsError && <p role="alert" className="mt-3 text-sm text-red-300">{eventsError}</p>}
          {!eventsError && userEvents.length === 0 && (
            <p className="mt-3 text-sm text-[var(--ss-muted)]">No safety events for this user.</p>
          )}
          {userEvents.length > 0 && (
            <ul className="mt-3 space-y-2 text-sm">
              {userEvents.slice(0, 20).map((ev) => (
                <li key={ev.id} className="rounded-lg border border-[var(--ss-line)] p-3">
                  <span className="font-semibold">{ev.limit_key}</span>
                  {' · '}
                  <span className="text-[var(--ss-muted)]">
                    tried {ev.attempted_value ?? '—'} (limit {ev.limit_value ?? '—'})
                    {ev.project_id ? ` · project ${ev.project_id.slice(0, 8)}` : ''}
                    {' · '}{new Date(ev.created_at).toLocaleString()}
                  </span>
                </li>
              ))}
            </ul>
          )}

          <h3 className="mt-8 text-base font-semibold">Top-up minutes for {selectedUser}</h3>
          <p className="mt-1 text-sm text-[var(--ss-muted)]">
            Extra minutes (top-up, referral, promo and bonus) live in one list for the user. Top-ups are for paid plans only — the Free plan
            ({users.find((u) => u.email === selectedUser)?.plan === 'starter' ? 'this user is on the Free plan' : 'this user is on a paid plan'})
            {allowTopup === true ? ' · top-up override is ON (set here)' : allowTopup === false ? ' · top-up override is OFF (set here)' : ''}.
            The stored override flag cannot be read back from the server — the toggle below records the last change made here.
          </p>
          {bucketsError && <p role="alert" className="mt-3 text-sm text-red-300">{bucketsError}</p>}
          {!bucketsError && userBuckets.length === 0 && (
            <p className="mt-3 text-sm text-[var(--ss-muted)]">No minute buckets for this user.</p>
          )}
          {userBuckets.length > 0 && (
            <ul className="mt-3 space-y-2 text-sm">
              {userBuckets.map((b) => (
                <li key={b.id} className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 rounded-lg border border-[var(--ss-line)] p-3">
                  <span>
                    <span className="font-semibold">{bucketSourceLabel(b.source)}</span>
                    {' · '}
                    <span className="text-[var(--ss-muted)]">{bucketMinutesLeft(b)} of {Math.floor(b.minutes_total)} processing minutes left</span>
                    {b.status && b.status !== 'active' && <span className="text-amber-300"> · {b.status}</span>}
                  </span>
                  <span className="text-xs text-[var(--ss-faint)]">{formatBucketExpiry(b.expires_at)}{b.pack_id ? ` · pack ${b.pack_id}` : ''}</span>
                </li>
              ))}
            </ul>
          )}

          <h4 className="mt-6 text-sm font-semibold">Grant minutes</h4>
          <p className="mt-1 text-sm text-[var(--ss-muted)]">Bonus minutes (promo or compensation). They appear in the user&apos;s Extra minutes and are never refundable. A reason is required — every grant is audit-logged.</p>
          {grantErr && <p role="alert" className="mt-3 text-sm text-red-300">{grantErr}</p>}
          {grantMsg && <p role="status" className="mt-3 text-sm text-green-300">{grantMsg}</p>}
          <div className="mt-3 grid gap-3 sm:grid-cols-4">
            <div>
              <label className="label" htmlFor="grant-minutes">Minutes</label>
              <input id="grant-minutes" type="number" min={1} className="input" value={grantMinutes} onChange={(e) => setGrantMinutes(e.target.value)} placeholder="e.g. 30" />
            </div>
            <div>
              <label className="label" htmlFor="grant-source">Source</label>
              <select id="grant-source" className="input" value={grantSource} onChange={(e) => setGrantSource(e.target.value as 'promo' | 'compensation')}>
                <option value="promo">Promo</option>
                <option value="compensation">Compensation</option>
              </select>
            </div>
            <div>
              <label className="label" htmlFor="grant-expiry">Expires in (days, blank = server default)</label>
              <input id="grant-expiry" type="number" min={0} className="input" value={grantExpiry} onChange={(e) => setGrantExpiry(e.target.value)} />
            </div>
            <div>
              <label className="label" htmlFor="grant-reason">Reason (required)</label>
              <input id="grant-reason" className="input" value={grantReason} onChange={(e) => setGrantReason(e.target.value)} placeholder="e.g. Goodwill — failed render" />
            </div>
          </div>
          <button type="button" className="btn-primary mt-3" onClick={grant} disabled={grantBusy}>{grantBusy ? 'Granting…' : 'Grant minutes'}</button>

          <h4 className="mt-6 text-sm font-semibold">Revoke minutes</h4>
          <p className="mt-1 text-sm text-[var(--ss-muted)]">Zeroes a bucket&apos;s remaining minutes. A reason is required — every revoke is audit-logged.</p>
          {revokeErr && <p role="alert" className="mt-3 text-sm text-red-300">{revokeErr}</p>}
          {revokeMsg && <p role="status" className="mt-3 text-sm text-green-300">{revokeMsg}</p>}
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            <div>
              <label className="label" htmlFor="revoke-bucket">Bucket</label>
              <select id="revoke-bucket" className="input" value={revokeBucketId} onChange={(e) => setRevokeBucketId(e.target.value)}>
                <option value="">Pick a bucket…</option>
                {userBuckets.filter((b) => (b.status ?? 'active') === 'active').map((b) => (
                  <option key={b.id} value={b.id}>{bucketSourceLabel(b.source)} — {bucketMinutesLeft(b)} min left, {formatBucketExpiry(b.expires_at)}</option>
                ))}
              </select>
            </div>
            <div>
              <label className="label" htmlFor="revoke-reason">Reason (required)</label>
              <input id="revoke-reason" className="input" value={revokeReason} onChange={(e) => setRevokeReason(e.target.value)} placeholder="e.g. Granted in error" />
            </div>
          </div>
          <button type="button" className="btn-primary mt-3" onClick={revoke} disabled={revokeBusy}>{revokeBusy ? 'Revoking…' : 'Revoke bucket'}</button>

          <h4 className="mt-6 text-sm font-semibold">Allow top-up override</h4>
          <p className="mt-1 text-sm text-[var(--ss-muted)]">
            Lets this user buy top-ups without a paid plan (the Business path). Use it only when the plan rule should not apply.
          </p>
          <div className="mt-3 flex flex-wrap gap-2">
            <button type="button" className="btn-primary" onClick={() => toggleAllowTopup(true)} disabled={allowBusy}>Allow top-ups for this user</button>
            <button type="button" className="btn-ghost" onClick={() => toggleAllowTopup(false)} disabled={allowBusy}>Remove top-up override</button>
          </div>
        </section>
      )}
    </AdminShell>
  );
}
