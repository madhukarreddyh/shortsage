'use client';
import { useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import { ApiError, COUNTRY_OPTIONS, currencyForCountry, disconnectConnection, fetchConnections, fetchUserCountry, setUserCountry, youtubeAuthUrl, youtubeExchange, type ConnectionInfo, type UserCountry } from '@/lib/api';
import { getSessionUser, isSignedIn } from '@/lib/auth';

/** Settings — country. The country is set ONCE at signup and then
 *  LOCKED: the field is shown disabled with the lock message, and
 *  there is no editable dropdown after it is saved. Only an admin
 *  can change it (POST /api/admin/users/{id}/country).
 *  Signed-in only: identity comes from the Supabase session. */
export default function SettingsPage() {
  const router = useRouter();
  const [email, setEmail] = useState('');
  const [record, setRecord] = useState<UserCountry | null>(null);
  const [country, setCountry] = useState('IN');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [loaded, setLoaded] = useState(false);
  // Connected accounts — each user connects THEIR OWN YouTube /
  // Instagram / Facebook / TikTok account. The connection is only used
  // to upload clips the user chooses when they press Publish.
  const [connections, setConnections] = useState<ConnectionInfo[] | null>(null);
  const [connError, setConnError] = useState('');
  const [connMessage, setConnMessage] = useState('');
  const [ytAuthUrl, setYtAuthUrl] = useState('');
  const [ytCode, setYtCode] = useState('');
  const [ytBusy, setYtBusy] = useState(false);

  async function loadConnections() {
    try {
      setConnections(await fetchConnections());
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { toLogin(); return; }
      setConnError(e instanceof Error ? e.message : 'Could not load connected accounts.');
    }
  }

  async function startYoutubeConnect() {
    setYtBusy(true); setConnError(''); setConnMessage('');
    try {
      setYtAuthUrl(await youtubeAuthUrl());
    } catch (e) {
      setConnError(e instanceof Error ? e.message : 'Could not start the YouTube sign-in.');
    }
    setYtBusy(false);
  }

  async function finishYoutubeConnect() {
    if (!ytCode.trim()) { setConnError('Paste the code from the Google sign-in page first.'); return; }
    setYtBusy(true); setConnError(''); setConnMessage('');
    try {
      const r = await youtubeExchange(ytCode.trim());
      setConnMessage(r.channel_title ? `YouTube connected: ${r.channel_title}.` : 'YouTube connected.');
      setYtAuthUrl(''); setYtCode('');
      await loadConnections();
    } catch (e) {
      setConnError(e instanceof Error ? e.message : 'Could not connect YouTube.');
    }
    setYtBusy(false);
  }

  async function disconnect(provider: string, label: string) {
    setYtBusy(true); setConnError(''); setConnMessage('');
    try {
      await disconnectConnection(provider);
      setConnMessage(`${label} disconnected — its stored sign-in is deleted.`);
      await loadConnections();
    } catch (e) {
      setConnError(e instanceof Error ? e.message : `Could not disconnect ${label}.`);
    }
    setYtBusy(false);
  }
  // `ready` is false on the server AND on the first client render, so
  // hydration always matches. Only after mount (useEffect) do we read
  // the session from localStorage — branching on it during render
  // would make the first client render differ from the SSR output
  // (React hydration error #425).
  const [ready, setReady] = useState(false);

  function toLogin() {
    router.push('/login?next=/dashboard/settings');
  }

  async function load() {
    setBusy(true); setError('');
    try {
      const r = await fetchUserCountry();
      setRecord(r);
      if (r.country) setCountry(r.country);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { toLogin(); return; }
      setError(e instanceof Error ? e.message : 'Could not load settings.');
    }
    setBusy(false); setLoaded(true);
  }

  useEffect(() => {
    setReady(true);
    if (!isSignedIn()) { toLogin(); return; }
    setEmail(getSessionUser()?.email ?? '');
    load();
    loadConnections();
    /* eslint-disable-next-line react-hooks/exhaustive-deps */
  }, []);

  async function saveOnce() {
    setBusy(true); setError(''); setMessage('');
    try {
      const r = await setUserCountry(country);
      setRecord(r);
      setMessage(`Country saved: ${r.country} (${r.currency}). It is now locked and cannot be changed by you.`);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { toLogin(); return; }
      setError(e instanceof Error ? e.message : 'Could not save country.');
    }
    setBusy(false);
  }

  const locked = !!record?.country;
  const name = COUNTRY_OPTIONS.find((c) => c.code === record?.country)?.name ?? record?.country ?? '';

  if (!ready) {
    return (
      <div className="mx-auto max-w-3xl px-4 py-10">
        <h1 className="text-2xl font-bold md:text-3xl">Settings</h1>
        <p className="mt-2 text-gray-400">Loading…</p>
      </div>
    );
  }

  if (!isSignedIn()) {
    return (
      <div className="mx-auto max-w-3xl px-4 py-10">
        <h1 className="text-2xl font-bold md:text-3xl">Settings</h1>
        <p className="mt-2 text-gray-400">Sign in to see your settings.</p>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-3xl px-4 py-10">
      <h1 className="text-2xl font-bold md:text-3xl">Settings</h1>
      <p className="mt-2 text-gray-400">Account settings. Your country decides your billing currency — India pays in ₹ (INR), every other country in $ (USD).</p>

      <div className="card mt-6 p-5">
        <label className="label" htmlFor="settings-email">Account email</label>
        <input id="settings-email" className="input" value={email} disabled aria-disabled="true" />
        {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
        {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
      </div>

      {loaded && (
        <div className="card mt-6 p-5">
          <h2 className="text-xl font-bold">Country &amp; billing currency</h2>
          {locked ? (
            <>
              <label className="label mt-4" htmlFor="country-locked">Country</label>
              <input id="country-locked" className="input" value={`${name} (${record!.country}) — ${record!.currency}`} disabled aria-disabled="true" />
              <p role="status" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
                Country is locked after signup. Contact support to change it.
              </p>
              <p className="mt-2 text-xs text-gray-500">
                Saved {record!.set_at ? new Date(record!.set_at * 1000).toLocaleDateString() : ''} via {record!.source}. Only an admin can change it — every admin change is audit-logged. This lock prevents switching country to switch prices.
              </p>
            </>
          ) : (
            <>
              <label className="label mt-4" htmlFor="country-pick">Country — set once, then locked</label>
              <select id="country-pick" className="input" value={country} onChange={(e) => setCountry(e.target.value)}>
                {COUNTRY_OPTIONS.map((c) => (<option key={c.code} value={c.code}>{c.name} ({c.code}) — {currencyForCountry(c.code)}</option>))}
              </select>
              <p className="mt-2 text-xs text-gray-500">You have not saved a country yet. Pick it once — after saving, you cannot change it yourself. India pays in ₹ (INR), other countries in $ (USD).</p>
              <button className="btn-primary mt-4" onClick={saveOnce} disabled={busy}>{busy ? 'Saving…' : 'Save country'}</button>
            </>
          )}
        </div>
      )}

      <div className="card mt-6 p-5">
        <h2 className="text-xl font-bold">Connected accounts</h2>
        <p className="mt-2 text-sm text-gray-400">
          Connect your own YouTube, Instagram, Facebook, or TikTok account, and upload clips from ShortSage to that account — like OpusClip.
          A connection is only ever used to upload a clip you choose when you press Publish. We never post anything else, and we never read your messages, followers, or feed.
          Disconnect any time — the stored sign-in is deleted immediately.
        </p>
        {connError && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{connError}</p>}
        {connMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{connMessage}</p>}
        {!connections && <p className="mt-4 text-sm text-gray-400">Loading…</p>}
        {connections?.map((c) => (
          <div key={c.provider} className="mt-4 rounded-lg border border-white/10 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-semibold">{c.label}</span>
              {c.status === 'connected' ? (
                <span className="rounded-full bg-green-500/15 px-3 py-1 text-xs text-green-300">Connected{c.account_name ? ` — ${c.account_name}` : ''}</span>
              ) : (
                <span className="rounded-full bg-white/10 px-3 py-1 text-xs text-gray-300">Not connected</span>
              )}
            </div>
            {c.status === 'connected' ? (
              <button className="btn-secondary mt-3" onClick={() => disconnect(c.provider, c.label)} disabled={ytBusy}>Disconnect {c.label}</button>
            ) : c.provider === 'youtube' ? (
              <>
                {!ytAuthUrl ? (
                  <button className="btn-primary mt-3" onClick={startYoutubeConnect} disabled={ytBusy}>{ytBusy ? 'Starting…' : 'Connect YouTube'}</button>
                ) : (
                  <div className="mt-3">
                    <a href={ytAuthUrl} target="_blank" rel="noreferrer" className="text-sm text-sky-300 underline">Open Google sign-in for YouTube</a>
                    <p className="mt-2 text-xs text-gray-500">Sign in with the Google account of your YouTube channel. Google then sends you to a page that won&apos;t load — copy the code from that page&apos;s address bar and paste it below.</p>
                    <label className="label mt-3" htmlFor="yt-code">Code from Google</label>
                    <input id="yt-code" className="input" value={ytCode} onChange={(e) => setYtCode(e.target.value)} placeholder="Paste the code here" autoComplete="off" />
                    <div className="mt-3 flex gap-2">
                      <button className="btn-primary" onClick={finishYoutubeConnect} disabled={ytBusy}>{ytBusy ? 'Connecting…' : 'Finish connecting'}</button>
                      <button className="btn-secondary" onClick={() => { setYtAuthUrl(''); setYtCode(''); }}>Cancel</button>
                    </div>
                  </div>
                )}
              </>
            ) : (
              <p className="mt-2 text-sm text-gray-400">{c.setup_note || 'Not available yet.'}</p>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
