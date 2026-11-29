'use client';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import { ApiError, COUNTRY_OPTIONS, currencyForCountry, disconnectConnection, fetchConnections, fetchMeSettings, fetchUserCountry, metaAuthUrl, metaExchange, metaSelectPage, myTiktokAuthUrl, myTiktokExchange, setUserCountry, updateMeSettings, youtubeAuthUrl, youtubeExchange, type ConnectionInfo, type MetaPage, type UserCountry } from '@/lib/api';
import { browserTimezone, COMMON_TIMEZONES } from '@/lib/limits';
import UserWatermarkSection from '@/components/UserWatermarkSection';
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
  // Meta (Instagram + Facebook) — Facebook Login flow. The user is
  // sent to Meta, Meta redirects back to this page with
  // ?code=...&state=..., and the pending flow (provider, redirect
  // URI, one-time state) is read back from sessionStorage.
  const [metaBusy, setMetaBusy] = useState(false);
  const [metaPages, setMetaPages] = useState<MetaPage[]>([]);
  const [metaProvider, setMetaProvider] = useState<'instagram' | 'facebook'>('instagram');
  const [metaPageId, setMetaPageId] = useState('');
  // TikTok — same code-paste flow as YouTube.
  const [ttAuthUrl, setTtAuthUrl] = useState('');
  const [ttCode, setTtCode] = useState('');
  const [ttBusy, setTtBusy] = useState(false);
  // Timezone — decides when your weekly processing minutes
  // reset. Suggested default: this browser's timezone.
  const [timezone, setTimezone] = useState(browserTimezone());
  const [tzSaved, setTzSaved] = useState('');
  // Delete-source-after-render (plans-spec §3): when ON, a
  // successful render deletes the source video file (clips +
  // transcripts stay). Default OFF.
  const [deleteSource, setDeleteSource] = useState(false);
  const [dsSaved, setDsSaved] = useState('');
  const [dsError, setDsError] = useState('');
  const [dsBusy, setDsBusy] = useState(false);
  const [tzError, setTzError] = useState('');
  const [tzBusy, setTzBusy] = useState(false);
  const [tzLoaded, setTzLoaded] = useState(false);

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
      setConnMessage(provider === 'youtube'
        ? `${label} disconnected — the sign-in was revoked at Google and deleted from ShortSage.`
        : `${label} disconnected — its stored sign-in is deleted.`);
      await loadConnections();
    } catch (e) {
      setConnError(e instanceof Error ? e.message : `Could not disconnect ${label}.`);
    }
    setYtBusy(false);
  }

  // Meta connect (Instagram or Facebook, both via Facebook Login).
  async function startMetaConnect(provider: 'instagram' | 'facebook') {
    setMetaBusy(true); setConnError(''); setConnMessage('');
    try {
      const r = await metaAuthUrl(provider);
      // Remember the pending flow so the callback (Meta redirects
      // back here with ?code=...&state=...) can finish it.
      sessionStorage.setItem('shortsage-meta-oauth', JSON.stringify({
        provider: r.provider, redirect_uri: r.redirect_uri, state: r.state,
      }));
      window.location.href = r.auth_url;
    } catch (e) {
      setConnError(e instanceof Error ? e.message : 'Could not start the Meta sign-in.');
      setMetaBusy(false);
    }
  }

  async function finishMetaConnect(code: string, returnedState: string) {
    setMetaBusy(true); setConnError(''); setConnMessage('');
    try {
      const raw = sessionStorage.getItem('shortsage-meta-oauth');
      sessionStorage.removeItem('shortsage-meta-oauth');
      if (!raw) { setConnError('That Meta sign-in was started in another tab or has expired — start the connect flow again.'); setMetaBusy(false); return; }
      const pending = JSON.parse(raw) as { provider: string; redirect_uri: string; state: string };
      if (pending.state !== returnedState) {
        setConnError('That Meta sign-in does not match the one you started — start the connect flow again.');
        setMetaBusy(false);
        return;
      }
      const provider = (pending.provider === 'facebook' ? 'facebook' : 'instagram') as 'instagram' | 'facebook';
      const r = await metaExchange(code, provider, pending.redirect_uri, returnedState);
      setMetaProvider(provider);
      setMetaPages(r.pages);
      setMetaPageId(r.pages.length === 1 ? r.pages[0].id : '');
      setConnMessage(r.message);
    } catch (e) {
      setConnError(e instanceof Error ? e.message : 'Could not connect with Meta.');
    }
    setMetaBusy(false);
  }

  async function finishMetaSelectPage() {
    if (!metaPageId) { setConnError('Pick a Page first.'); return; }
    setMetaBusy(true); setConnError(''); setConnMessage('');
    try {
      const r = await metaSelectPage(metaPageId);
      setConnMessage(metaProvider === 'instagram'
        ? `Instagram connected: ${r.account_name || r.page_name || 'your professional account'}.`
        : `Facebook connected: Page ${r.page_name || ''}.`);
      setMetaPages([]); setMetaPageId('');
      await loadConnections();
    } catch (e) {
      setConnError(e instanceof Error ? e.message : 'Could not connect that Page.');
    }
    setMetaBusy(false);
  }

  // TikTok connect (code-paste flow, like YouTube).
  async function startTiktokConnect() {
    setTtBusy(true); setConnError(''); setConnMessage('');
    try {
      setTtAuthUrl(await myTiktokAuthUrl());
    } catch (e) {
      setConnError(e instanceof Error ? e.message : 'Could not start the TikTok sign-in.');
    }
    setTtBusy(false);
  }

  async function finishTiktokConnect() {
    if (!ttCode.trim()) { setConnError('Paste the code from the TikTok sign-in page first.'); return; }
    setTtBusy(true); setConnError(''); setConnMessage('');
    try {
      const r = await myTiktokExchange(ttCode.trim());
      setConnMessage(r.account_name ? `TikTok connected: ${r.account_name}.` : 'TikTok connected.');
      setTtAuthUrl(''); setTtCode('');
      await loadConnections();
    } catch (e) {
      setConnError(e instanceof Error ? e.message : 'Could not connect TikTok.');
    }
    setTtBusy(false);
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

  async function loadTimezone() {
    try {
      const s = await fetchMeSettings();
      if (s.timezone) setTimezone(s.timezone);
      setDeleteSource(s.delete_source_after_render === true);
    } catch {
      // Not saved yet — keep the browser's timezone as the
      // suggested default. Saving is what stores it.
    }
    setTzLoaded(true);
  }

  async function saveTimezone() {
    setTzBusy(true); setTzError(''); setTzSaved('');
    try {
      const s = await updateMeSettings({ timezone });
      setTimezone(s.timezone);
      setTzSaved(`Timezone saved: ${s.timezone}. Your weekly processing minutes reset in this timezone.`);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { toLogin(); return; }
      setTzError(e instanceof Error ? e.message : 'Could not save timezone.');
    }
    setTzBusy(false);
  }

  async function saveDeleteSource() {
    setDsBusy(true); setDsError(''); setDsSaved('');
    try {
      const s = await updateMeSettings({ delete_source_after_render: deleteSource });
      setDeleteSource(s.delete_source_after_render === true);
      setDsSaved(s.delete_source_after_render
        ? 'Saved: the source video will be deleted after each successful render. Your clips stay.'
        : 'Saved: the source video will be kept after renders.');
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { toLogin(); return; }
      setDsError(e instanceof Error ? e.message : 'Could not save this setting.');
    }
    setDsBusy(false);
  }

  useEffect(() => {
    setReady(true);
    if (!isSignedIn()) { toLogin(); return; }
    setEmail(getSessionUser()?.email ?? '');
    load();
    loadTimezone();
    loadConnections();
    // Meta OAuth callback: Meta redirects back here with
    // ?code=...&state=... after the user signs in with Facebook.
    const params = new URLSearchParams(window.location.search);
    const code = params.get('code');
    const state = params.get('state');
    if (code && state) {
      // Clean the code out of the address bar, then finish the flow.
      router.replace('/dashboard/settings');
      finishMetaConnect(code, state);
    }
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
        <h1 className="page-title md:text-4xl">Settings</h1>
        <p className="mt-2 text-[var(--ss-muted)]">Loading…</p>
      </div>
    );
  }

  if (!isSignedIn()) {
    return (
      <div className="mx-auto max-w-3xl px-4 py-10">
        <h1 className="page-title md:text-4xl">Settings</h1>
        <p className="mt-2 text-[var(--ss-muted)]">Sign in to see your settings.</p>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-3xl px-4 py-10">
      <h1 className="page-title md:text-4xl">Settings</h1>
      <p className="mt-2 text-[var(--ss-muted)]">Account settings. Your country decides your billing currency — India pays in ₹ (INR), every other country in $ (USD).</p>
      <p className="mt-2 text-sm text-[var(--ss-muted)]">
        See your current plan, billing period and usage on your <Link href="/dashboard/profile" className="font-semibold text-brand">profile page</Link>.
      </p>

      <div className="surface mt-6 p-5">
        <label className="field-label" htmlFor="settings-email">Account email</label>
        <input id="settings-email" className="field" value={email} disabled aria-disabled="true" />
        {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
        {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
      </div>

      {loaded && (
        <div className="surface mt-6 p-5">
          <h2 className="section-title">Country &amp; billing currency</h2>
          {locked ? (
            <>
              <label className="field-label mt-4" htmlFor="country-locked">Country</label>
              <input id="country-locked" className="field" value={`${name} (${record!.country}) — ${record!.currency}`} disabled aria-disabled="true" />
              <p role="status" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
                Country is locked after signup. Contact support to change it.
              </p>
              <p className="mt-2 text-xs text-[var(--ss-faint)]">
                Saved {record!.set_at ? new Date(record!.set_at * 1000).toLocaleDateString() : ''} via {record!.source}. Only an admin can change it — every admin change is audit-logged. This lock prevents switching country to switch prices.
              </p>
            </>
          ) : (
            <>
              <label className="field-label mt-4" htmlFor="country-pick">Country — set once, then locked</label>
              <select id="country-pick" className="field" value={country} onChange={(e) => setCountry(e.target.value)}>
                {COUNTRY_OPTIONS.map((c) => (<option key={c.code} value={c.code}>{c.name} ({c.code}) — {currencyForCountry(c.code)}</option>))}
              </select>
              <p className="mt-2 text-xs text-[var(--ss-faint)]">You have not saved a country yet. Pick it once — after saving, you cannot change it yourself. India pays in ₹ (INR), other countries in $ (USD).</p>
              <button className="btn-brand mt-4" onClick={saveOnce} disabled={busy}>{busy ? 'Saving…' : 'Save country'}</button>
            </>
          )}
        </div>
      )}

      {tzLoaded && (
        <div className="surface mt-6 p-5">
          <h2 className="section-title">Timezone</h2>
          <p className="mt-2 text-sm text-[var(--ss-muted)]">
            Your weekly processing minutes reset at the start of your billing-anchored week, in this timezone.
          </p>
          <label className="field-label mt-4" htmlFor="timezone-pick">Timezone</label>
          <select id="timezone-pick" className="field" value={timezone} onChange={(e) => setTimezone(e.target.value)}>
            {!COMMON_TIMEZONES.some((t) => t.value === timezone) && (
              <option value={timezone}>{timezone} (your browser&apos;s timezone)</option>
            )}
            {COMMON_TIMEZONES.map((t) => (
              <option key={t.value} value={t.value}>
                {t.label}{t.value === browserTimezone() ? ' — your browser timezone' : ''}
              </option>
            ))}
          </select>
          <p className="mt-2 text-xs text-[var(--ss-faint)]">Suggested default: your browser&apos;s timezone ({browserTimezone()}). India uses Asia/Kolkata.</p>
          {tzError && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{tzError}</p>}
          {tzSaved && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{tzSaved}</p>}
          <button className="btn-brand mt-4" onClick={saveTimezone} disabled={tzBusy}>{tzBusy ? 'Saving…' : 'Save timezone'}</button>
        </div>
      )}

      {tzLoaded && (
        <div className="surface mt-6 p-5">
          <h2 className="section-title">Delete source video after render</h2>
          <p className="mt-2 text-sm text-[var(--ss-muted)]">
            When this is on, a successful render deletes the original uploaded video to free storage. Your rendered clips and transcripts stay.
            A failed render never deletes anything. Once the source is deleted you cannot re-render that project until you upload a new source video.
          </p>
          <label className="mt-4 flex items-center gap-2 text-sm">
            <input id="delete-source-after-render" type="checkbox" checked={deleteSource} onChange={(e) => setDeleteSource(e.target.checked)} /> Delete the source video after each successful render
          </label>
          {dsError && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{dsError}</p>}
          {dsSaved && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{dsSaved}</p>}
          <button className="btn-brand mt-4" onClick={saveDeleteSource} disabled={dsBusy}>{dsBusy ? 'Saving…' : 'Save'}</button>
        </div>
      )}

      <UserWatermarkSection />

      <div className="surface mt-6 p-5">
        <h2 className="section-title">Connected accounts</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">
          Connect your own YouTube, Instagram, Facebook, or TikTok account, and upload clips from ShortSage to that account — like OpusClip.
          A connection is only ever used to upload a clip you choose when you press Publish. We never post anything else, and we never read your messages, followers, or feed.
          Disconnect any time — the stored sign-in is deleted immediately.
        </p>
        {connError && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{connError}</p>}
        {connMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{connMessage}</p>}
        {!connections && <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading…</p>}
        {connections?.map((c) => (
          <div key={c.provider} className="mt-4 rounded-lg border border-[var(--ss-line)] p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-semibold">{c.label}</span>
              {c.status === 'connected' ? (
                <span className="rounded-lg bg-green-500/15 px-3 py-1 text-xs text-green-300">Connected{c.account_name ? ` — ${c.account_name}` : ''}</span>
              ) : (
                <span className="rounded-lg bg-[var(--ss-raised)] px-3 py-1 text-xs text-[var(--ss-muted)]">Not connected</span>
              )}
            </div>
            {c.status === 'connected' ? (
              <button className="btn-outline mt-3" onClick={() => disconnect(c.provider, c.label)} disabled={ytBusy}>Disconnect {c.label}</button>
            ) : c.provider === 'youtube' ? (
              <>
                {!ytAuthUrl ? (
                  <button className="btn-brand mt-3" onClick={startYoutubeConnect} disabled={ytBusy}>{ytBusy ? 'Starting…' : 'Connect YouTube'}</button>
                ) : (
                  <div className="mt-3">
                    <a href={ytAuthUrl} target="_blank" rel="noreferrer" className="text-sm font-semibold text-brand underline">Open Google sign-in for YouTube</a>
                    <p className="mt-2 text-xs text-[var(--ss-faint)]">ShortSage uses this connection only to upload clips you choose. We ask Google only for permission to upload videos and to see which channel is connected — nothing else. See <a href="https://policies.google.com/privacy" target="_blank" rel="noreferrer" className="underline">Google&apos;s Privacy Policy</a> and the <a href="https://www.youtube.com/t/terms" target="_blank" rel="noreferrer" className="underline">YouTube Terms of Service</a>.</p>
                    <p className="mt-2 text-xs text-[var(--ss-faint)]">Sign in with the Google account of your YouTube channel. Google then sends you to a page that won&apos;t load — copy the code from that page&apos;s address bar and paste it below.</p>
                    <label className="field-label mt-3" htmlFor="yt-code">Code from Google</label>
                    <input id="yt-code" className="field" value={ytCode} onChange={(e) => setYtCode(e.target.value)} placeholder="Paste the code here" autoComplete="off" />
                    <div className="mt-3 flex gap-2">
                      <button className="btn-brand" onClick={finishYoutubeConnect} disabled={ytBusy}>{ytBusy ? 'Connecting…' : 'Finish connecting'}</button>
                      <button className="btn-outline" onClick={() => { setYtAuthUrl(''); setYtCode(''); }}>Cancel</button>
                    </div>
                  </div>
                )}
              </>
            ) : c.provider === 'instagram' || c.provider === 'facebook' ? (
              <div className="mt-3">
                <p className="text-sm text-[var(--ss-muted)]">
                  {c.provider === 'instagram'
                    ? 'Instagram needs a professional account (Business or Creator) linked to a Facebook Page. In the Instagram app: Settings → Accounts Centre → Pages, and link the Page. Then connect below and pick that Page.'
                    : 'Facebook Reels post to a Page you manage — never to a personal profile. Connect below and pick the Page to post from.'}
                </p>
                <p className="mt-2 text-xs text-[var(--ss-faint)]">ShortSage uses this connection only to upload clips you choose. We ask Meta only for permission to publish videos and to see which Pages you manage — nothing else. See <a href="https://www.facebook.com/privacy/policy/" target="_blank" rel="noreferrer" className="underline">Meta&apos;s Privacy Policy</a> and the <a href="https://www.facebook.com/legal/terms" target="_blank" rel="noreferrer" className="underline">Meta Terms of Service</a>.</p>
                {metaPages.length > 0 && metaProvider === c.provider ? (
                  <div className="mt-3">
                    <label className="field-label" htmlFor={`meta-page-${c.provider}`}>Pick the Page to publish from</label>
                    <select id={`meta-page-${c.provider}`} className="field" value={metaPageId} onChange={(e) => setMetaPageId(e.target.value)}>
                      <option value="">Choose a Page…</option>
                      {metaPages.map((p) => (
                        <option key={p.id} value={p.id}>{p.name}{p.has_instagram ? '' : ' (no Instagram account linked)'}</option>
                      ))}
                    </select>
                    {c.provider === 'instagram' && <p className="mt-2 text-xs text-[var(--ss-faint)]">Only Pages with a linked Instagram professional account can publish Reels. If your Page is missing here, link the account in Meta Accounts Center first.</p>}
                    <div className="mt-3 flex gap-2">
                      <button className="btn-brand" onClick={finishMetaSelectPage} disabled={metaBusy || !metaPageId}>{metaBusy ? 'Connecting…' : 'Connect this Page'}</button>
                      <button className="btn-outline" onClick={() => { setMetaPages([]); setMetaPageId(''); }}>Cancel</button>
                    </div>
                  </div>
                ) : (
                  <button className="btn-brand mt-3" onClick={() => startMetaConnect(c.provider as 'instagram' | 'facebook')} disabled={metaBusy}>{metaBusy ? 'Starting…' : c.provider === 'instagram' ? 'Connect Instagram' : 'Connect Facebook'}</button>
                )}
              </div>
            ) : c.provider === 'tiktok' ? (
              <div className="mt-3">
                <p className="text-sm text-[var(--ss-muted)]">Connect your own TikTok account to post clips to it. ShortSage uses this connection only to upload clips you choose — we never post anything else.</p>
                <p className="mt-2 text-xs text-[var(--ss-faint)]">Until TikTok approves (audits) the ShortSage app, TikTok keeps API posts visible only to the account owner, even if you pick Everyone. You choose the privacy for each post, and confirm the commercial-content disclosure, in the publish form.</p>
                {!ttAuthUrl ? (
                  <button className="btn-brand mt-3" onClick={startTiktokConnect} disabled={ttBusy}>{ttBusy ? 'Starting…' : 'Connect TikTok'}</button>
                ) : (
                  <div className="mt-3">
                    <a href={ttAuthUrl} target="_blank" rel="noreferrer" className="text-sm font-semibold text-brand underline">Open TikTok sign-in</a>
                    <p className="mt-2 text-xs text-[var(--ss-faint)]">Sign in with your TikTok account. TikTok then sends you to a page that won&apos;t load — copy the code from that page&apos;s address bar and paste it below.</p>
                    <label className="field-label mt-3" htmlFor="tt-code">Code from TikTok</label>
                    <input id="tt-code" className="field" value={ttCode} onChange={(e) => setTtCode(e.target.value)} placeholder="Paste the code here" autoComplete="off" />
                    <div className="mt-3 flex gap-2">
                      <button className="btn-brand" onClick={finishTiktokConnect} disabled={ttBusy}>{ttBusy ? 'Connecting…' : 'Finish connecting'}</button>
                      <button className="btn-outline" onClick={() => { setTtAuthUrl(''); setTtCode(''); }}>Cancel</button>
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <p className="mt-2 text-sm text-[var(--ss-muted)]">{c.setup_note || 'Not available yet.'}</p>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
