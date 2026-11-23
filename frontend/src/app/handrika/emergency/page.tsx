'use client';
import AdminShell from '@/components/AdminShell';
import { useRef, useState } from 'react';
import {
  adminDeleteKnownIp, adminEmergencyEvents, adminFetchEmergency, adminLockdown, adminUnlock, adminUpdateEmergency,
  type EmergencySettings, type SecurityEvent,
} from '@/lib/api';

const TRIGGER_LABELS: Record<string, string> = {
  admin_login_burst: 'Admin-login burst (10 failed admin-token attempts in 1 min)',
  sqli_burst: 'SQL-injection burst (3 SQLi-shaped requests in 1 min)',
  auth_failures: 'Mass auth failures (50 HTTP 401/403 in 1 min)',
  mass_delete: 'Mass delete attempts (5 DELETEs in 1 min)',
  new_admin_ip: 'Admin token from a new IP',
};

export default function AdminEmergency() {
  const [token, setToken] = useState('');
  const [state, setState] = useState<EmergencySettings | null>(null);
  const [events, setEvents] = useState<SecurityEvent[]>([]);
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [alarmOn, setAlarmOn] = useState(false);
  const [confirmRemoveIp, setConfirmRemoveIp] = useState<string | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);

  async function load() {
    // No typed token needed when signed in: the API layer falls back
    // to the admin session token from /handrika/login.
    setBusy(true); setError(''); setNotice('');
    try {
      const s = await adminFetchEmergency(token.trim());
      setState(s); setEvents(s.events ?? []);
      setNotice('Loaded.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not load.'); setState(null); }
    setBusy(false);
  }

  async function refreshEvents() {
    try { setEvents(await adminEmergencyEvents(token.trim())); } catch { /* keep the old list */ }
  }

  async function lock() {
    setBusy(true); setError(''); setNotice('');
    try {
      const s = await adminLockdown(token.trim(), reason.trim() || undefined);
      setState((prev) => (prev ? { ...prev, lockdown: s.lockdown, reason: s.reason, triggered_by: s.triggered_by, triggered_at: s.triggered_at } : prev));
      setNotice(`LOCKDOWN ENGAGED — everything is paused, nothing is lost. ${s.paused_jobs ?? ''}`);
      await refreshEvents();
    } catch (e) { setError(e instanceof Error ? e.message : 'Lockdown failed.'); }
    setBusy(false);
  }

  async function unlock() {
    setBusy(true); setError(''); setNotice('');
    try {
      const s = await adminUnlock(token.trim());
      // Re-fetch the full state: unlocking TRUSTS this device/IP, so
      // the known-IP list below must show it right away.
      const fresh = await adminFetchEmergency(token.trim());
      setState(fresh); setEvents(fresh.events ?? []);
      setNotice(`Lockdown released — paused jobs resumed where they stopped. This device/IP is now trusted and listed under Known admin IPs below.${s.paused_jobs ? ` (${s.paused_jobs} job(s) resumed.)` : ''}`);
      await refreshEvents();
    } catch (e) { setError(e instanceof Error ? e.message : 'Unlock failed.'); }
    setBusy(false);
  }

  async function removeKnownIp(ip: string) {
    // Two-step confirm: first click arms it, second click deletes.
    if (confirmRemoveIp !== ip) { setConfirmRemoveIp(ip); return; }
    setConfirmRemoveIp(null);
    setBusy(true); setError(''); setNotice('');
    try {
      const res = await adminDeleteKnownIp(token.trim(), ip);
      setState((prev) => (prev ? { ...prev, known_admin_ips: res.known_admin_ips } : prev));
      setNotice(`Removed ${ip} from the known admin IPs. The next admin sign-in from that IP will be treated as new — and will lock the app down if the “Admin token from a new IP” trigger is ON.`);
      await refreshEvents();
    } catch (e) { setError(e instanceof Error ? e.message : 'Remove failed.'); }
    setBusy(false);
  }

  async function toggleTrigger(key: string, value: boolean) {
    if (!state) return;
    setBusy(true); setError('');
    try {
      const s = await adminUpdateEmergency(token.trim(), { auto_lockdown: { [key]: value } });
      setState((prev) => (prev ? { ...prev, auto_lockdown: s.auto_lockdown } : prev));
    } catch (e) { setError(e instanceof Error ? e.message : 'Update failed.'); }
    setBusy(false);
  }

  function soundAlarm() {
    const el = audioRef.current;
    if (!el) return;
    el.volume = 0.6;
    void el.play().then(() => setAlarmOn(true)).catch(() => setError('Browser blocked the alarm sound — click again to allow audio.'));
  }

  function stopAlarm() {
    const el = audioRef.current;
    if (!el) return;
    el.pause();
    el.currentTime = 0;
    setAlarmOn(false);
  }

  return (
    <AdminShell active="emergency" title="Emergency lockdown & alarm">
      <p className="mt-2 text-gray-400">
        If an intruder enters the servers, lockdown freezes everything: the app still opens and read-only pages keep
        working, but every mutating action (sign-up, login, upload, render, payments, deletes) answers 503 and all
        in-flight jobs PAUSE — never deleted, never failed. Unlock resumes every job exactly where it stopped.
        Triggers below can engage lockdown automatically; each one can be switched off.
      </p>

      <div className="card mt-6 p-5">
        <label className="label" htmlFor="admin-token">Admin token</label>
        <div className="flex flex-col gap-3 sm:flex-row">
          <input id="admin-token" type="password" className="input flex-1" value={token} onChange={(e) => setToken(e.target.value)} placeholder="ADMIN_TOKEN from backend .env" autoComplete="off" />
          <button className="btn-primary justify-center" onClick={load} disabled={busy}>{busy ? 'Loading…' : 'Load'}</button>
        </div>
        {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
        {notice && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{notice}</p>}
      </div>

      {state && (
        <>
          <section className={`card mt-6 p-5 ${state.lockdown ? 'border-2 border-red-500' : ''}`}>
            <h2 className="text-xl font-bold">
              Status: {state.lockdown ? '🚨 LOCKDOWN ON — everything paused' : '✅ Live'}
            </h2>
            {state.lockdown && (
              <>
                <p className="mt-2 text-sm text-red-300">Reason: {state.reason ?? '—'}</p>
                <p className="mt-1 text-sm text-gray-400">Triggered by: {state.triggered_by ?? '—'}{state.triggered_at ? ` at ${new Date(state.triggered_at * 1000).toLocaleString()}` : ''}</p>
                <p className="mt-1 text-sm text-gray-400">Paused jobs: {state.paused_jobs} — they will resume where they stopped on unlock. Nothing is lost.</p>
              </>
            )}
            <label className="label mt-4" htmlFor="lock-reason">Lockdown reason (shown to users)</label>
            <input id="lock-reason" type="text" className="input w-full" value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Suspected intrusion from 203.0.113.44" />
            <div className="mt-4 flex flex-wrap gap-3">
              <button className="btn-primary justify-center bg-red-600 hover:bg-red-700" disabled={busy || state.lockdown} onClick={() => void lock()}>🔒 ENGAGE LOCKDOWN</button>
              <button className="btn-primary justify-center" disabled={busy || !state.lockdown} onClick={() => void unlock()}>🔓 Release lockdown (resume jobs)</button>
            </div>
          </section>

          <section className="card mt-6 p-5">
            <h2 className="text-xl font-bold">🔊 Emergency alarm</h2>
            <p className="mt-2 text-sm text-gray-400">
              A generated two-tone siren (6 seconds, loopable, no copyrighted sound). Browsers block autoplay, so the
              alarm only ever starts after you click — it then loops until you stop it. Users see a speaker icon +
              “Alarm active” in the red banner; no sound is autoplayed for them.
            </p>
            <audio ref={audioRef} src="/emergency-alarm.mp3" loop preload="auto" />
            <div className="mt-4 flex flex-wrap gap-3">
              <button className="btn-primary justify-center bg-red-600 hover:bg-red-700" onClick={soundAlarm} disabled={alarmOn}>🔊 Sound the alarm</button>
              <button className="btn-primary justify-center" onClick={stopAlarm} disabled={!alarmOn}>Stop alarm</button>
              {alarmOn && <span className="self-center text-sm font-bold text-red-300">Alarm sounding (looping)…</span>}
            </div>
          </section>

          <section className="card mt-6 p-5">
            <h2 className="text-xl font-bold">Auto-lockdown triggers</h2>
            <p className="mt-2 text-sm text-gray-400">Each trigger logs a security event. When its switch is ON, crossing the threshold engages lockdown automatically.</p>
            <ul className="mt-4 space-y-3">
              {Object.entries(TRIGGER_LABELS).map(([key, label]) => (
                <li key={key} className="flex items-center justify-between gap-3">
                  <span className="text-sm">{label}</span>
                  <button
                    className={`rounded-full px-4 py-1 text-sm font-bold ${state.auto_lockdown?.[key] ? 'bg-green-600 text-white' : 'bg-white/10 text-gray-300'}`}
                    disabled={busy}
                    onClick={() => void toggleTrigger(key, !state.auto_lockdown?.[key])}
                    aria-pressed={!!state.auto_lockdown?.[key]}
                  >
                    {state.auto_lockdown?.[key] ? 'AUTO-LOCK ON' : 'OFF'}
                  </button>
                </li>
              ))}
            </ul>
          </section>

          <section className="card mt-6 p-5">
            <h2 className="text-xl font-bold">Known admin IPs</h2>
            <p className="mt-2 text-sm text-gray-400">
              These are the devices/IPs the app already trusts. Unlocking trusts the device/IP you unlock from — it
              appears here right after you release a lockdown. Removing an IP un-trusts that device: the next admin
              sign-in from it is treated as new, and locks the app down if the “Admin token from a new IP” trigger
              above is ON.
            </p>
            {!state.known_admin_ips?.length ? (
              <p className="mt-3 text-sm text-gray-400">None recorded yet (the first admin request records it).</p>
            ) : (
              <ul className="mt-4 space-y-2">
                {state.known_admin_ips.map((ip) => (
                  <li key={ip} className="flex items-center justify-between gap-3 rounded-lg border border-white/10 p-3 text-sm">
                    <span className="font-mono">{ip}</span>
                    {confirmRemoveIp === ip ? (
                      <span className="flex gap-2">
                        <button className="rounded-full bg-red-600 px-3 py-1 text-xs font-bold text-white" disabled={busy} onClick={() => void removeKnownIp(ip)}>Confirm remove</button>
                        <button className="rounded-full bg-white/10 px-3 py-1 text-xs font-bold text-gray-300" disabled={busy} onClick={() => setConfirmRemoveIp(null)}>Cancel</button>
                      </span>
                    ) : (
                      <button className="rounded-full bg-white/10 px-3 py-1 text-xs font-bold text-gray-300" disabled={busy} onClick={() => void removeKnownIp(ip)}>Remove</button>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="card mt-6 p-5">
            <div className="flex items-center justify-between gap-3">
              <h2 className="text-xl font-bold">Security event log</h2>
              <button className="btn-ghost" onClick={() => void refreshEvents()} disabled={busy}>Refresh</button>
            </div>
            {events.length === 0 ? (
              <p className="mt-3 text-sm text-gray-400">No security events yet.</p>
            ) : (
              <ol className="mt-4 space-y-2">
                {events.slice(0, 30).map((ev) => (
                  <li key={ev.id} className="rounded-lg border border-white/10 p-3 text-sm">
                    <span className="font-bold">{ev.type}</span>
                    {' · '}
                    <span className="text-gray-400">{new Date(ev.at * 1000).toLocaleString()}</span>
                    {' · '}
                    <span className="text-gray-400">IP {ev.ip}</span>
                    {ev.auto_locked && <span className="ml-2 rounded-full bg-red-600 px-2 py-0.5 text-xs font-bold">AUTO-LOCKED</span>}
                    <p className="mt-1 text-gray-300">{ev.detail}</p>
                  </li>
                ))}
              </ol>
            )}
          </section>
        </>
      )}
    </AdminShell>
  );
}
