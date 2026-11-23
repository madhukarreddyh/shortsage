'use client';
import AdminShell from '@/components/AdminShell';
import { useState } from 'react';
import { adminFetchDevices, adminFetchReferrals, adminSetReferralCode, adminUnbindDevice, adminUpdateReferrals, type ReferralSettings } from '@/lib/api';

type AdminData = Awaited<ReturnType<typeof adminFetchReferrals>>;
type DevicesData = Awaited<ReturnType<typeof adminFetchDevices>>;

const NUM_FIELDS: { key: keyof ReferralSettings; label: string }[] = [
  { key: 'max_referrals_per_user', label: 'Max referrals per user' },
  { key: 'referrer_reward_minutes', label: 'Referrer reward — minutes' },
  { key: 'referrer_reward_credits', label: 'Referrer reward — credits' },
  { key: 'referee_reward_minutes', label: 'Referee reward — minutes' },
  { key: 'referee_reward_credits', label: 'Referee reward — credits' },
  { key: 'upgrade_bonus_credits', label: 'Upgrade bonus — credits (0 = off)' },
];

export default function AdminReferrals() {
  const [token, setToken] = useState('');
  const [data, setData] = useState<AdminData | null>(null);
  const [devices, setDevices] = useState<DevicesData | null>(null);
  const [settings, setSettings] = useState<ReferralSettings | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    // No typed token needed when signed in: the API layer falls back
    // to the admin session token from /handrika/login.
    setBusy(true); setError(''); setMessage('');
    try {
      const [r, d] = await Promise.all([adminFetchReferrals(token.trim()), adminFetchDevices(token.trim())]);
      setData(r); setDevices(d); setSettings(r.settings);
      setMessage('Loaded.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not load.'); setData(null); setDevices(null); }
    setBusy(false);
  }

  async function saveSettings() {
    if (!settings) return;
    setBusy(true); setError(''); setMessage('');
    try {
      const updated = await adminUpdateReferrals(token.trim(), settings);
      setSettings(updated);
      setMessage(`Referral rules saved — max ${updated.max_referrals_per_user} referrals per user, referrer +${updated.referrer_reward_credits} credits / +${updated.referrer_reward_minutes} min.`);
    } catch (e) { setError(e instanceof Error ? e.message : 'Save failed.'); }
    setBusy(false);
  }

  async function toggleCode(code: string, disabled: boolean) {
    setBusy(true); setError(''); setMessage('');
    try { setMessage(await adminSetReferralCode(token.trim(), code, disabled)); await load(); }
    catch (e) { setError(e instanceof Error ? e.message : 'Action failed.'); }
    setBusy(false);
  }

  async function unbind(userEmail: string) {
    setBusy(true); setError(''); setMessage('');
    try { setMessage(await adminUnbindDevice(token.trim(), userEmail)); await load(); }
    catch (e) { setError(e instanceof Error ? e.message : 'Unbind failed.'); }
    setBusy(false);
  }

  return (
    <AdminShell active="referrals" title="Referrals & Devices">
      <p className="mt-2 text-gray-400">Refer-and-earn rules are admin-configurable. Rewards are paid only after the referred user verifies their email. One account per device is enforced server-side; only an admin can unbind a device.</p>

      <div className="card mt-6 p-5">
        <label className="label" htmlFor="admin-token">Admin token</label>
        <div className="flex flex-col gap-3 sm:flex-row">
          <input id="admin-token" type="password" className="input flex-1" value={token} onChange={(e) => setToken(e.target.value)} placeholder="ADMIN_TOKEN from backend .env" autoComplete="off" />
          <button className="btn-primary justify-center" onClick={load} disabled={busy}>{busy ? 'Loading…' : 'Load'}</button>
        </div>
        {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
        {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
      </div>

      {settings && (
        <section className="card mt-6 p-5">
          <h2 className="text-xl font-bold">Referral rules</h2>
          <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {NUM_FIELDS.map((f) => (
              <div key={f.key}>
                <label className="label" htmlFor={`ref-${f.key}`}>{f.label}</label>
                <input id={`ref-${f.key}`} type="number" min={0} className="input" value={Number(settings[f.key])} onChange={(e) => setSettings({ ...settings, [f.key]: Number(e.target.value) })} />
              </div>
            ))}
          </div>
          <p className="mt-2 text-xs text-gray-500">Reward is paid on email verification (signup_verified). Self-referral, same-device referral and referrals beyond the limit never earn a reward. The upgrade bonus is paid when a referred user upgrades to a paid plan (Phase 6 payments).</p>
          <button className="btn-primary mt-4" onClick={saveSettings} disabled={busy}>Save referral rules</button>
        </section>
      )}

      {data && (
        <section className="card mt-6 p-5">
          <h2 className="text-xl font-bold">All referrals ({data.records.length})</h2>
          {data.records.length === 0
            ? <p className="mt-2 text-gray-400">No referrals yet.</p>
            : (
              <ul className="mt-3 space-y-2 text-sm">
                {data.records.map((r) => (
                  <li key={r.id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-[#1c1c2e] px-3 py-2">
                    <span>{r.referrer_email} → {r.referee_email} <span className="text-gray-500">({r.code})</span></span>
                    <span className={r.status === 'rewarded' ? 'text-green-300' : 'text-amber-300'}>{r.status}{r.upgrade_bonus_paid ? ' · bonus paid' : ''}</span>
                  </li>
                ))}
              </ul>
            )}
          <h3 className="mt-6 font-semibold">Referral codes</h3>
          <ul className="mt-2 space-y-2 text-sm">
            {data.users.map((u) => (
              <li key={u.email} className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-[#1c1c2e] px-3 py-2">
                <span>{u.email} — <code>{u.code}</code> · {u.count} referrals · earned {u.earned_credits} credits</span>
                <button className="btn-ghost" onClick={() => toggleCode(u.code, !u.disabled)} disabled={busy}>{u.disabled ? 'Enable code' : 'Disable code'}</button>
              </li>
            ))}
          </ul>
        </section>
      )}

      {devices && (
        <section className="card mt-6 p-5">
          <h2 className="text-xl font-bold">Device bindings — one account per device</h2>
          {devices.pending_unbind_requests.length > 0 && (
            <div className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
              <p className="font-semibold">Pending unbind requests ({devices.pending_unbind_requests.length})</p>
              {devices.pending_unbind_requests.map((r) => (
                <div key={r.id} className="mt-2 flex flex-wrap items-center justify-between gap-2">
                  <span>{r.user_email} — {r.device_id.slice(0, 12)}… {r.reason ? `“${r.reason}”` : ''}</span>
                  <button className="btn-ghost" onClick={() => unbind(r.user_email)} disabled={busy}>Approve — unbind</button>
                </div>
              ))}
            </div>
          )}
          {devices.bindings.length === 0
            ? <p className="mt-2 text-gray-400">No devices bound yet.</p>
            : (
              <ul className="mt-3 space-y-2 text-sm">
                {devices.bindings.map((b) => (
                  <li key={b.device_id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-[#1c1c2e] px-3 py-2">
                    <span className="break-all font-mono">{b.device_id}</span>
                    <span>{b.user_email}</span>
                    <button className="btn-ghost" onClick={() => unbind(b.user_email)} disabled={busy}>Unbind</button>
                  </li>
                ))}
              </ul>
            )}
          <h3 className="mt-6 font-semibold">Audit trail (latest)</h3>
          <ul className="mt-2 space-y-1 text-xs text-gray-400">
            {devices.audit_tail.slice(-10).reverse().map((a, i) => (
              <li key={i}>{new Date(a.at * 1000).toLocaleString()} — {a.event} — {a.email ?? ''} {a.detail}</li>
            ))}
          </ul>
        </section>
      )}
    </AdminShell>
  );
}
