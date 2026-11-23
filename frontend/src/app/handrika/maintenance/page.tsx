'use client';
import AdminShell from '@/components/AdminShell';
import { useState } from 'react';
import {
  adminBeginUpdate, adminEndUpdate, adminFetchMaintenance, adminUpdateMaintenance,
  type MaintenanceSettings,
} from '@/lib/api';

export default function AdminMaintenance() {
  const [token, setToken] = useState('');
  const [state, setState] = useState<MaintenanceSettings | null>(null);
  const [message, setMessage] = useState('');
  const [allowedIps, setAllowedIps] = useState('');
  const [retryAfter, setRetryAfter] = useState('900');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    // No typed token needed when signed in: the API layer falls back
    // to the admin session token from /handrika/login.
    setBusy(true); setError(''); setNotice('');
    try {
      const s = await adminFetchMaintenance(token.trim());
      setState(s); setMessage(s.message); setAllowedIps((s.allowed_ips || []).join(', ')); setRetryAfter(String(s.retry_after_seconds));
      setNotice('Loaded.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not load.'); setState(null); }
    setBusy(false);
  }

  async function patch(patchBody: Record<string, unknown>, doneMsg: string) {
    setBusy(true); setError(''); setNotice('');
    try { const s = await adminUpdateMaintenance(token.trim(), patchBody); setState(s); setNotice(doneMsg); }
    catch (e) { setError(e instanceof Error ? e.message : 'Update failed.'); }
    setBusy(false);
  }

  async function beginUpdate() {
    setBusy(true); setError(''); setNotice('');
    try { const s = await adminBeginUpdate(token.trim()); setState(s); setNotice('Maintenance is ON for the update. Run the deploy, then press “End update”.'); }
    catch (e) { setError(e instanceof Error ? e.message : 'Begin update failed.'); }
    setBusy(false);
  }

  async function endUpdate() {
    setBusy(true); setError(''); setNotice('');
    try { const s = await adminEndUpdate(token.trim()); setState(s); setNotice('Maintenance is OFF — the app is back.'); }
    catch (e) { setError(e instanceof Error ? e.message : 'End update failed.'); }
    setBusy(false);
  }

  function saveSettings() {
    const ips = allowedIps.split(',').map((s) => s.trim()).filter(Boolean);
    patch(
      { message: message.trim() || undefined, allowed_ips: ips, retry_after_seconds: Math.max(0, parseInt(retryAfter, 10) || 900) },
      'Settings saved.',
    );
  }

  return (
    <AdminShell active="maintenance" title="Maintenance mode">
      <p className="mt-2 text-gray-400">
        While maintenance is ON, every public API route answers 503 (“we’ll be back soon”) — health checks, the status
        endpoint and all admin routes keep working, and an admin token bypasses the 503. Enabling always arms a
        30-minute safety timeout: if an update crashes and never calls “End update”, maintenance switches itself off.
        During ANY automated update the app goes into maintenance FIRST, then updates, then comes back.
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
          <section className="card mt-6 p-5">
            <h2 className="text-xl font-bold">
              Status: {state.enabled ? '🛠️ MAINTENANCE ON' : '✅ Live'}
            </h2>
            <p className="mt-2 text-sm text-gray-400">Message shown to users: “{state.message}”</p>
            {state.enabled && state.auto_disable_at && (
              <p className="mt-1 text-sm text-amber-300">
                Safety timeout: auto-disables at {new Date(state.auto_disable_at * 1000).toLocaleTimeString()} if nobody ends it.
              </p>
            )}
            {state.reason && <p className="mt-1 text-sm text-gray-500">Reason: {state.reason}</p>}
            <div className="mt-4 flex flex-wrap gap-3">
              <button
                className="btn-primary justify-center"
                disabled={busy || state.enabled}
                onClick={() => void patch({ enabled: true }, 'Maintenance is ON.')}
              >Turn maintenance ON</button>
              <button
                className="btn-primary justify-center"
                disabled={busy || !state.enabled}
                onClick={() => void patch({ enabled: false }, 'Maintenance is OFF — the app is back.')}
              >Turn maintenance OFF</button>
              <button className="btn-primary justify-center" disabled={busy} onClick={() => void beginUpdate()}>Begin update (maintenance ON)</button>
              <button className="btn-primary justify-center" disabled={busy} onClick={() => void endUpdate()}>End update (maintenance OFF)</button>
            </div>
          </section>

          <section className="card mt-6 p-5">
            <h2 className="text-xl font-bold">Message &amp; settings</h2>
            <label className="label mt-4" htmlFor="maint-message">Message shown to users</label>
            <input id="maint-message" type="text" className="input w-full" value={message} onChange={(e) => setMessage(e.target.value)} />
            <label className="label mt-4" htmlFor="maint-ips">Allowed IPs (comma-separated, bypass maintenance)</label>
            <input id="maint-ips" type="text" className="input w-full" value={allowedIps} onChange={(e) => setAllowedIps(e.target.value)} placeholder="e.g. 203.0.113.10" />
            <label className="label mt-4" htmlFor="maint-retry">Retry-After (seconds, shown to users &amp; search engines)</label>
            <input id="maint-retry" type="number" min={0} max={86400} className="input w-full" value={retryAfter} onChange={(e) => setRetryAfter(e.target.value)} />
            <p className="mt-2 text-sm text-gray-500">Admin-token bypass: {state.allow_admin_bypass ? 'ON — a valid admin token always gets through.' : 'OFF.'}</p>
            <button className="btn-primary mt-4 justify-center" disabled={busy} onClick={saveSettings}>Save settings</button>
          </section>
        </>
      )}
    </AdminShell>
  );
}
