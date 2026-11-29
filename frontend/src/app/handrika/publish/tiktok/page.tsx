'use client';
import AdminShell from '@/components/AdminShell';
import { useEffect, useState } from 'react';
import { adminSetTiktokClient, tiktokAuthUrl, tiktokExchange, tiktokStatus, type TiktokStatus } from '@/lib/api';

export default function AdminTiktokPublishing() {
  const [status, setStatus] = useState<TiktokStatus>({ connected: false, client_configured: false, account_name: '' });
  const [statusLoaded, setStatusLoaded] = useState(false);
  const [clientKey, setClientKey] = useState('');
  const [clientSecret, setClientSecret] = useState('');
  const [authCode, setAuthCode] = useState('');
  const [authUrl, setAuthUrl] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function loadStatus() {
    try {
      setStatus(await tiktokStatus());
      setStatusLoaded(true);
    } catch {
      setError('Could not load the TikTok status.');
    }
  }

  useEffect(() => { loadStatus(); }, []);

  async function saveClient() {
    setBusy(true); setError(''); setMessage('');
    try {
      await adminSetTiktokClient({ client_key: clientKey.trim(), client_secret: clientSecret.trim() });
      setClientSecret('');
      setMessage('TikTok client saved — the key is stored on the server only, and the secret is never shown again.');
      await loadStatus();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed.');
    }
    setBusy(false);
  }

  async function openAuthUrl() {
    setBusy(true); setError(''); setMessage('');
    try {
      const url = await tiktokAuthUrl();
      setAuthUrl(url);
      window.open(url, '_blank', 'noopener');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not get the TikTok sign-in link.');
    }
    setBusy(false);
  }

  async function connectAccount() {
    setBusy(true); setError(''); setMessage('');
    try {
      const res = await tiktokExchange(authCode.trim());
      setAuthCode('');
      setMessage(res.account_name ? `Connected to TikTok as ${res.account_name}.` : 'Connected to TikTok.');
      await loadStatus();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'TikTok sign-in failed.');
    }
    setBusy(false);
  }

  return (
    <AdminShell active="tiktok" title="TikTok publishing">
      <p className="mt-2 text-[var(--ss-muted)]">Direct Post clips to TikTok from the project page. First save the client key + secret from the ShortSage app at developers.tiktok.com, then connect the TikTok account. Posts default to Only me — the app never publishes publicly unless you pick it on the project page.</p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <section className="card mt-6 p-5">
        <h2 className="text-base font-semibold">Status</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]" data-testid="tiktok-status">
          {statusLoaded ? (
            <>Client configured: <strong className="text-[var(--ss-text)]">{status.client_configured ? 'Yes' : 'No'}</strong> · Connected: <strong className="text-[var(--ss-text)]">{status.connected ? `Yes${status.account_name ? ` — ${status.account_name}` : ''}` : 'No'}</strong></>
          ) : 'Loading…'}
        </p>
        {!status.client_configured && <p className="mt-2 text-sm text-amber-300">TikTok is not set up yet — save the client key + secret below. The app is ShortSage at developers.tiktok.com (client key awa6c5dfuk57uuqa); the secret is shown masked in the console and must be pasted here once.</p>}
        {status.client_configured && !status.connected && <p className="mt-2 text-sm text-amber-300">Client saved, but no TikTok account is connected yet — use the Connect section below.</p>}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="text-base font-semibold">TikTok client</h2>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">From the ShortSage app at developers.tiktok.com — App credentials. The secret is write-only: it is stored on the server and never shown back.</p>
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          <div>
            <label className="label" htmlFor="tiktok-client-key">Client key</label>
            <input
              id="tiktok-client-key"
              className="input"
              value={clientKey}
              onChange={(e) => setClientKey(e.target.value)}
              placeholder="awa6c5dfuk57uuqa"
              autoComplete="off"
              disabled={busy}
            />
          </div>
          <div>
            <label className="label" htmlFor="tiktok-client-secret">Client secret</label>
            <input
              id="tiktok-client-secret"
              className="input"
              type="password"
              value={clientSecret}
              onChange={(e) => setClientSecret(e.target.value)}
              placeholder="Paste the client secret from the TikTok console"
              autoComplete="off"
              disabled={busy}
            />
          </div>
        </div>
        <div className="mt-5 flex flex-wrap items-center gap-3">
          <button className="btn-primary" onClick={saveClient} disabled={busy}>{busy ? 'Saving…' : 'Save TikTok client'}</button>
          <span className="text-sm text-[var(--ss-muted)]">Saving replaces the stored client. The video.publish scope must be enabled for the app in the TikTok console, or Direct Post is refused.</span>
        </div>
      </section>

      <section className="card mt-6 p-5">
        <h2 className="text-base font-semibold">Connect TikTok account</h2>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">Sign in with the TikTok account that posts the clips and approve the video publishing permission. The sign-in page opens in a new tab — copy the code from its address bar (localhost does not load) and paste it below. Make sure http://localhost is registered as a redirect URI in the TikTok console first.</p>
        <div className="mt-4 flex flex-wrap items-center gap-3">
          <button className="btn-primary" onClick={openAuthUrl} disabled={busy || !status.client_configured}>Open TikTok sign-in</button>
          {authUrl && <a className="text-sm text-[var(--ss-accent-text)] underline" href={authUrl} target="_blank" rel="noreferrer">Sign-in link (opens again)</a>}
        </div>
        <div className="mt-4">
          <label className="label" htmlFor="tiktok-auth-code">Sign-in code from the address bar</label>
          <input
            id="tiktok-auth-code"
            className="input"
            value={authCode}
            onChange={(e) => setAuthCode(e.target.value)}
            placeholder="Paste the code here"
            autoComplete="off"
            disabled={busy}
          />
        </div>
        <div className="mt-4">
          <button className="btn-primary" onClick={connectAccount} disabled={busy || !authCode.trim()}>Connect TikTok account</button>
        </div>
        <p className="mt-4 text-sm text-[var(--ss-muted)]">Note: until TikTok approves (audits) the ShortSage app, TikTok keeps API posts visible only to the account owner, even for Everyone privacy.</p>
      </section>
    </AdminShell>
  );
}
