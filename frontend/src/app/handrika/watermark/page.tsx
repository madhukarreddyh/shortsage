'use client';
import AdminShell from '@/components/AdminShell';
import { useState } from 'react';
import { adminFetchWatermark, adminUpdateWatermark, type WatermarkSettings } from '@/lib/api';

export default function AdminWatermark() {
  const [token, setToken] = useState('');
  const [settings, setSettings] = useState<WatermarkSettings | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function load(tok: string) {
    setBusy(true); setError(''); setMessage('');
    try { setSettings(await adminFetchWatermark(tok)); setMessage('Loaded.'); }
    catch (e) { setError(e instanceof Error ? e.message : 'Could not load.'); setSettings(null); }
    setBusy(false);
  }

  async function patch(patch: Record<string, unknown>) {
    if (!settings) return;
    setBusy(true); setError(''); setMessage('');
    try { setSettings(await adminUpdateWatermark(token.trim(), patch)); setMessage('Saved.'); }
    catch (e) { setError(e instanceof Error ? e.message : 'Save failed.'); }
    setBusy(false);
  }

  return (
    <AdminShell active="watermark" title="Watermark">
      <p className="mt-2 text-gray-400">The watermark is burned into the video pixels at render time — never a player overlay. Text and logo are separate switches: turn either off without touching the other. The text is bold (Gemini style) and moves — it jumps to a different corner every 2 seconds with a slight drift, so no fixed crop or blur box can cover it. The logo stays fixed bottom-right, and two faint copies of the text scroll diagonally across the frame. Every clip also gets an invisible forensic code, so it can be traced to the account even if the visible marks are attacked. No watermark is 100% unremovable — but this makes removal impractical without visibly damaging the video.</p>
      <p className="mt-2 text-sm text-gray-400">Watermark is forced ON for Starter (Free) and Creator (₹299 / $4.99), and OFF for Studio Pro and Enterprise. Toggle it per plan in <a href="/handrika/plans" className="text-violet-300 underline">Plans</a> — a user can never turn their own watermark off.</p>

      <div className="card mt-6 p-5">
        <label className="label" htmlFor="admin-token">Admin token</label>
        <div className="flex flex-col gap-3 sm:flex-row">
          <input id="admin-token" type="password" className="input flex-1" value={token} onChange={(e) => setToken(e.target.value)} placeholder="ADMIN_TOKEN from backend .env" autoComplete="off" />
          <button className="btn-primary justify-center" onClick={() => load(token.trim())} disabled={busy}>{busy ? 'Loading…' : 'Load'}</button>
        </div>
        {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
        {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
      </div>

      {settings && (
        <>
          <section className="card mt-6 p-5">
            <h2 className="text-xl font-bold">Text watermark</h2>
            <div className="mt-4 flex flex-wrap items-center gap-3">
              <button className="btn-primary" onClick={() => patch({ text_enabled: !settings.text_enabled })} disabled={busy}>{settings.text_enabled ? 'Text watermark: ON — turn off' : 'Text watermark: OFF — turn on'}</button>
              <span className="text-sm text-gray-400">Bold, Gemini style, moves corners every {settings.move_interval_sec}s{settings.tile_enabled ? ', plus two faint diagonal repeats across the frame' : ''}.</span>
            </div>
            <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
              <div><label className="label" htmlFor="wm-text">Watermark text</label><input id="wm-text" className="input" value={settings.text} onChange={(e) => patch({ text: e.target.value || 'ShortSage' })} disabled={!settings.text_enabled} /></div>
              <div><label className="label" htmlFor="wm-color">Text colour</label><input id="wm-color" className="input" value={settings.text_color} onChange={(e) => patch({ text_color: e.target.value || 'white' })} disabled={!settings.text_enabled} placeholder="white" /></div>
              <div><label className="label" htmlFor="wm-size">Font size (px at 1080p height)</label><input id="wm-size" type="number" min={12} max={96} className="input" value={settings.font_size} onChange={(e) => patch({ font_size: Number(e.target.value) })} disabled={!settings.text_enabled} /></div>
              <div><label className="label" htmlFor="wm-opacity">Opacity (0.3 – 0.8)</label><input id="wm-opacity" type="number" step={0.05} min={0.3} max={0.8} className="input" value={settings.opacity} onChange={(e) => patch({ opacity: Number(e.target.value) })} disabled={!settings.text_enabled} /></div>
              <div><label className="label" htmlFor="wm-move">Jump to next corner every (seconds, 2–30)</label><input id="wm-move" type="number" min={2} max={30} className="input" value={settings.move_interval_sec} onChange={(e) => patch({ move_interval_sec: Number(e.target.value) })} disabled={!settings.text_enabled || !settings.move_enabled} /></div>
            </div>
            <div className="mt-4 flex flex-wrap gap-3">
              <button className="btn-ghost" onClick={() => patch({ move_enabled: !settings.move_enabled })} disabled={busy || !settings.text_enabled}>{settings.move_enabled ? 'Moving corners: ON' : 'Moving corners: OFF'}</button>
              <button className="btn-ghost" onClick={() => patch({ tile_enabled: !settings.tile_enabled })} disabled={busy || !settings.text_enabled}>{settings.tile_enabled ? 'Faint diagonal repeats: ON' : 'Faint diagonal repeats: OFF'}</button>
            </div>
          </section>

          <section className="card mt-6 p-5">
            <h2 className="text-xl font-bold">Logo watermark</h2>
            <div className="mt-4 flex flex-wrap items-center gap-3">
              <button className="btn-primary" onClick={() => patch({ logo_enabled: !settings.logo_enabled })} disabled={busy}>{settings.logo_enabled ? 'Logo watermark: ON — turn off' : 'Logo watermark: OFF — turn on'}</button>
              <span className="text-sm text-gray-400">Sits just above the text, in the same bottom-right cluster.</span>
            </div>
            <div className="mt-4 grid gap-4 sm:grid-cols-2">
              <div><label className="label" htmlFor="wm-logo-url">Logo URL (R2 upload lands in Phase 2 — paste a URL for now)</label><input id="wm-logo-url" className="input" value={settings.logo_url} onChange={(e) => patch({ logo_url: e.target.value })} disabled={!settings.logo_enabled} placeholder="https://…/logo.png" /></div>
              <div><label className="label" htmlFor="wm-logo-key">Logo R2 key (optional)</label><input id="wm-logo-key" className="input" value={settings.logo_key} onChange={(e) => patch({ logo_key: e.target.value })} disabled={!settings.logo_enabled} placeholder="branding/logo.png" /></div>
            </div>
            <p className="mt-3 text-xs text-gray-500">Logos are auto-converted to transparent PNG before they touch a video — a JPG or PNG with a white or solid-colour background loses that background, so only the logo shows, never a white box. If the background is not a solid colour and cannot be removed, the logo is skipped and you will be told — never a white box on the video. If no logo URL or key is set, the logo layer is skipped — a missing logo never breaks a render. The text watermark still applies.</p>
          </section>

          <section className="card mt-6 p-5">
            <h2 className="text-xl font-bold">Live preview</h2>
            <p className="mt-2 text-sm text-gray-400">This is how the text mark looks (same text, colour and opacity as the render setting):</p>
            <div className="relative mt-4 h-40 overflow-hidden rounded-xl bg-gradient-to-br from-violet-900/60 via-[#1c1c2e] to-blue-900/60">
              <span className="absolute bottom-2 right-3 rounded px-2 py-1 text-sm font-bold [text-shadow:2px_2px_2px_rgba(0,0,0,0.6)]" style={{ color: settings.text_color, opacity: settings.text_enabled ? settings.opacity : 0.15 }}>{settings.text}</span>
              <span className="absolute bottom-10 right-3 rounded bg-white/10 px-2 py-1 text-xs font-bold" style={{ opacity: settings.logo_enabled ? 0.9 : 0.15 }}>LOGO</span>
              <span className="absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 whitespace-nowrap text-xs" style={{ color: settings.text_color, opacity: settings.tile_enabled && settings.text_enabled ? settings.tile_opacity : 0 }}>{settings.text} • {settings.text} • {settings.text}</span>
              <span className="absolute bottom-2 left-3 text-xs text-gray-500">Preview only — the real mark is burned into the video at render time.</span>
            </div>
          </section>
        </>
      )}
    </AdminShell>
  );
}
