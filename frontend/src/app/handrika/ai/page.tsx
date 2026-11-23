'use client';
import AdminShell from '@/components/AdminShell';
import { useEffect, useState } from 'react';
import { fetchAiSettings, adminUpdateAi, getAdminSession, type AiSettings, fetchCustomAiProviders, addCustomAiProvider, updateCustomAiProvider, deleteCustomAiProvider, reorderCustomAiProviders, testCustomAiProvider, type CustomAiProvider } from '@/lib/api';

/** Admin — AI highlight settings. The primary provider is Gemini
 *  (connected credential or a stored key); the free fallback is
 *  OpenRouter (llama-3.3-70b free model, no card needed at
 *  openrouter.ai). When the primary is rate-limited the app
 *  switches to OpenRouter, and when that is not set up either, an
 *  on-device rule still picks clips — analysis never hard-fails
 *  while a transcript exists. Keys are stored 0600 and are never
 *  shown back by the API. */
export default function AdminAiSettings() {
  const [settings, setSettings] = useState<AiSettings | null>(null);
  const [geminiKey, setGeminiKey] = useState('');
  const [openrouterKey, setOpenrouterKey] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [providers, setProviders] = useState<CustomAiProvider[]>([]);
  const [cpName, setCpName] = useState('');
  const [cpBaseUrl, setCpBaseUrl] = useState('');
  const [cpModel, setCpModel] = useState('');
  const [cpKey, setCpKey] = useState('');
  const [editingId, setEditingId] = useState<string | null>(null);
  const [cpBusy, setCpBusy] = useState(false);
  const [cpTest, setCpTest] = useState<Record<string, string>>({});

  async function load() {
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      setSettings(await fetchAiSettings(session.token));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load AI settings.');
    }
  }

  async function loadCustom() {
    try {
      const session = getAdminSession();
      if (!session) return;
      setProviders(await fetchCustomAiProviders(session.token));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load custom providers.');
    }
  }

  useEffect(() => { load(); loadCustom(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function save(body: { api_key?: string; openrouter_api_key?: string }, clear: () => void, what: string) {
    setBusy(true); setError(''); setMessage('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      await adminUpdateAi(session.token, body);
      setMessage(`${what} saved.`);
      clear();
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed.');
    }
    setBusy(false);
  }

  function adminToken(): string {
    const session = getAdminSession();
    if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
    return session.token;
  }

  function clearCustomForm() {
    setCpName(''); setCpBaseUrl(''); setCpModel(''); setCpKey(''); setEditingId(null);
  }

  async function submitCustom() {
    setCpBusy(true); setError(''); setMessage('');
    try {
      const token = adminToken();
      if (editingId) {
        const body: { name?: string; base_url?: string; model?: string; api_key?: string } = {
          name: cpName.trim(), base_url: cpBaseUrl.trim(), model: cpModel.trim(),
        };
        if (cpKey.trim()) body.api_key = cpKey.trim();
        await updateCustomAiProvider(token, editingId, body);
        setMessage('Custom provider updated.');
      } else {
        await addCustomAiProvider(token, {
          name: cpName.trim(), base_url: cpBaseUrl.trim(), model: cpModel.trim(), api_key: cpKey.trim(),
        });
        setMessage('Custom provider added — it now runs in the chain after OpenRouter.');
      }
      clearCustomForm();
      await loadCustom();
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save the custom provider.');
    }
    setCpBusy(false);
  }

  async function toggleCustom(p: CustomAiProvider) {
    setCpBusy(true); setError('');
    try {
      await updateCustomAiProvider(adminToken(), p.id, { enabled: !p.enabled });
      await loadCustom();
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not change the provider.');
    }
    setCpBusy(false);
  }

  async function moveCustom(p: CustomAiProvider, dir: -1 | 1) {
    const idx = providers.findIndex((x) => x.id === p.id);
    const swap = idx + dir;
    if (idx < 0 || swap < 0 || swap >= providers.length) return;
    const ids = providers.map((x) => x.id);
    [ids[idx], ids[swap]] = [ids[swap], ids[idx]];
    setCpBusy(true); setError('');
    try {
      setProviders(await reorderCustomAiProviders(adminToken(), ids));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not reorder providers.');
    }
    setCpBusy(false);
  }

  async function removeCustom(p: CustomAiProvider) {
    if (!window.confirm(`Delete the custom provider "${p.name}"? Its stored key is deleted too.`)) return;
    setCpBusy(true); setError('');
    try {
      await deleteCustomAiProvider(adminToken(), p.id);
      setMessage(`Custom provider "${p.name}" deleted.`);
      if (editingId === p.id) clearCustomForm();
      await loadCustom();
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not delete the provider.');
    }
    setCpBusy(false);
  }

  async function testCustom(p: CustomAiProvider) {
    setCpBusy(true); setError('');
    try {
      const res = await testCustomAiProvider(adminToken(), p.id);
      setCpTest((prev) => ({ ...prev, [p.id]: res.ok ? `✓ ${res.detail}` : `✗ ${res.detail}` }));
      await loadCustom();
    } catch (e) {
      setCpTest((prev) => ({ ...prev, [p.id]: `✗ ${e instanceof Error ? e.message : 'Test failed.'}` }));
    }
    setCpBusy(false);
  }

  return (
    <AdminShell active="ai" title="AI highlights">
      <p className="mt-2 text-gray-400">
        How ShortSage picks highlight clips. Primary: Gemini ({settings?.model ?? 'gemini-2.5-flash'}). If Gemini is rate-limited, the app switches to the free OpenRouter fallback, then to your custom providers in the order below — it never retries the same provider. If no AI answers, an on-device rule still picks clips, and the page says so plainly.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <section className="card mt-6 p-5">
        <h2 className="text-xl font-bold">Current status</h2>
        {!settings && <p className="mt-2 text-sm text-gray-400">Loading…</p>}
        {settings && (
          <div className="mt-4 space-y-3 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span aria-hidden="true" className={`h-2.5 w-2.5 rounded-full ${settings.configured ? 'bg-green-400' : 'bg-amber-400'}`} />
              <span className="text-gray-300">Gemini (primary):</span>
              <strong className="text-white">{settings.configured ? 'Configured' : 'Not configured'}</strong>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <span aria-hidden="true" className={`h-2.5 w-2.5 rounded-full ${settings.openrouter_configured ? 'bg-green-400' : 'bg-amber-400'}`} />
              <span className="text-gray-300">OpenRouter (free fallback):</span>
              <strong className="text-white">{settings.openrouter_configured ? 'Configured' : 'Not configured — on-device rule picks clips when Gemini is busy'}</strong>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <span aria-hidden="true" className={`h-2.5 w-2.5 rounded-full ${settings.custom_providers > 0 ? 'bg-green-400' : 'bg-gray-500'}`} />
              <span className="text-gray-300">Custom providers:</span>
              <strong className="text-white">{settings.custom_providers > 0 ? `${settings.custom_providers} enabled` : 'None added'}</strong>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <span aria-hidden="true" className="h-2.5 w-2.5 rounded-full bg-violet-400" />
              <span className="text-gray-300">Model:</span>
              <span className="font-mono text-xs text-gray-200">{settings.model}</span>
            </div>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="text-xl font-bold">Gemini API key (primary)</h2>
        <p className="mt-2 text-sm text-gray-400">Paste a Gemini API key from Google AI Studio. The connected Google account already works without a pasted key — this field is only for a stored key. The key is never shown back.</p>
        <label className="label mt-4" htmlFor="ai-gemini-key">Gemini API key</label>
        <input id="ai-gemini-key" className="input" type="password" value={geminiKey} onChange={(e) => setGeminiKey(e.target.value)} placeholder="Paste the Gemini API key" autoComplete="off" />
        <button className="btn-primary mt-4" onClick={() => save({ api_key: geminiKey.trim() }, () => setGeminiKey(''), 'Gemini key')} disabled={busy || !geminiKey.trim()}>{busy ? 'Saving…' : 'Save Gemini key'}</button>
      </section>

      <section className="card mt-6 p-5">
        <h2 className="text-xl font-bold">OpenRouter API key (free fallback)</h2>
        <p className="mt-2 text-sm text-gray-400">Free at openrouter.ai — no card needed. Free models allow 50 requests/day. Used only when Gemini is rate-limiting, so highlights keep working. The key is never shown back.</p>
        <label className="label mt-4" htmlFor="ai-openrouter-key">OpenRouter API key</label>
        <input id="ai-openrouter-key" className="input" type="password" value={openrouterKey} onChange={(e) => setOpenrouterKey(e.target.value)} placeholder="Paste the OpenRouter API key" autoComplete="off" />
        <button className="btn-primary mt-4" onClick={() => save({ openrouter_api_key: openrouterKey.trim() }, () => setOpenrouterKey(''), 'OpenRouter key')} disabled={busy || !openrouterKey.trim()}>{busy ? 'Saving…' : 'Save OpenRouter key'}</button>
      </section>

      <section className="card mt-6 p-5">
        <h2 className="text-xl font-bold">Custom AI providers</h2>
        <p className="mt-2 text-sm text-gray-400">Add any OpenAI-compatible provider — OpenAI, Ollama on your own server, together.ai, or any GPT-style API. They run in the order below, after OpenRouter and before the on-device rule; a provider that fails or rate-limits is skipped, never retried. A custom provider receives the video transcript — the same text the OpenRouter fallback receives — so it can pick highlights. Only providers you add here are ever contacted, and only from the server. Keys are stored on the server and never shown back.</p>

        {providers.length > 0 && (
          <div className="mt-4 space-y-3">
            {providers.map((p, idx) => (
              <div key={p.id} className="rounded-lg border border-white/10 p-3 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <strong className="text-white">{p.name}</strong>
                  <span className="font-mono text-xs text-gray-400">{p.model}</span>
                  <span className={`rounded-full px-2 py-0.5 text-xs ${p.enabled ? 'bg-green-500/15 text-green-300' : 'bg-gray-500/15 text-gray-400'}`}>{p.enabled ? 'Enabled' : 'Disabled'}</span>
                  {p.last_test_ok === true && <span className="text-xs text-green-300">Last test: passed</span>}
                  {p.last_test_ok === false && <span className="text-xs text-red-300" title={p.last_test_error ?? ''}>Last test: failed</span>}
                </div>
                <p className="mt-1 break-all font-mono text-xs text-gray-400">{p.endpoint_url}</p>
                {cpTest[p.id] && <p className="mt-1 text-xs text-gray-300">{cpTest[p.id]}</p>}
                <div className="mt-2 flex flex-wrap gap-2">
                  <button id={`custom-ai-test-${p.id}`} className="btn-ghost !px-3 !py-1 text-xs" onClick={() => testCustom(p)} disabled={cpBusy}>Test</button>
                  <button className="btn-ghost !px-3 !py-1 text-xs" onClick={() => { setEditingId(p.id); setCpName(p.name); setCpBaseUrl(p.base_url); setCpModel(p.model); setCpKey(''); }}>Edit</button>
                  <label className="flex items-center gap-1 text-xs text-gray-300">
                    <input id={`custom-ai-enable-${p.id}`} type="checkbox" checked={p.enabled} onChange={() => toggleCustom(p)} disabled={cpBusy} /> Enabled
                  </label>
                  <button id={`custom-ai-up-${p.id}`} className="btn-ghost !px-3 !py-1 text-xs" onClick={() => moveCustom(p, -1)} disabled={cpBusy || idx === 0}>↑ Up</button>
                  <button id={`custom-ai-down-${p.id}`} className="btn-ghost !px-3 !py-1 text-xs" onClick={() => moveCustom(p, 1)} disabled={cpBusy || idx === providers.length - 1}>↓ Down</button>
                  <button id={`custom-ai-delete-${p.id}`} className="btn-ghost !px-3 !py-1 text-xs !text-red-300" onClick={() => removeCustom(p)} disabled={cpBusy}>Delete</button>
                </div>
              </div>
            ))}
          </div>
        )}
        {providers.length === 0 && <p className="mt-4 text-sm text-gray-400">No custom providers yet.</p>}

        <h3 className="mt-6 text-base font-bold">{editingId ? 'Edit provider' : 'Add a provider'}</h3>
        <label className="label mt-4" htmlFor="custom-ai-name">Name</label>
        <input id="custom-ai-name" className="input" type="text" value={cpName} onChange={(e) => setCpName(e.target.value)} placeholder="e.g. My OpenAI key" autoComplete="off" />
        <label className="label mt-4" htmlFor="custom-ai-base-url">Base URL</label>
        <input id="custom-ai-base-url" className="input" type="text" value={cpBaseUrl} onChange={(e) => setCpBaseUrl(e.target.value)} placeholder="https://api.openai.com/v1  (or http://127.0.0.1:11434/v1 for local Ollama)" autoComplete="off" />
        <p className="mt-1 text-xs text-gray-500">The API base — /chat/completions is added automatically if you do not include it.</p>
        <label className="label mt-4" htmlFor="custom-ai-model">Model</label>
        <input id="custom-ai-model" className="input" type="text" value={cpModel} onChange={(e) => setCpModel(e.target.value)} placeholder="e.g. gpt-4o, llama3, mixtral-8x7b" autoComplete="off" />
        <label className="label mt-4" htmlFor="custom-ai-key">API key</label>
        <input id="custom-ai-key" className="input" type="password" value={cpKey} onChange={(e) => setCpKey(e.target.value)} placeholder={editingId ? 'Leave empty to keep the stored key' : 'Paste the provider API key'} autoComplete="off" />
        <div className="mt-4 flex flex-wrap gap-2">
          <button id="custom-ai-save" className="btn-primary" onClick={submitCustom} disabled={cpBusy || !cpName.trim() || !cpBaseUrl.trim() || !cpModel.trim() || (!editingId && !cpKey.trim())}>{cpBusy ? 'Saving…' : editingId ? 'Save changes' : 'Add provider'}</button>
          {editingId && <button className="btn-ghost" onClick={clearCustomForm} disabled={cpBusy}>Cancel edit</button>}
        </div>
      </section>
    </AdminShell>
  );
}
