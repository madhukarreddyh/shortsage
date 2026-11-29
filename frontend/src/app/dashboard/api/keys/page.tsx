'use client';
import { useEffect, useState } from 'react';
import { notFound } from 'next/navigation';
import { ApiError, createMyApiKey, createMyApiWebhook, deleteMyApiWebhook, fetchApiAccess, fetchMyApiWatermark, listMyApiKeys, listMyApiWebhooks, revokeMyApiKey, rotateMyApiKey, setMyApiWatermark, type ApiKeyInfo, type ApiWebhook } from '@/lib/api';

/** The customer's own API access page — Business API buyers ONLY.
 *  Anyone else gets the same 404 as a nonexistent route. Keys are
 *  created here by the customer (self-serve); the full key is shown
 *  ONCE, right after creation, and never again. */
export default function ApiKeysPage() {
  const [keys, setKeys] = useState<ApiKeyInfo[]>([]);
  const [hooks, setHooks] = useState<ApiWebhook[]>([]);
  const [newKey, setNewKey] = useState<ApiKeyInfo | null>(null);
  const [newSecret, setNewSecret] = useState('');
  const [name, setName] = useState('Default key');
  const [hookUrl, setHookUrl] = useState('');
  const [watermark, setWatermark] = useState('shortsage');
  const [missing, setMissing] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      const access = await fetchApiAccess();
      if (!access.has_access) { setMissing(true); return; }
      setKeys(await listMyApiKeys());
      setHooks(await listMyApiWebhooks());
      setWatermark((await fetchMyApiWatermark()).mode);
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) setMissing(true);
      else setError(e instanceof Error ? e.message : 'Could not load API keys.');
    }
  }
  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);
  if (missing) notFound();

  async function createKey() {
    setBusy(true); setError(''); setMessage(''); setNewKey(null);
    try {
      const created = await createMyApiKey(name.trim() || 'Default key');
      setNewKey(created);
      setMessage('Key created. Copy it now — it will never be shown again.');
      await load();
    } catch (e) { setError(e instanceof Error ? e.message : 'Key creation failed.'); }
    setBusy(false);
  }
  async function rotate(id: string) {
    setBusy(true); setError(''); setMessage(''); setNewKey(null);
    try {
      const rotated = await rotateMyApiKey(id);
      setNewKey(rotated);
      setMessage('Key rotated. The old key no longer works. Copy the new key now — it will never be shown again.');
      await load();
    } catch (e) { setError(e instanceof Error ? e.message : 'Rotate failed.'); }
    setBusy(false);
  }
  async function revoke(id: string) {
    if (!window.confirm('Revoke this API key? It stops working immediately.')) return;
    setBusy(true);
    try { await revokeMyApiKey(id); setMessage('Key revoked.'); await load(); }
    catch (e) { setError(e instanceof Error ? e.message : 'Revoke failed.'); }
    setBusy(false);
  }
  async function createHook() {
    setBusy(true); setError(''); setMessage(''); setNewSecret('');
    try {
      const created = await createMyApiWebhook(hookUrl.trim(), ['video.analyzed', 'clip.rendered', 'clip.failed']);
      setNewSecret(created.secret ?? '');
      setMessage('Webhook registered. Copy the signing secret now — it will never be shown again.');
      setHookUrl('');
      await load();
    } catch (e) { setError(e instanceof Error ? e.message : 'Webhook creation failed.'); }
    setBusy(false);
  }
  async function saveWatermark(mode: string) {
    setBusy(true); setError('');
    try { setWatermark((await setMyApiWatermark(mode)).mode); setMessage('API watermark setting saved.'); }
    catch (e) { setError(e instanceof Error ? e.message : 'Save failed.'); }
    setBusy(false);
  }

  return (
    <main className="mx-auto max-w-4xl px-4 py-16">
      <h1 className="text-3xl font-bold">API keys and webhooks</h1>
      <p className="mt-2 text-[var(--ss-muted)]">Business API access. Your keys authenticate the Public API — send the key in the <code>X-API-Key</code> header.</p>
      {error && <p className="mt-4 text-sm text-red-500">{error}</p>}
      {message && <p className="mt-4 text-sm">{message}</p>}
      {newKey?.api_key && (
        <div className="mt-4 rounded-lg border border-amber-500 p-4">
          <p className="font-semibold">Your new API key — copy it now. It will never be shown again.</p>
          <code className="mt-2 block break-all rounded bg-[var(--ss-raised)] p-2">{newKey.api_key}</code>
        </div>
      )}

      <h2 className="mt-8 text-xl font-semibold">Create a key</h2>
      <div className="mt-3 flex gap-2">
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Key name" className="rounded-lg border border-[var(--ss-line-strong)] bg-[var(--ss-raised)] px-3 py-2" />
        <button onClick={createKey} disabled={busy} className="rounded-lg bg-[var(--ss-accent)] px-4 py-2 font-medium text-black disabled:opacity-50">Create API key</button>
      </div>

      <h2 className="mt-8 text-xl font-semibold">Your keys</h2>
      {keys.length === 0 && <p className="mt-2 text-sm text-[var(--ss-muted)]">No keys yet.</p>}
      <ul className="mt-3 space-y-2">
        {keys.map((k) => (
          <li key={k.id} className="rounded-lg border border-[var(--ss-line)] p-3">
            <p className="font-medium">{k.name} <span className="text-sm text-[var(--ss-muted)]">({k.prefix}…, {k.status})</span></p>
            <p className="text-sm text-[var(--ss-muted)]">Created {k.created_at ?? '—'} · used {k.usage_count} times{ k.last_used_at ? ` · last used ${k.last_used_at}` : ''}</p>
            <div className="mt-2 flex gap-2">
              <button onClick={() => rotate(k.id)} disabled={busy || k.status !== 'active'} className="rounded border border-[var(--ss-line-strong)] px-3 py-1 text-sm disabled:opacity-50">Rotate</button>
              <button onClick={() => revoke(k.id)} disabled={busy || k.status === 'revoked'} className="rounded border border-[var(--ss-line-strong)] px-3 py-1 text-sm disabled:opacity-50">Revoke</button>
            </div>
          </li>
        ))}
      </ul>

      <h2 className="mt-8 text-xl font-semibold">Watermark on API videos</h2>
      <p className="mt-2 text-sm text-[var(--ss-muted)]">API renders carry the ShortSage watermark by default. You may use your own logo instead (when one is enabled on your account) or turn it off.</p>
      <div className="mt-3 flex gap-2">
        {(['shortsage', 'custom', 'none'] as const).map((m) => (
          <button key={m} onClick={() => saveWatermark(m)} disabled={busy} className={`rounded-lg border px-3 py-2 text-sm ${watermark === m ? 'border-[var(--ss-accent)] bg-brand-soft' : 'border-[var(--ss-line-strong)]'}`}>
            {m === 'shortsage' ? 'ShortSage watermark' : m === 'custom' ? 'My logo' : 'None'}
          </button>
        ))}
      </div>

      <h2 className="mt-8 text-xl font-semibold">Webhooks</h2>
      <p className="mt-2 text-sm text-[var(--ss-muted)]">Deliveries are signed with HMAC-SHA256 (header <code>X-ShortSage-Signature</code>). Events: video.analyzed, clip.rendered, clip.failed.</p>
      <div className="mt-3 flex gap-2">
        <input value={hookUrl} onChange={(e) => setHookUrl(e.target.value)} placeholder="https://example.com/hooks/shortsage" className="flex-1 rounded-lg border border-[var(--ss-line-strong)] bg-[var(--ss-raised)] px-3 py-2" />
        <button onClick={createHook} disabled={busy || !hookUrl.trim()} className="rounded-lg bg-[var(--ss-accent)] px-4 py-2 font-medium text-black disabled:opacity-50">Add webhook</button>
      </div>
      {newSecret && (
        <div className="mt-4 rounded-lg border border-amber-500 p-4">
          <p className="font-semibold">Webhook signing secret — copy it now. It will never be shown again.</p>
          <code className="mt-2 block break-all rounded bg-[var(--ss-raised)] p-2">{newSecret}</code>
        </div>
      )}
      <ul className="mt-3 space-y-2">
        {hooks.map((h) => (
          <li key={h.id} className="flex items-center justify-between rounded-lg border border-[var(--ss-line)] p-3">
            <div>
              <p className="font-medium">{h.url}</p>
              <p className="text-sm text-[var(--ss-muted)]">{h.events.join(', ')} · secret {h.secret_hint} · {h.deliveries} deliveries</p>
            </div>
            <button onClick={async () => { await deleteMyApiWebhook(h.id); await load(); }} className="rounded border border-[var(--ss-line-strong)] px-3 py-1 text-sm">Delete</button>
          </li>
        ))}
        {hooks.length === 0 && <li className="mt-2 text-sm text-[var(--ss-muted)]">No webhooks yet.</li>}
      </ul>
    </main>
  );
}
