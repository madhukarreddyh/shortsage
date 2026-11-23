'use client';
import AdminShell from '@/components/AdminShell';
import { useState } from 'react';
import { adminAddCaptionLanguage, adminDeleteCaptionLanguage, adminFetchCaptionLanguages, adminUpdateCaptionLanguage, type CaptionLanguage } from '@/lib/api';

const CORE = new Set(['en', 'te', 'hi']);

export default function AdminCaptionLanguages() {
  const [token, setToken] = useState('');
  const [langs, setLangs] = useState<CaptionLanguage[] | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState({ code: '', name: '', native_name: '', direction: 'ltr', font_family: 'Noto Sans', font_file: '', supports_transcription: true, supports_translation: true });

  async function load() {
    // No typed token needed when signed in: the API layer falls back
    // to the admin session token from /handrika/login.
    setBusy(true); setError(''); setMessage('');
    try { setLangs(await adminFetchCaptionLanguages(token.trim())); setMessage('Loaded.'); }
    catch (e) { setError(e instanceof Error ? e.message : 'Could not load.'); setLangs(null); }
    setBusy(false);
  }

  async function add() {
    setBusy(true); setError(''); setMessage('');
    try {
      const created = await adminAddCaptionLanguage(token.trim(), form);
      setMessage(`Added ${created.native_name} (${created.name}, ${created.code}).`);
      setForm({ code: '', name: '', native_name: '', direction: 'ltr', font_family: 'Noto Sans', font_file: '', supports_transcription: true, supports_translation: true });
      await load();
    } catch (e) { setError(e instanceof Error ? e.message : 'Add failed.'); }
    setBusy(false);
  }

  async function patch(code: string, patch: Record<string, unknown>) {
    setBusy(true); setError(''); setMessage('');
    try { await adminUpdateCaptionLanguage(token.trim(), code, patch); setMessage(`Updated ${code}.`); await load(); }
    catch (e) { setError(e instanceof Error ? e.message : 'Update failed.'); }
    setBusy(false);
  }

  async function remove(code: string) {
    if (!window.confirm(`Delete caption language ${code}? This cannot be undone.`)) return;
    setBusy(true); setError(''); setMessage('');
    try { setMessage(await adminDeleteCaptionLanguage(token.trim(), code)); await load(); }
    catch (e) { setError(e instanceof Error ? e.message : 'Delete failed.'); }
    setBusy(false);
  }

  return (
    <AdminShell active="captions" title="Caption languages">
      <p className="mt-2 text-gray-400">Captions are available in Telugu, Hindi, English, Tamil, Kannada, Marathi, Gujarati and many global languages. Add a new language here — give its code, names and font. Burned-in captions always render with that language&apos;s font, so non-Latin scripts never turn into garbled boxes.</p>

      <div className="card mt-6 p-5">
        <label className="label" htmlFor="admin-token">Admin token</label>
        <div className="flex flex-col gap-3 sm:flex-row">
          <input id="admin-token" type="password" className="input flex-1" value={token} onChange={(e) => setToken(e.target.value)} placeholder="ADMIN_TOKEN from backend .env" autoComplete="off" />
          <button className="btn-primary justify-center" onClick={load} disabled={busy}>{busy ? 'Loading…' : 'Load'}</button>
        </div>
        {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
        {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
      </div>

      {langs && (
        <>
          <section className="card mt-6 p-5">
            <h2 className="text-xl font-bold">Add a language</h2>
            <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
              <div><label className="label" htmlFor="new-code">Code (e.g. ne, fr-CA, zh-Hans)</label><input id="new-code" className="input" value={form.code} onChange={(e) => setForm({ ...form, code: e.target.value })} placeholder="ne" /></div>
              <div><label className="label" htmlFor="new-name">Name (English)</label><input id="new-name" className="input" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="Nepali" /></div>
              <div><label className="label" htmlFor="new-native">Native name</label><input id="new-native" className="input" value={form.native_name} onChange={(e) => setForm({ ...form, native_name: e.target.value })} placeholder="नेपाली" /></div>
              <div><label className="label" htmlFor="new-dir">Direction</label><select id="new-dir" className="input" value={form.direction} onChange={(e) => setForm({ ...form, direction: e.target.value })}><option value="ltr">Left-to-right</option><option value="rtl">Right-to-left</option></select></div>
              <div><label className="label" htmlFor="new-font">Font family</label><input id="new-font" className="input" value={form.font_family} onChange={(e) => setForm({ ...form, font_family: e.target.value })} placeholder="Noto Sans Devanagari" /></div>
              <div><label className="label" htmlFor="new-fontfile">Font file (optional)</label><input id="new-fontfile" className="input" value={form.font_file} onChange={(e) => setForm({ ...form, font_file: e.target.value })} placeholder="NotoSansDevanagari-Regular.ttf" /></div>
            </div>
            <button className="btn-primary mt-4" onClick={add} disabled={busy || !form.code.trim() || !form.name.trim() || !form.native_name.trim()}>Add language</button>
          </section>

          <section className="card mt-6 p-5">
            <h2 className="text-xl font-bold">Languages ({langs.length})</h2>
            <ul className="mt-3 space-y-2 text-sm">
              {langs.map((l) => (
                <li key={l.code} className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-[#1c1c2e] px-3 py-2">
                  <span><strong>{l.native_name}</strong> — {l.name} <span className="text-gray-500">({l.code}, {l.direction}, {l.font_family})</span>{l.is_default ? ' · default' : ''}</span>
                  <span className="flex flex-wrap gap-2">
                    <button className="btn-ghost" onClick={() => patch(l.code, { is_active: !l.is_active })} disabled={busy}>{l.is_active ? 'Disable' : 'Enable'}</button>
                    {!l.is_default && <button className="btn-ghost" onClick={() => patch(l.code, { is_default: true })} disabled={busy}>Set default</button>}
                    <button className="btn-ghost" onClick={() => remove(l.code)} disabled={busy || CORE.has(l.code)} title={CORE.has(l.code) ? 'Core language — cannot be deleted' : 'Delete language'}>{CORE.has(l.code) ? 'Core — locked' : 'Delete'}</button>
                  </span>
                </li>
              ))}
            </ul>
            <p className="mt-3 text-xs text-gray-500">Core languages (en, te, hi) can never be deleted. The default language cannot be disabled or deleted — set another language as default first.</p>
          </section>
        </>
      )}
    </AdminShell>
  );
}
