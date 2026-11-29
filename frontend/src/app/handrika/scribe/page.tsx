'use client';
import AdminShell from '@/components/AdminShell';
import { useEffect, useState } from 'react';
import { fetchScribeSettings, adminUpdateScribe, adminTestScribe, fetchScribeUsage, type ScribeSettings } from '@/lib/api';

/** Admin — hybrid speech-to-text settings. All plans include all
 *  languages (user decision 2026-11-25): free users transcribe
 *  with local Whisper in every language; paid users
 *  (Creator / Studio Pro / Business) use ElevenLabs Scribe. When
 *  Scribe is unavailable, errors, or credits run low, paid jobs
 *  fall back to Whisper automatically. The key is stored encrypted
 *  server-side and is never shown back by the API. */
export default function AdminScribeSettings() {
  const [settings, setSettings] = useState<ScribeSettings | null>(null);
  const [apiKey, setApiKey] = useState('');
  const [perUserCap, setPerUserCap] = useState(120);
  const [globalCap, setGlobalCap] = useState(600);
  // Transcription model (admin-configurable, default scribe_v3).
  // scribe_v2 is the automatic fallback when the configured model
  // errors — the fallback is server-side, never a user choice.
  const [scribeModel, setScribeModel] = useState('scribe_v3');
  // Picker display names ("ShortSage Lite" / "ShortSage Pro" by
  // default) — admin-editable, stored server-side, validated there
  // (non-empty, 40 chars max, no provider/model names).
  const [standardName, setStandardName] = useState('ShortSage Lite');
  const [proName, setProName] = useState('ShortSage Pro');
  const [usage, setUsage] = useState<{ date: string; users: Record<string, number>; global_minutes_today: number; alerts: { ts: number; kind: string; detail: string; at: string }[] } | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [testResult, setTestResult] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      const s = await fetchScribeSettings();
      setSettings(s);
      setPerUserCap(s.max_scribe_minutes_per_user_per_day);
      setGlobalCap(s.max_scribe_minutes_global_per_day);
      setScribeModel(s.scribe_model || 'scribe_v3');
      setStandardName(s.standard_name || 'ShortSage Lite');
      setProName(s.pro_name || 'ShortSage Pro');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load Scribe settings.');
    }
    try {
      setUsage(await fetchScribeUsage());
    } catch { /* usage is informational; settings still load */ }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function save(body: Record<string, unknown>, what: string) {
    setBusy(true); setError(''); setMessage(''); setTestResult('');
    try {
      const saved = await adminUpdateScribe(body);
      setSettings(saved);
      setApiKey('');
      setMessage(`${what} saved.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed.');
    }
    setBusy(false);
  }

  async function test() {
    setBusy(true); setError(''); setMessage(''); setTestResult('');
    try {
      const result = await adminTestScribe();
      setTestResult(result.detail);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Test failed.');
    }
    setBusy(false);
  }

  return (
    <AdminShell active="scribe" title="Speech-to-text (Scribe)">
      <div className="max-w-3xl space-y-6">
        <p className="text-sm text-gray-600">
          Free users transcribe with local Whisper in every language.
          Paid users (Creator, Studio Pro, Business) use ElevenLabs Scribe (330 credits
          per minute). When Scribe is unavailable, errors, or credits run low, paid jobs
          fall back to Whisper automatically — Scribe minutes always count against the
          same weekly minutes pool.
        </p>
        {error && <p className="rounded border border-red-300 bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p>}
        {message && <p className="rounded border border-green-300 bg-green-50 px-3 py-2 text-sm text-green-700">{message}</p>}
        {testResult && <p className="rounded border border-[var(--ss-line-strong)] bg-[var(--ss-raised)] px-3 py-2 text-sm text-[var(--ss-text)]">{testResult}</p>}

        <section className="rounded border p-4 space-y-3">
          <h2 className="font-semibold">Scribe API key</h2>
          <p className="text-sm text-gray-600">
            Status: {settings ? (settings.configured ? `Configured${settings.api_key_hint ? ` (${settings.api_key_hint})` : ''}` : 'Not configured — paid users use Whisper until a key is added.') : 'Loading…'}
            {settings?.api_key_from_env ? ' (key comes from the server environment)' : ''}
          </p>
          <label className="block text-sm">
            <span className="text-gray-700">New API key</span>
            <input type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)}
              placeholder="Paste the ElevenLabs API key here" autoComplete="off"
              className="mt-1 block w-full rounded border px-3 py-2" />
          </label>
          <div className="flex flex-wrap gap-2">
            <button disabled={busy || !apiKey.trim()} onClick={() => save({ api_key: apiKey.trim() }, 'API key')}
              className="rounded bg-black px-4 py-2 text-sm text-white disabled:opacity-50">Save key</button>
            {settings?.configured && !settings.api_key_from_env && (
              <button disabled={busy} onClick={() => save({ clear_api_key: true }, 'Key cleared')}
                className="rounded border px-4 py-2 text-sm disabled:opacity-50">Remove key</button>
            )}
            <button disabled={busy || !settings?.configured} onClick={test}
              className="rounded border px-4 py-2 text-sm disabled:opacity-50">Test connection</button>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={settings?.enabled ?? true}
                disabled={busy || !settings}
                onChange={(e) => save({ enabled: e.target.checked }, 'Scribe enabled flag')} />
              Scribe enabled
            </label>
          </div>
        </section>

        <section className="rounded border p-4 space-y-3">
          <h2 className="font-semibold">Transcription model</h2>
          <p className="text-sm text-gray-600">
            The model used for paid transcriptions. When the selected model errors,
            the server automatically retries once with scribe_v2 on the same audio
            before falling back to the free engine. Audio is sent as FLAC, with
            speaker labels and sound-event tags off.
          </p>
          <label className="block text-sm">
            <span className="text-gray-700">Model</span>
            <select value={scribeModel} onChange={(e) => setScribeModel(e.target.value)}
              disabled={busy || !settings}
              className="mt-1 block w-full rounded border px-3 py-2">
              {(settings?.scribe_models ?? ['scribe_v3', 'scribe_v2']).map((m) => (
                <option key={m} value={m}>{m}</option>
              ))}
            </select>
          </label>
          <div className="flex flex-wrap gap-2">
            <button disabled={busy || !settings || scribeModel === settings?.scribe_model}
              onClick={() => save({ scribe_model: scribeModel }, 'Transcription model')}
              className="rounded bg-black px-4 py-2 text-sm text-white disabled:opacity-50">Save model</button>
          </div>
        </section>

        <section className="rounded border p-4 space-y-3">
          <h2 className="font-semibold">Transcription quality names</h2>
          <p className="text-sm text-gray-600">
            These are the two options users see in the transcription quality picker when they
            start an analysis. Renaming them here renames the picker everywhere. Names must be
            non-empty, at most 40 characters, and must not name an AI provider or model.
          </p>
          <label className="block text-sm">
            <span className="text-gray-700">Free option (default for free accounts)</span>
            <input type="text" maxLength={40} value={standardName} onChange={(e) => setStandardName(e.target.value)}
              className="mt-1 block w-full rounded border px-3 py-2" />
          </label>
          <label className="block text-sm">
            <span className="text-gray-700">Premium option (default for paid accounts; one free trial video)</span>
            <input type="text" maxLength={40} value={proName} onChange={(e) => setProName(e.target.value)}
              className="mt-1 block w-full rounded border px-3 py-2" />
          </label>
          <button disabled={busy}
            onClick={() => save({ standard_name: standardName.trim(), pro_name: proName.trim() }, 'Quality names')}
            className="rounded bg-black px-4 py-2 text-sm text-white disabled:opacity-50">Save names</button>
        </section>

        <section className="rounded border p-4 space-y-3">
          <h2 className="font-semibold">Cost caps</h2>
          <p className="text-sm text-gray-600">
            Scribe is billed per audio hour, so there is no credit-balance
            cutoff: a job runs unless a cap below is hit or Scribe itself
            refuses it (then it falls back to Whisper and an alert is recorded).
          </p>
          <label className="block text-sm">
            <span className="text-gray-700">Max Scribe minutes per user per day</span>
            <input type="number" min={0} value={perUserCap} onChange={(e) => setPerUserCap(Number(e.target.value))}
              className="mt-1 block w-48 rounded border px-3 py-2" />
          </label>
          <label className="block text-sm">
            <span className="text-gray-700">Max Scribe minutes globally per day</span>
            <input type="number" min={0} value={globalCap} onChange={(e) => setGlobalCap(Number(e.target.value))}
              className="mt-1 block w-48 rounded border px-3 py-2" />
          </label>
          <button disabled={busy}
            onClick={() => save({ max_scribe_minutes_per_user_per_day: perUserCap, max_scribe_minutes_global_per_day: globalCap }, 'Caps')}
            className="rounded bg-black px-4 py-2 text-sm text-white disabled:opacity-50">Save caps</button>
        </section>

        <section className="rounded border p-4 space-y-3">
          <h2 className="font-semibold">Usage today ({usage?.date ?? '—'})</h2>
          <p className="text-sm text-gray-600">
            Global Scribe minutes today: {usage?.global_minutes_today ?? 0}
          </p>
          {usage && Object.keys(usage.users).length > 0 ? (
            <ul className="text-sm">
              {Object.entries(usage.users).map(([email, minutes]) => (
                <li key={email}>{email}: {minutes} min</li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-gray-500">No Scribe minutes used today.</p>
          )}
          {usage && usage.alerts.length > 0 && (
            <div>
              <h3 className="text-sm font-semibold">Recent alerts</h3>
              <ul className="text-sm text-gray-700">
                {usage.alerts.map((a) => (
                  <li key={a.ts}>{a.at}: {a.detail}</li>
                ))}
              </ul>
            </div>
          )}
        </section>
      </div>
    </AdminShell>
  );
}
