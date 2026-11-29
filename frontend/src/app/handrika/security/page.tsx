'use client';
import AdminShell from '@/components/AdminShell';
import { useEffect, useState } from 'react';
import { fetchTurnstileSettings, adminUpdateTurnstile, fetchTotpStatus, adminTotpSetup, adminTotpEnable, adminTotpDisable, type TurnstileSettings } from '@/lib/api';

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
  // Admin 2FA (TOTP, optional, default off). The secret is shown
  // ONCE by Setup — the admin must save it in their authenticator
  // app right away; it is never returned again. Enable verifies one
  // 6-digit code against that secret.
  const [totpEnabled, setTotpEnabled] = useState<boolean | null>(null);
  const [totpSetup, setTotpSetup] = useState<{ secret: string; otpauth_url: string } | null>(null);
  const [totpCode, setTotpCode] = useState('');
  const [totpBusy, setTotpBusy] = useState(false);

  async function load() {
    try {
      setSettings(await fetchTurnstileSettings());
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load Turnstile settings.');
    }
    try {
      setTotpEnabled((await fetchTotpStatus()).enabled);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load two-factor status.');
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function toggle() {
    if (!settings) return;
    setBusy(true); setError(''); setMessage('');
    try {
      await adminUpdateTurnstile({ enabled: !settings.enabled });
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
      const body: { site_key?: string; secret_key?: string } = {};
      if (siteKey.trim()) body.site_key = siteKey.trim();
      if (secretKey.trim()) body.secret_key = secretKey.trim();
      await adminUpdateTurnstile(body);
      setMessage('Turnstile keys saved.');
      setSiteKey('');
      setSecretKey('');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed.');
    }
    setBusy(false);
  }

  async function totpStartSetup() {
    setTotpBusy(true); setError(''); setMessage('');
    try {
      const setup = await adminTotpSetup();
      setTotpSetup(setup);
      setMessage('Save the secret below in your authenticator app now — it is shown only once.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Two-factor setup failed.');
    }
    setTotpBusy(false);
  }

  async function totpEnable() {
    setTotpBusy(true); setError(''); setMessage('');
    try {
      await adminTotpEnable(totpCode.trim());
      setTotpEnabled(true);
      setTotpSetup(null);
      setTotpCode('');
      setMessage('Two-factor authentication is on. The admin login now needs the 6-digit code.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not enable two-factor authentication.');
    }
    setTotpBusy(false);
  }

  async function totpDisable() {
    setTotpBusy(true); setError(''); setMessage('');
    try {
      await adminTotpDisable();
      setTotpEnabled(false);
      setTotpSetup(null);
      setTotpCode('');
      setMessage('Two-factor authentication is off.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not disable two-factor authentication.');
    }
    setTotpBusy(false);
  }

  return (
    <AdminShell active="security" title="Bot protection (Cloudflare Turnstile)">
      <p className="mt-2 text-[var(--ss-muted)]">
        A bot check on the login, register and forgot-password pages. Get the site key and secret key from the Cloudflare dashboard (Turnstile section) and save them here. The check only runs when both keys are set and the switch below is on — turn the switch off to pause the check without deleting the keys.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <section className="card mt-6 p-5">
        <h2 className="section-title">Current status</h2>
        {!settings && <p className="mt-2 text-sm text-[var(--ss-muted)]">Loading…</p>}
        {settings && (
          <div className="mt-4 space-y-3 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span aria-hidden="true" className={`h-2.5 w-2.5 rounded-full ${settings.configured && settings.enabled ? 'bg-green-400' : 'bg-amber-400'}`} />
              <span className="text-[var(--ss-text)]">Bot protection:</span>
              <strong className="text-[var(--ss-text)]">{settings.configured ? (settings.enabled ? 'On — login, register and forgot-password are checked' : 'Off — disabled by the admin switch') : 'Off — no bot check until both keys are saved'}</strong>
            </div>
            <button id="turnstile-toggle" className="btn-ghost mt-2" onClick={toggle} disabled={busy || !settings.configured}>
              {settings.enabled ? 'Disable Turnstile' : 'Enable Turnstile'}
            </button>
            {!settings.configured && <p className="text-xs text-[var(--ss-faint)]">Save both keys first — the switch only works once Turnstile is configured.</p>}
            <div className="flex flex-wrap items-center gap-2">
              <span aria-hidden="true" className={`h-2.5 w-2.5 rounded-full ${settings.site_key_set ? 'bg-green-400' : 'bg-amber-400'}`} />
              <span className="text-[var(--ss-text)]">Site key:</span>
              <strong className="text-[var(--ss-text)]">{settings.site_key_set ? 'Set' : 'Not set'}</strong>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <span aria-hidden="true" className={`h-2.5 w-2.5 rounded-full ${settings.secret_set ? 'bg-green-400' : 'bg-amber-400'}`} />
              <span className="text-[var(--ss-text)]">Secret key:</span>
              <strong className="text-[var(--ss-text)]">{settings.secret_set ? 'Set (never shown back)' : 'Not set'}</strong>
            </div>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Turnstile keys</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">Paste the site key (public — the login widget needs it) and the secret key (private — used only on the server to verify the check). Save one or both; the check starts only once both are set. Keys are never shown back after saving.</p>
        <label className="label mt-4" htmlFor="turnstile-site-key">Site key</label>
        <input id="turnstile-site-key" className="input" type="text" value={siteKey} onChange={(e) => setSiteKey(e.target.value)} placeholder="Paste the Turnstile site key" autoComplete="off" />
        <label className="label mt-4" htmlFor="turnstile-secret-key">Secret key</label>
        <input id="turnstile-secret-key" className="input" type="password" value={secretKey} onChange={(e) => setSecretKey(e.target.value)} placeholder="Paste the Turnstile secret key" autoComplete="off" />
        <button id="turnstile-save" className="btn-primary mt-4" onClick={save} disabled={busy || (!siteKey.trim() && !secretKey.trim())}>{busy ? 'Saving…' : 'Save Turnstile keys'}</button>
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Two-factor authentication (admin login)</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">
          Optional extra step for the admin login: a 6-digit code from an authenticator app, on top of the admin password.
          Off by default. When it is on, the admin login page asks for the code.
        </p>
        {totpEnabled === null ? (
          <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading…</p>
        ) : (
          <div className="mt-4 space-y-3 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span aria-hidden="true" className={`h-2.5 w-2.5 rounded-full ${totpEnabled ? 'bg-green-400' : 'bg-amber-400'}`} />
              <span className="text-[var(--ss-text)]">Two-factor authentication:</span>
              <strong className="text-[var(--ss-text)]">{totpEnabled ? 'On — the admin login needs the 6-digit code' : 'Off'}</strong>
            </div>
            {!totpEnabled && (
              <button id="totp-setup" className="btn-primary" onClick={totpStartSetup} disabled={totpBusy}>
                {totpBusy ? 'Setting up…' : 'Set up two-factor authentication'}
              </button>
            )}
            {totpEnabled && (
              <button id="totp-disable" className="btn-ghost" onClick={totpDisable} disabled={totpBusy}>
                {totpBusy ? 'Disabling…' : 'Disable two-factor authentication'}
              </button>
            )}
          </div>
        )}
        {totpSetup && (
          <div className="mt-4 rounded-xl border border-amber-500/40 bg-amber-500/10 p-4">
            <p className="text-sm font-semibold text-[var(--ss-text)]">Save this secret now — it is shown only once.</p>
            <p className="mt-2 text-sm text-[var(--ss-muted)]">
              Add it to your authenticator app (scan the link below or type the secret by hand). If you lose it, set up
              two-factor authentication again — the old secret stops working.
            </p>
            <label className="label mt-3" htmlFor="totp-secret">Secret</label>
            <input id="totp-secret" className="input font-mono" type="text" readOnly value={totpSetup.secret} onFocus={(e) => e.target.select()} />
            <label className="label mt-3" htmlFor="totp-url">Authenticator link</label>
            <input id="totp-url" className="input font-mono text-xs" type="text" readOnly value={totpSetup.otpauth_url} onFocus={(e) => e.target.select()} />
            <label className="label mt-4" htmlFor="totp-code">6-digit code from your authenticator app</label>
            <input id="totp-code" className="input w-40 tracking-[0.4em] text-center text-xl" inputMode="numeric" maxLength={6} autoComplete="one-time-code" value={totpCode} onChange={(e) => setTotpCode(e.target.value.replace(/\D/g, ''))} placeholder="••••••" />
            <button id="totp-enable" className="btn-primary mt-4" onClick={totpEnable} disabled={totpBusy || !/^\d{6}$/.test(totpCode)}>
              {totpBusy ? 'Enabling…' : 'Enable two-factor authentication'}
            </button>
          </div>
        )}
      </section>
    </AdminShell>
  );
}
