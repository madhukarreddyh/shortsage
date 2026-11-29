'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import { adminApiAnalytics, adminListApiKeys, adminPublicApiSettings, adminRevokeApiKey, adminRotateApiKey, adminSetApiKeyStatus, adminSetPublicApiSettings, type ApiAnalytics, type ApiKeyInfo, type PublicApiSettings } from '@/lib/api';

/** Admin — Public API control. Master switch (OFF by default,
 *  audited), API pricing (never hardcoded; nothing shown to
 *  customers until set here), full key control (view / disable /
 *  enable / rotate / revoke, audited). The admin does NOT add
 *  credits — API minutes are bought self-serve by the customer. */
export default function AdminPublicApi() {
  const [settings, setSettings] = useState<PublicApiSettings | null>(null);
  const [keys, setKeys] = useState<ApiKeyInfo[]>([]);
  const [analytics, setAnalytics] = useState<ApiAnalytics | null>(null);
  const [rotated, setRotated] = useState<ApiKeyInfo | null>(null);
  const [priceInr, setPriceInr] = useState('');
  const [priceUsd, setPriceUsd] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      const s = await adminPublicApiSettings();
      setSettings(s);
      setPriceInr(s.pricing.price_per_minute_inr_paise?.toString() ?? '');
      setPriceUsd(s.pricing.price_per_minute_usd_cents?.toString() ?? '');
      setKeys(await adminListApiKeys());
      setAnalytics(await adminApiAnalytics());
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not load Public API settings.'); }
  }
  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function toggle(enabled: boolean) {
    setBusy(true); setError(''); setMessage('');
    try {
      setSettings(await adminSetPublicApiSettings({ enabled }));
      setMessage(enabled ? 'Public API enabled.' : 'Public API disabled — /v1 now answers 404 and developer pages show “Developer tools coming soon”.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Save failed.'); }
    setBusy(false);
  }
  async function savePricing() {
    setBusy(true); setError(''); setMessage('');
    try {
      const pricing: Record<string, unknown> = {};
      pricing.price_per_minute_inr_paise = priceInr.trim() === '' ? null : Number(priceInr);
      pricing.price_per_minute_usd_cents = priceUsd.trim() === '' ? null : Number(priceUsd);
      setSettings(await adminSetPublicApiSettings({ pricing }));
      setMessage('API pricing saved. It is shown to customers only once set.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Save failed.'); }
    setBusy(false);
  }
  async function setKeyStatus(id: string, status: string) {
    setBusy(true); setError('');
    try { await adminSetApiKeyStatus(id, status, 'admin action from Public API page'); setKeys(await adminListApiKeys()); }
    catch (e) { setError(e instanceof Error ? e.message : 'Update failed.'); }
    setBusy(false);
  }
  async function revoke(id: string) {
    if (!window.confirm('Revoke this API key? It stops working immediately.')) return;
    setBusy(true); setError('');
    try { await adminRevokeApiKey(id, 'admin action from Public API page'); setKeys(await adminListApiKeys()); }
    catch (e) { setError(e instanceof Error ? e.message : 'Revoke failed.'); }
    setBusy(false);
  }
  async function rotate(id: string) {
    setBusy(true); setError(''); setRotated(null);
    try {
      const r = await adminRotateApiKey(id);
      setRotated(r);
      setMessage('Key rotated. Give the new key to the customer through a secure channel — it will never be shown again.');
      setKeys(await adminListApiKeys());
    } catch (e) { setError(e instanceof Error ? e.message : 'Rotate failed.'); }
    setBusy(false);
  }

  return (
    <AdminShell active="public-api" title="Public API" description="Master switch, pricing and key control. The admin never adds credits.">
      {error && <p className="mt-4 text-sm text-red-500">{error}</p>}
      {message && <p className="mt-4 text-sm">{message}</p>}
      {!settings && !error && <p className="mt-4 text-[var(--ss-muted)]">Loading…</p>}
      {settings && (
        <>
          <section className="mt-6 rounded-lg border border-[var(--ss-line)] p-4">
            <h2 className="font-semibold">Master switch — currently {settings.enabled ? 'ON' : 'OFF (default)'}</h2>
            <p className="mt-1 text-sm text-[var(--ss-muted)]">When OFF, every /v1 endpoint answers 404 and developer pages show “Developer tools coming soon”. Enabling is audited.</p>
            <button onClick={() => toggle(!settings.enabled)} disabled={busy} className="mt-3 rounded-lg bg-[var(--ss-accent)] px-4 py-2 font-medium text-black disabled:opacity-50">
              {settings.enabled ? 'Disable Public API' : 'Enable Public API'}
            </button>
          </section>

          <section className="mt-6 rounded-lg border border-[var(--ss-line)] p-4">
            <h2 className="font-semibold">API pricing — {settings.pricing.configured ? 'set' : 'not set (nothing shown to customers)'}</h2>
            <p className="mt-1 text-sm text-[var(--ss-muted)]">Price per processing minute, in minor units. Leave blank to unset. Never hardcoded anywhere.</p>
            <div className="mt-3 flex flex-wrap gap-2">
              <label className="text-sm">INR paise/min <input value={priceInr} onChange={(e) => setPriceInr(e.target.value)} inputMode="numeric" className="ml-1 w-24 rounded border border-[var(--ss-line-strong)] bg-[var(--ss-raised)] px-2 py-1" /></label>
              <label className="text-sm">USD cents/min <input value={priceUsd} onChange={(e) => setPriceUsd(e.target.value)} inputMode="numeric" className="ml-1 w-24 rounded border border-[var(--ss-line-strong)] bg-[var(--ss-raised)] px-2 py-1" /></label>
              <button onClick={savePricing} disabled={busy} className="rounded-lg bg-[var(--ss-accent)] px-4 py-1 font-medium text-black disabled:opacity-50">Save pricing</button>
            </div>
          </section>

          {rotated?.api_key && (
            <div className="mt-6 rounded-lg border border-amber-500 p-4">
              <p className="font-semibold">Rotated key — copy it now. It will never be shown again.</p>
              <code className="mt-2 block break-all rounded bg-[var(--ss-raised)] p-2">{rotated.api_key}</code>
            </div>
          )}

          <section className="mt-6">
            <h2 className="font-semibold">API keys ({keys.length})</h2>
            {keys.length === 0 && <p className="mt-2 text-sm text-[var(--ss-muted)]">No keys yet.</p>}
            <ul className="mt-3 space-y-2">
              {keys.map((k) => (
                <li key={k.id} className="rounded-lg border border-[var(--ss-line)] p-3">
                  <p className="font-medium">{k.name} <span className="text-sm text-[var(--ss-muted)]">({k.prefix}…, {k.status}) — {k.owner_email}</span></p>
                  <p className="text-sm text-[var(--ss-muted)]">Created {k.created_at ?? '—'} · used {k.usage_count} times</p>
                  <div className="mt-2 flex gap-2">
                    {k.status === 'active'
                      ? <button onClick={() => setKeyStatus(k.id, 'disabled')} disabled={busy} className="rounded border border-[var(--ss-line-strong)] px-3 py-1 text-sm disabled:opacity-50">Disable</button>
                      : k.status === 'disabled'
                        ? <button onClick={() => setKeyStatus(k.id, 'active')} disabled={busy} className="rounded border border-[var(--ss-line-strong)] px-3 py-1 text-sm disabled:opacity-50">Enable</button>
                        : null}
                    <button onClick={() => rotate(k.id)} disabled={busy || k.status === 'revoked'} className="rounded border border-[var(--ss-line-strong)] px-3 py-1 text-sm disabled:opacity-50">Rotate</button>
                    <button onClick={() => revoke(k.id)} disabled={busy || k.status === 'revoked'} className="rounded border border-[var(--ss-line-strong)] px-3 py-1 text-sm disabled:opacity-50">Revoke</button>
                  </div>
                </li>
              ))}
            </ul>
          </section>

          {analytics && (
            <section className="mt-6">
              <h2 className="font-semibold">All customers — analytics</h2>
              <p className="mt-2 text-sm text-[var(--ss-muted)]">
                {analytics.total_requests} requests · {analytics.successful_requests} ok · {analytics.failed_requests} failed ·
                {' '}error rate {(analytics.error_rate * 100).toFixed(1)}% · avg latency {analytics.avg_latency_ms} ms ·
                {' '}{analytics.total_minutes_charged} minutes charged · webhook deliveries {analytics.webhook_deliveries.delivered}/{analytics.webhook_deliveries.total} delivered.
              </p>
            </section>
          )}
        </>
      )}
    </AdminShell>
  );
}
