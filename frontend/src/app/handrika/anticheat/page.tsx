'use client';
import AdminShell from '@/components/AdminShell';
import { useCallback, useEffect, useState } from 'react';
import { ShieldAlert } from 'lucide-react';
import {
  fetchAnticheat, fetchSupportEmail, adminUnblockIdentity, adminUpdateAnticheatSettings,
  adminUnlockAccount, adminSuspendAccount, adminDecideSuspension, adminBanAccount,
  adminUnbanAccount, adminResolveFlag,
  type AnticheatSummary, type AnticheatThresholds,
} from '@/lib/api';

const RULE_LABELS: Record<string, string> = {
  failed_login: 'Repeated failed logins',
  failed_admin_login: 'Repeated failed admin logins',
  rapid_register: 'Many registrations in 24h',
  referral_abuse: 'Referral abuse attempt',
  rate_limit_burst: 'Rate-limit (429) burst',
  plan_limit_exceeded: 'Upload past the plan limit',
  multi_account_device: 'Second account on one device',
  ban_candidate: 'Ban review candidate',
};

function ruleLabel(rule: string): string {
  return RULE_LABELS[rule] ?? rule;
}

function fmtDate(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export default function AdminAnticheat() {
  const [summary, setSummary] = useState<AnticheatSummary | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [supportEmail, setSupportEmail] = useState<string | null>(null);
  // Thresholds, loaded from the server and saved back to it.
  const [thresholds, setThresholds] = useState<AnticheatThresholds>({ flag_points: 100, block_points: 150, block_hours: 24, ban_limit: 2, ban_cache_ttl_seconds: 30 });
  const [confirmSave, setConfirmSave] = useState(false);
  // Account-action forms. Ban and suspend REQUIRE a reason — the
  // buttons stay disabled until one is typed.
  const [unlockEmail, setUnlockEmail] = useState('');
  const [suspendEmail, setSuspendEmail] = useState('');
  const [suspendReason, setSuspendReason] = useState('');
  const [banEmail, setBanEmail] = useState('');
  const [banReason, setBanReason] = useState('');
  const [unbanEmail, setUnbanEmail] = useState('');

  const load = useCallback(async () => {
    setError('');
    try {
      const s = await fetchAnticheat();
      setSummary(s);
      setThresholds(s.thresholds);
      setLoaded(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load anti-cheat data.');
    }
  }, []);

  useEffect(() => {
    load();
    fetchSupportEmail().then(setSupportEmail).catch(() => setSupportEmail(null));
  }, [load]);

  async function run(action: () => Promise<string>, after?: () => void) {
    setBusy(true); setError(''); setMessage('');
    try {
      setMessage(await action());
      after?.();
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'That did not work. Try again.');
    }
    setBusy(false);
  }

  async function saveThresholds() {
    await run(async () => {
      const saved = await adminUpdateAnticheatSettings({ ...thresholds, confirm: true });
      setThresholds(saved);
      setConfirmSave(false);
      return `Thresholds saved: flag at ${saved.flag_points} points, block at ${saved.block_points} points for ${saved.block_hours} hours, ban review after ${saved.ban_limit} temporary blocks, ban cache ${saved.ban_cache_ttl_seconds ?? 30}s.`;
    });
  }

  const totals = summary?.totals ?? {
    events_total: 0, events_today: 0, flagged: 0, active_blocks: 0,
    pending_suspensions: 0, active_bans: 0, open_flags: 0,
  };
  const minBan = summary?.min_ban_limit ?? 2;
  const maxBan = summary?.max_ban_limit ?? 10;
  const minTtl = thresholds.ban_cache_ttl_min ?? 15;
  const maxTtl = thresholds.ban_cache_ttl_max ?? 30;

  return (
    <AdminShell active="anticheat" title="Anti-cheat">
      <div className="mt-2 flex gap-3 rounded-xl border border-[var(--ss-warn)] bg-[var(--ss-warn)]/5 p-4">
        <ShieldAlert size={20} className="mt-0.5 shrink-0 text-[var(--ss-warn)]" />
        <p className="text-sm leading-relaxed text-[var(--ss-text)]">
          Abuse signals, flagged actors and temporary blocks. Points go to the <strong>actor</strong> (IP address or device),
          never to the account being attacked — and scores are heuristics for a human to review,
          <strong> not verdicts</strong>. A wrong password only locks logins for a while, never a ban.
          A permanent ban is always your decision, never automatic, and it needs a reason.
          {supportEmail && <> Banned and suspended users are told to contact support at <strong>{supportEmail}</strong>.</>}
        </p>
      </div>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <section className="card mt-6 p-5">
        <h2 className="section-title">Thresholds</h2>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">
          An actor is flagged for review at the flag points, and temporarily blocked at the block points for the block hours.
          The ban limit is how many temporary blocks in 30 days flag the actor for a manual ban review — it never bans anyone
          on its own. Saved on the server, effective immediately.
        </p>
        {!loaded ? (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading…</p>
        ) : (
          <>
            <div className="mt-4 flex flex-wrap items-end gap-3">
              <div>
                <label className="label" htmlFor="flag-points">Flag at (points)</label>
                <input id="flag-points" className="input w-24" type="number" min={1} value={thresholds.flag_points}
                  onChange={(e) => setThresholds((t) => ({ ...t, flag_points: Number(e.target.value) }))} disabled={busy} />
              </div>
              <div>
                <label className="label" htmlFor="block-points">Block at (points)</label>
                <input id="block-points" className="input w-24" type="number" min={1} value={thresholds.block_points}
                  onChange={(e) => setThresholds((t) => ({ ...t, block_points: Number(e.target.value) }))} disabled={busy} />
              </div>
              <div>
                <label className="label" htmlFor="block-hours">Block for (hours, max 24)</label>
                <input id="block-hours" className="input w-24" type="number" min={1} max={24} value={thresholds.block_hours}
                  onChange={(e) => setThresholds((t) => ({ ...t, block_hours: Number(e.target.value) }))} disabled={busy} />
              </div>
              <div>
                <label className="label" htmlFor="ban-limit">Ban review after (blocks, {minBan}–{maxBan})</label>
                <input id="ban-limit" className="input w-24" type="number" min={minBan} max={maxBan} value={thresholds.ban_limit}
                  onChange={(e) => setThresholds((t) => ({ ...t, ban_limit: Number(e.target.value) }))} disabled={busy} />
              </div>
              <div>
                <label className="label" htmlFor="ban-cache-ttl">Ban cache (seconds, {minTtl}–{maxTtl})</label>
                <input id="ban-cache-ttl" className="input w-24" type="number" min={minTtl} max={maxTtl} value={thresholds.ban_cache_ttl_seconds ?? 30}
                  onChange={(e) => setThresholds((t) => ({ ...t, ban_cache_ttl_seconds: Number(e.target.value) }))} disabled={busy} />
              </div>
            </div>
            <p className="mt-2 text-xs text-[var(--ss-faint)]">The ban cache holds a ban/suspension answer for this many seconds. Sensitive actions (render, publish, payments) always check the ban records directly and never use the cache. Clearing happens the moment an admin bans or unbans.</p>
            <label className="mt-4 flex items-start gap-2 text-left text-sm text-[var(--ss-text)]" htmlFor="confirm-thresholds">
              <input id="confirm-thresholds" type="checkbox" className="mt-1 h-4 w-4 shrink-0 accent-[var(--ss-accent)]"
                checked={confirmSave} onChange={(e) => setConfirmSave(e.target.checked)} disabled={busy} />
              <span>I understand this changes the limits for every user, effective immediately.</span>
            </label>
            <button className="btn-primary mt-4" onClick={saveThresholds}
              disabled={busy || !confirmSave || thresholds.ban_limit < minBan || thresholds.ban_limit > maxBan || thresholds.flag_points < 1 || thresholds.block_points < 1 || thresholds.block_hours < 1 || thresholds.block_hours > 24 || (thresholds.ban_cache_ttl_seconds ?? 30) < minTtl || (thresholds.ban_cache_ttl_seconds ?? 30) > maxTtl}>
              {busy ? 'Saving…' : 'Save thresholds'}
            </button>
            {!confirmSave && <p className="mt-2 text-xs text-[var(--ss-faint)]">Tick the confirmation box to save.</p>}
          </>
        )}
      </section>

      <div className="mt-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {[
          { label: 'Events today', value: totals.events_today },
          { label: 'Flagged for review', value: totals.flagged },
          { label: 'Active blocks', value: totals.active_blocks },
          { label: 'Suspensions waiting', value: totals.pending_suspensions },
          { label: 'Active bans', value: totals.active_bans },
          { label: 'Open flags', value: totals.open_flags },
          { label: 'Total events', value: totals.events_total },
        ].map((c) => (
          <div key={c.label} className="card p-5">
            <p className="stat-num tabular-nums">{c.value}</p>
            <p className="mt-1 text-xs font-medium uppercase tracking-wide text-[var(--ss-muted)]">{c.label}</p>
          </div>
        ))}
      </div>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Account actions</h2>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">
          One-click actions on one account. Unlock clears a login lock. Suspend blocks login until you decide.
          Ban is permanent and needs a reason — it also stops the subscription and autopay and revokes API keys and scheduled posts.
          Unban clears every block, counter and flag for the account in one step.
        </p>
        <div className="mt-4 grid gap-4 md:grid-cols-2">
          <div className="rounded-xl border border-white/10 p-4">
            <h3 className="font-semibold">Unlock an account</h3>
            <label className="label mt-3" htmlFor="unlock-email">Email</label>
            <input id="unlock-email" type="email" className="input" value={unlockEmail} onChange={(e) => setUnlockEmail(e.target.value)} placeholder="user@example.com" autoComplete="off" />
            <button className="btn-primary mt-3" disabled={busy || !unlockEmail.trim()}
              onClick={() => run(() => adminUnlockAccount(unlockEmail.trim().toLowerCase()), () => setUnlockEmail(''))}>
              Unlock
            </button>
          </div>
          <div className="rounded-xl border border-white/10 p-4">
            <h3 className="font-semibold">Suspend an account (pending review)</h3>
            <label className="label mt-3" htmlFor="suspend-email">Email</label>
            <input id="suspend-email" type="email" className="input" value={suspendEmail} onChange={(e) => setSuspendEmail(e.target.value)} placeholder="user@example.com" autoComplete="off" />
            <label className="label mt-3" htmlFor="suspend-reason">Reason (required)</label>
            <input id="suspend-reason" className="input" value={suspendReason} onChange={(e) => setSuspendReason(e.target.value)} placeholder="Why is this account suspended?" autoComplete="off" />
            <button className="btn-primary mt-3" disabled={busy || !suspendEmail.trim() || !suspendReason.trim()}
              onClick={() => run(async () => {
                const s = await adminSuspendAccount(suspendEmail.trim().toLowerCase(), suspendReason.trim());
                return `Suspended ${s.email} pending review. A decision is due within 24 hours.`;
              }, () => { setSuspendEmail(''); setSuspendReason(''); })}>
              Suspend
            </button>
          </div>
          <div className="rounded-xl border border-red-500/30 p-4">
            <h3 className="font-semibold">Ban an account (permanent)</h3>
            <label className="label mt-3" htmlFor="ban-email">Email</label>
            <input id="ban-email" type="email" className="input" value={banEmail} onChange={(e) => setBanEmail(e.target.value)} placeholder="user@example.com" autoComplete="off" />
            <label className="label mt-3" htmlFor="ban-reason">Reason (required — the ban will not go through without it)</label>
            <input id="ban-reason" className="input" value={banReason} onChange={(e) => setBanReason(e.target.value)} placeholder="Why is this account banned?" autoComplete="off" />
            <button className="btn-primary mt-3" disabled={busy || !banEmail.trim() || !banReason.trim()}
              onClick={() => run(async () => {
                await adminBanAccount(banEmail.trim().toLowerCase(), banReason.trim());
                return `Banned ${banEmail.trim().toLowerCase()}. Subscription and autopay stopped, API keys and scheduled posts revoked.`;
              }, () => { setBanEmail(''); setBanReason(''); })}>
              Ban
            </button>
          </div>
          <div className="rounded-xl border border-white/10 p-4">
            <h3 className="font-semibold">Unban an account</h3>
            <label className="label mt-3" htmlFor="unban-email">Email</label>
            <input id="unban-email" type="email" className="input" value={unbanEmail} onChange={(e) => setUnbanEmail(e.target.value)} placeholder="user@example.com" autoComplete="off" />
            <button className="btn-primary mt-3" disabled={busy || !unbanEmail.trim()}
              onClick={() => run(() => adminUnbanAccount(unbanEmail.trim().toLowerCase()), () => setUnbanEmail(''))}>
              Unban
            </button>
          </div>
        </div>
      </section>

      <section className="card mt-6 p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="section-title">Points per actor ({summary?.flagged.length ?? 0})</h2>
          <button className="btn-ghost" onClick={load} disabled={busy}>Refresh</button>
        </div>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">Points in the last 24 hours, per IP address or device. A flag means &ldquo;look at this&rdquo; — it is not proof of abuse.</p>
        {!loaded ? (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading…</p>
        ) : (summary?.flagged.length ?? 0) === 0 ? (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">No actor has reached the flag limit.</p>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full min-w-[560px] text-left text-sm">
              <thead>
                <tr className="border-b border-white/10 text-[var(--ss-muted)]">
                  <th className="py-2 pr-3 font-medium">Actor</th>
                  <th className="py-2 pr-3 font-medium">Points</th>
                  <th className="py-2 font-medium">Signals</th>
                </tr>
              </thead>
              <tbody>
                {summary?.flagged.map((f) => (
                  <tr key={f.identity} className="border-b border-white/5">
                    <td className="py-3 pr-3 font-mono text-xs">{f.identity}</td>
                    <td className="py-3 pr-3">{f.score}</td>
                    <td className="py-3 text-[var(--ss-muted)]">{f.flags.map(ruleLabel).join(', ')}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Active blocks ({summary?.active_blocks.length ?? 0})</h2>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">Temporary actor blocks. The score and flags stay as history when a block is lifted — only the block itself is cleared.</p>
        {!loaded ? (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading…</p>
        ) : (summary?.active_blocks.length ?? 0) === 0 ? (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">No one is blocked right now.</p>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full min-w-[560px] text-left text-sm">
              <thead>
                <tr className="border-b border-white/10 text-[var(--ss-muted)]">
                  <th className="py-2 pr-3 font-medium">Actor</th>
                  <th className="py-2 pr-3 font-medium">Blocked until</th>
                  <th className="py-2 pr-3 font-medium">Reason</th>
                  <th className="py-2 font-medium">Action</th>
                </tr>
              </thead>
              <tbody>
                {summary?.active_blocks.map((b) => (
                  <tr key={b.identity} className="border-b border-white/5">
                    <td className="py-3 pr-3 font-mono text-xs">{b.identity}</td>
                    <td className="py-3 pr-3 text-[var(--ss-muted)]">{fmtDate(b.blocked_until)}</td>
                    <td className="py-3 pr-3 text-[var(--ss-muted)]">{b.reason || '—'}</td>
                    <td className="py-3">
                      <button className="btn-primary px-3 py-1 text-xs" onClick={() => run(() => adminUnblockIdentity(b.identity))} disabled={busy}>
                        Unblock
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Suspensions waiting for a decision ({summary?.suspensions.length ?? 0})</h2>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">Login is blocked while a suspension waits. Decide within 24 hours: Lift lets the account sign in again, Confirm keeps the suspension standing.</p>
        {!loaded ? (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading…</p>
        ) : (summary?.suspensions.length ?? 0) === 0 ? (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">No suspensions waiting for a decision.</p>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full min-w-[640px] text-left text-sm">
              <thead>
                <tr className="border-b border-white/10 text-[var(--ss-muted)]">
                  <th className="py-2 pr-3 font-medium">Email</th>
                  <th className="py-2 pr-3 font-medium">Reason</th>
                  <th className="py-2 pr-3 font-medium">Decision due</th>
                  <th className="py-2 font-medium">Action</th>
                </tr>
              </thead>
              <tbody>
                {summary?.suspensions.map((s) => (
                  <tr key={s.id} className="border-b border-white/5 align-top">
                    <td className="py-3 pr-3 font-mono text-xs">{s.email}</td>
                    <td className="py-3 pr-3 text-[var(--ss-muted)]">{s.reason}{s.evidence ? ` — ${s.evidence}` : ''}</td>
                    <td className="whitespace-nowrap py-3 pr-3 text-[var(--ss-muted)]">{fmtDate(s.review_due_at)}</td>
                    <td className="py-3">
                      <div className="flex gap-2">
                        <button className="btn-primary px-3 py-1 text-xs" disabled={busy}
                          onClick={() => run(async () => { await adminDecideSuspension(s.id, 'lift'); return `Suspension lifted — ${s.email} can sign in again.`; })}>
                          Lift
                        </button>
                        <button className="btn-ghost px-3 py-1 text-xs" disabled={busy}
                          onClick={() => run(async () => { await adminDecideSuspension(s.id, 'confirm'); return `Suspension confirmed for ${s.email}.`; })}>
                          Confirm
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Bans ({summary?.bans.length ?? 0})</h2>
        {!loaded ? (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading…</p>
        ) : (summary?.bans.length ?? 0) === 0 ? (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">No active bans.</p>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full min-w-[640px] text-left text-sm">
              <thead>
                <tr className="border-b border-white/10 text-[var(--ss-muted)]">
                  <th className="py-2 pr-3 font-medium">Email</th>
                  <th className="py-2 pr-3 font-medium">Reason</th>
                  <th className="py-2 pr-3 font-medium">Banned by</th>
                  <th className="py-2 pr-3 font-medium">Banned at</th>
                  <th className="py-2 font-medium">Action</th>
                </tr>
              </thead>
              <tbody>
                {summary?.bans.map((b) => (
                  <tr key={b.id} className="border-b border-white/5 align-top">
                    <td className="py-3 pr-3 font-mono text-xs">{b.email}</td>
                    <td className="py-3 pr-3 text-[var(--ss-muted)]">{b.reason}</td>
                    <td className="py-3 pr-3 text-[var(--ss-muted)]">{b.banned_by || '—'}</td>
                    <td className="whitespace-nowrap py-3 pr-3 text-[var(--ss-muted)]">{fmtDate(b.created_at)}</td>
                    <td className="py-3">
                      <button className="btn-primary px-3 py-1 text-xs" disabled={busy}
                        onClick={() => run(() => adminUnbanAccount(b.email))}>
                        Unban
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Open flags ({summary?.open_flags.length ?? 0})</h2>
        {!loaded ? (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading…</p>
        ) : (summary?.open_flags.length ?? 0) === 0 ? (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">No open flags.</p>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full min-w-[640px] text-left text-sm">
              <thead>
                <tr className="border-b border-white/10 text-[var(--ss-muted)]">
                  <th className="py-2 pr-3 font-medium">Account</th>
                  <th className="py-2 pr-3 font-medium">Signal</th>
                  <th className="py-2 pr-3 font-medium">Reason</th>
                  <th className="py-2 pr-3 font-medium">Raised</th>
                  <th className="py-2 font-medium">Action</th>
                </tr>
              </thead>
              <tbody>
                {summary?.open_flags.map((f) => (
                  <tr key={f.id} className="border-b border-white/5 align-top">
                    <td className="py-3 pr-3 font-mono text-xs">{f.account_email || f.actor_device_id || f.actor_ip || '—'}</td>
                    <td className="py-3 pr-3">{ruleLabel(f.rule)}</td>
                    <td className="py-3 pr-3 text-[var(--ss-muted)]">{f.reason || '—'}</td>
                    <td className="whitespace-nowrap py-3 pr-3 text-[var(--ss-muted)]">{fmtDate(f.created_at)}</td>
                    <td className="py-3">
                      <button className="btn-primary px-3 py-1 text-xs" disabled={busy}
                        onClick={() => run(async () => { await adminResolveFlag(f.id); return `Flag ${f.id} resolved.`; })}>
                        Resolve
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Security events ({summary?.recent_events.length ?? 0})</h2>
        {!loaded ? (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading…</p>
        ) : (summary?.recent_events.length ?? 0) === 0 ? (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">No anti-cheat events recorded yet.</p>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full min-w-[640px] text-left text-sm">
              <thead>
                <tr className="border-b border-white/10 text-[var(--ss-muted)]">
                  <th className="py-2 pr-3 font-medium">Time</th>
                  <th className="py-2 pr-3 font-medium">Signal</th>
                  <th className="py-2 pr-3 font-medium">Points</th>
                  <th className="py-2 pr-3 font-medium">Actor</th>
                  <th className="py-2 pr-3 font-medium">Account</th>
                  <th className="py-2 font-medium">Detail</th>
                </tr>
              </thead>
              <tbody>
                {summary?.recent_events.map((e, i) => (
                  <tr key={`${e.id ?? e.created_at ?? i}-${i}`} className="border-b border-white/5 align-top">
                    <td className="whitespace-nowrap py-3 pr-3 text-[var(--ss-muted)]">{fmtDate(e.created_at)}</td>
                    <td className="py-3 pr-3">{ruleLabel(e.rule)}</td>
                    <td className="py-3 pr-3">{e.points}</td>
                    <td className="py-3 pr-3 font-mono text-xs">{e.actor_device_id ? `device:${e.actor_device_id}` : e.actor_ip ? `ip:${e.actor_ip}` : '—'}</td>
                    <td className="py-3 pr-3 font-mono text-xs">{e.account_email || '—'}</td>
                    <td className="py-3 text-[var(--ss-muted)]">{e.evidence || e.source || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Audit log ({summary?.recent_audit.length ?? 0})</h2>
        {!loaded ? (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading…</p>
        ) : (summary?.recent_audit.length ?? 0) === 0 ? (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">No audit entries yet.</p>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full min-w-[640px] text-left text-sm">
              <thead>
                <tr className="border-b border-white/10 text-[var(--ss-muted)]">
                  <th className="py-2 pr-3 font-medium">Time</th>
                  <th className="py-2 pr-3 font-medium">Action</th>
                  <th className="py-2 pr-3 font-medium">Actor</th>
                  <th className="py-2 pr-3 font-medium">Target</th>
                  <th className="py-2 font-medium">Detail</th>
                </tr>
              </thead>
              <tbody>
                {summary?.recent_audit.map((a, i) => (
                  <tr key={`${a.id ?? a.created_at ?? i}-${i}`} className="border-b border-white/5 align-top">
                    <td className="whitespace-nowrap py-3 pr-3 text-[var(--ss-muted)]">{fmtDate(a.created_at)}</td>
                    <td className="py-3 pr-3 font-mono text-xs">{a.action}</td>
                    <td className="py-3 pr-3 font-mono text-xs">{a.actor || a.admin_email || '—'}</td>
                    <td className="py-3 pr-3 font-mono text-xs">{a.target || '—'}</td>
                    <td className="py-3 text-[var(--ss-muted)]">{a.detail || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </AdminShell>
  );
}
