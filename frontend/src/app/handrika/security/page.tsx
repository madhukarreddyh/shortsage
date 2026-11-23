'use client';
import AdminShell from '@/components/AdminShell';
import { useEffect, useState } from 'react';
import { fetchTurnstileSettings, adminUpdateTurnstile, getAdminSession, type TurnstileSettings } from '@/lib/api';

/** Admin — Cloudflare Turnstile bot protection. The site key + secret
 *  come from the Cloudflare dashboard (Turnstile section) and are
 *  saved here; the secret is stored 0600 and never shown back. The
 *  bot check on login, register and forgot-password runs ONLY when
 *  both keys are set — until then there is no check at all, and the
 *  login/signup pages render no widget. The token is always verified
 *  server-side against Cloudflare; nothing from the frontend is
 *  trusted on its own. */
export default function AdminSecuritySettings() {
  const [settings, setSettings] = useState<TurnstileSettings | null>(null);
  const [siteKey, setSiteKey] = useState('');
  const [secretKey, setSecretKey] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      setSettings(await fetchTurnstileSettings(session.token));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load Turnstile settings.');
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function toggle() {
    if (!settings) return;
    setBusy(true); setError(''); setMessage('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      await adminUpdateTurnstile(session.token, { enabled: !settings.enabled });
      setMessage(settings.enabled ? 'Turnstile disabled — no bot check will run.' : 'Turnstile enabled.');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not change the Turnstile switch.');
    }
    setBusy(false);
  }

  async function save() {
    setBusy(true); setError(''); setMessage('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      const body: { site_key?: string; secret_key?: string } = {};
      if (siteKey.trim()) body.site_key = siteKey.trim();
      if (secretKey.trim()) body.secret_key = secretKey.trim();
      await adminUpdateTurnstile(session.token, body);
      setMessage('Turnstile keys saved.');
      setSiteKey('');
      setSecretKey('');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed.');
    }
    setBusy(false);
  }

  return (
    <AdminShell active="security" title="Bot protection (Cloudflare Turnstile)">
      <p className="mt-2 text-gray-400">
        A bot check on the login, register and forgot-password pages. Get the site key and secret key from the Cloudflare dashboard (Turnstile section) and save them here. The check only runs when both keys are set and the switch below is on — turn the switch off to pause the check without deleting the keys.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <section className="card mt-6 p-5">
        <h2 className="text-xl font-bold">Current status</h2>
        {!settings && <p className="mt-2 text-sm text-gray-400">Loading…</p>}
        {settings && (
          <div className="mt-4 space-y-3 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span aria-hidden="true" className={`h-2.5 w-2.5 rounded-full ${settings.configured && settings.enabled ? 'bg-green-400' : 'bg-amber-400'}`} />
              <span className="text-gray-300">Bot protection:</span>
              <strong className="text-white">{settings.configured ? (settings.enabled ? 'On — login, register and forgot-password are checked' : 'Off — disabled by the admin switch') : 'Off — no bot check until both keys are saved'}</strong>
            </div>
            <button id="turnstile-toggle" className="btn-ghost mt-2" onClick={toggle} disabled={busy || !settings.configured}>
              {settings.enabled ? 'Disable Turnstile' : 'Enable Turnstile'}
            </button>
            {!settings.configured && <p className="text-xs text-gray-500">Save both keys first — the switch only works once Turnstile is configured.</p>}
            <div className="flex flex-wrap items-center gap-2">
              <span aria-hidden="true" className={`h-2.5 w-2.5 rounded-full ${settings.site_key_set ? 'bg-green-400' : 'bg-amber-400'}`} />
              <span className="text-gray-300">Site key:</span>
              <strong className="text-white">{settings.site_key_set ? 'Set' : 'Not set'}</strong>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <span aria-hidden="true" className={`h-2.5 w-2.5 rounded-full ${settings.secret_set ? 'bg-green-400' : 'bg-amber-400'}`} />
              <span className="text-gray-300">Secret key:</span>
              <strong className="text-white">{settings.secret_set ? 'Set (never shown back)' : 'Not set'}</strong>
            </div>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="text-xl font-bold">Turnstile keys</h2>
        <p className="mt-2 text-sm text-gray-400">Paste the site key (public — the login widget needs it) and the secret key (private — used only on the server to verify the check). Save one or both; the check starts only once both are set. Keys are never shown back after saving.</p>
        <label className="label mt-4" htmlFor="turnstile-site-key">Site key</label>
        <input id="turnstile-site-key" className="input" type="text" value={siteKey} onChange={(e) => setSiteKey(e.target.value)} placeholder="Paste the Turnstile site key" autoComplete="off" />
        <label className="label mt-4" htmlFor="turnstile-secret-key">Secret key</label>
        <input id="turnstile-secret-key" className="input" type="password" value={secretKey} onChange={(e) => setSecretKey(e.target.value)} placeholder="Paste the Turnstile secret key" autoComplete="off" />
        <button id="turnstile-save" className="btn-primary mt-4" onClick={save} disabled={busy || (!siteKey.trim() && !secretKey.trim())}>{busy ? 'Saving…' : 'Save Turnstile keys'}</button>
      </section>
    </AdminShell>
  );
}
