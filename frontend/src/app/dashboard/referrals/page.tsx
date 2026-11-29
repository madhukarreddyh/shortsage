'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { ApiError, fetchMyDevices, fetchMyReferrals, requestDeviceUnbind, applyReferral, type MyDevices, type MyReferrals } from '@/lib/api';
import { getDeviceId } from '@/lib/device';
import { getSessionUser, isSignedIn } from '@/lib/auth';

/** Refer & Earn — signed-in only. The user's identity comes from the
 *  Supabase session (Bearer token); there is no email box any more.
 *  A 401 (dead session) sends the user back to /login. */
export default function ReferralsPage() {
  const router = useRouter();
  const [email, setEmail] = useState('');
  const [data, setData] = useState<MyReferrals | null>(null);
  const [devices, setDevices] = useState<MyDevices | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [applyCode, setApplyCode] = useState('');
  const [deviceId, setDeviceId] = useState('');
  // `ready` is false on the server AND on the first client render, so
  // hydration always matches. Only after mount (useEffect) do we read
  // the session from localStorage — branching on it during render
  // would make the first client render differ from the SSR output
  // (React hydration error #425).
  const [ready, setReady] = useState(false);

  function toLogin() {
    router.push('/login?next=/dashboard/referrals');
  }

  async function load() {
    setBusy(true); setError(''); setMessage('');
    try {
      const [r, d] = await Promise.all([fetchMyReferrals(), fetchMyDevices()]);
      setData(r); setDevices(d);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) { toLogin(); return; }
      setError(err instanceof Error ? err.message : 'Could not load referrals.');
      setData(null);
    }
    setBusy(false);
  }

  useEffect(() => {
    setDeviceId(getDeviceId());
    setReady(true);
    if (!isSignedIn()) { toLogin(); return; }
    setEmail(getSessionUser()?.email ?? '');
    load();
    /* eslint-disable-next-line react-hooks/exhaustive-deps */
  }, []);

  async function copyLink() {
    if (!data) return;
    try { await navigator.clipboard.writeText(data.link); setCopied(true); setTimeout(() => setCopied(false), 2000); }
    catch { setError('Copy failed — select the link and copy it manually.'); }
  }

  async function apply() {
    const code = applyCode.trim().toUpperCase();
    if (!code || !email) return;
    setBusy(true); setError(''); setMessage('');
    try { setMessage(await applyReferral(code)); setApplyCode(''); await load(); }
    catch (err) {
      if (err instanceof ApiError && err.status === 401) { toLogin(); return; }
      setError(err instanceof Error ? err.message : 'Apply failed.');
    }
    setBusy(false);
  }

  async function unbind(device: string) {
    if (!email) return;
    setBusy(true); setError(''); setMessage('');
    try { setMessage(await requestDeviceUnbind(device, 'I want to use ShortSage on a different device.')); await load(); }
    catch (err) {
      if (err instanceof ApiError && err.status === 401) { toLogin(); return; }
      setError(err instanceof Error ? err.message : 'Request failed.');
    }
    setBusy(false);
  }

  if (!ready) {
    return (
      <div>
        <h1 className="page-title md:text-4xl">Refer &amp; Earn</h1>
        <p className="mt-2 text-[var(--ss-muted)]">Loading…</p>
      </div>
    );
  }

  if (!isSignedIn()) {
    return (
      <div>
        <h1 className="page-title md:text-4xl">Refer &amp; Earn</h1>
        <p className="mt-2 text-[var(--ss-muted)]">Sign in to see your referral link and rewards.</p>
      </div>
    );
  }

  const pct = data ? Math.min(100, Math.round((data.count / Math.max(1, data.max_referrals)) * 100)) : 0;
  return (
    <div>
      <h1 className="page-title md:text-4xl">Refer &amp; Earn</h1>
      <p className="mt-1 text-[var(--ss-muted)]">Signed in as {email}. Rewards are paid once your friend&apos;s email is confirmed — right away when email verification is off, otherwise after they verify. Limit: {data?.max_referrals ?? 10} referrals per account.</p>
      {error && <p role="alert" className="mt-4 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-4 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      {data && (
        <>
          <div className="surface mt-6 p-5">
            <p className="field-label">Your referral link</p>
            <p className="mt-1 break-all font-mono text-sm text-brand">{data.link}</p>
            <div className="mt-3 flex flex-wrap gap-2">
              <button className="btn-brand" onClick={copyLink} disabled={busy}>{copied ? 'Copied!' : 'Copy link'}</button>
              <span className="rounded-lg bg-[var(--ss-raised)] px-3 py-2 text-sm text-[var(--ss-muted)]">Code: <strong>{data.code}</strong>{data.code_disabled ? ' (disabled by admin)' : ''}</span>
            </div>
            <p className="mt-3 text-sm text-[var(--ss-muted)]">You earn {data.settings.referrer_reward_credits} clips + {data.settings.referrer_reward_minutes} processing minutes per verified friend. Your friend earns {data.settings.referee_reward_credits} clips + {data.settings.referee_reward_minutes} processing minutes. Upgrade bonus: {data.settings.upgrade_bonus_credits} clips when a friend upgrades to a paid plan.</p>
          </div>

          <div className="mt-4 grid grid-cols-2 gap-4 lg:grid-cols-4">
            <div className="surface p-5"><p className="text-sm text-[var(--ss-muted)]">Referrals</p><p className="mt-1 stat-num">{data.count} / {data.max_referrals}</p></div>
            <div className="surface p-5"><p className="text-sm text-[var(--ss-muted)]">Slots left</p><p className="mt-1 stat-num">{data.remaining}</p></div>
            <div className="surface p-5"><p className="text-sm text-[var(--ss-muted)]">Earned clips</p><p className="mt-1 stat-num">{data.earned_credits}</p></div>
            <div className="surface p-5"><p className="text-sm text-[var(--ss-muted)]">Earned minutes</p><p className="mt-1 stat-num">{data.earned_minutes}</p></div>
          </div>
          {/* The earned total above is the referral record, not a
              balance. The spendable minutes live in ONE place —
              Extra minutes on the dashboard — with top-up minutes. */}
          <p className="mt-3 text-sm text-[var(--ss-muted)]">Your spendable referral minutes live in <Link href="/dashboard#credits" className="font-semibold text-brand">Extra minutes on your dashboard</Link>, together with any top-up minutes. They expire 90 days after they are earned.</p>
          <div className="mt-4 h-3 overflow-hidden rounded-lg bg-[var(--ss-raised)]" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label="Referral progress">
            <div className="h-full bg-[var(--ss-accent)]" style={{ width: `${pct}%` }} />
          </div>

          <div className="surface mt-6 p-5">
            <h2 className="section-title">Have a referral code?</h2>
            <div className="mt-3 flex flex-col gap-3 sm:flex-row">
              <input className="field flex-1" value={applyCode} onChange={(e) => setApplyCode(e.target.value.toUpperCase())} placeholder="Enter code, e.g. AB12CD34" />
              <button className="btn-brand justify-center" onClick={apply} disabled={busy || !applyCode.trim()}>Apply code</button>
            </div>
          </div>

          <div className="surface mt-6 p-5">
            <h2 className="section-title">People you referred</h2>
            {data.referrals.length === 0
              ? <p className="mt-2 text-[var(--ss-muted)]">No referrals yet. Share your link — the first reward lands when your friend verifies their email.</p>
              : (
                <ul className="mt-3 space-y-2">
                  {data.referrals.map((r) => (
                    <li key={r.id} className="flex items-center justify-between gap-2 rounded-lg bg-[var(--ss-raised)] px-3 py-2 text-sm">
                      <span>{r.referee_email_masked}</span>
                      <span className={r.status === 'rewarded' ? 'text-green-300' : 'text-amber-300'}>{r.status === 'rewarded' ? 'Rewarded' : 'Waiting for email verification'}</span>
                    </li>
                  ))}
                </ul>
              )}
          </div>
        </>
      )}

      <div className="surface mt-6 p-5">
        <h2 className="section-title">This device</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">One account per device. This browser&apos;s device id is <code className="break-all font-mono text-[var(--ss-text)]">{deviceId || '…'}</code>. If another account tries to register or log in from this device, it is blocked. Only an admin can unbind a device — you can request it below.</p>
        {devices?.devices.map((d) => (
          <div key={d.device_id} className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg bg-[var(--ss-raised)] px-3 py-2 text-sm">
            <span className="break-all font-mono">{d.device_id}</span>
            <button className="btn-outline" onClick={() => unbind(d.device_id)} disabled={busy}>Request unbind</button>
          </div>
        ))}
        {(devices?.unbind_requests ?? []).filter((r) => r.status === 'pending').map((r) => (
          <p key={r.id} className="mt-2 text-sm text-amber-300">Unbind request pending for {r.device_id.slice(0, 8)}… — waiting for admin approval.</p>
        ))}
      </div>
      {busy && <p className="mt-3 text-sm text-[var(--ss-muted)]">Loading…</p>}
    </div>
  );
}
