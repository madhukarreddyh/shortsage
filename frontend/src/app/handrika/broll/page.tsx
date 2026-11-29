'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  fetchBrollProviders, fetchBrollSettings, updateBrollSettings,
  type BrollProviders, type BrollSettings,
} from '@/lib/api';

/** Admin — stock B-roll (Phase 5). Provider status (configured
 *  true/false only — never the key), max slots + slot duration
 *  (editable), stock cache stats, and the licence summary. Pixabay
 *  is the lead provider; Pexels activates only when a key is
 *  configured — and Pexels has paused new API key requests, so the
 *  page says so honestly when it is not configured. */
export default function AdminBrollPage() {
  const [settings, setSettings] = useState<BrollSettings | null>(null);
  const [providers, setProviders] = useState<BrollProviders | null>(null);
  const [maxSlots, setMaxSlots] = useState('');
  const [minSec, setMinSec] = useState('');
  const [maxSec, setMaxSec] = useState('');
  const [ttlHours, setTtlHours] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const [s, p] = await Promise.all([fetchBrollSettings(), fetchBrollProviders()]);
        if (!alive) return;
        setSettings(s);
        setProviders(p);
        setMaxSlots(String(s.max_slots));
        setMinSec(String(s.min_slot_sec));
        setMaxSec(String(s.max_slot_sec));
        setTtlHours(String(Math.round(s.cache_ttl_sec / 3600)));
      } catch (e) {
        if (alive) setError(e instanceof Error ? e.message : 'Could not load B-roll settings.');
      }
    })();
    return () => { alive = false; };
  }, []);

  async function save() {
    const slots = Number(maxSlots);
    const min = Number(minSec);
    const max = Number(maxSec);
    const ttl = Number(ttlHours);
    if (!Number.isInteger(slots) || slots < 1 || slots > 10) {
      setError('Max slots must be a whole number between 1 and 10.');
      return;
    }
    if (!(min >= 0.5 && min <= 10) || !(max >= 0.5 && max <= 10) || max < min) {
      setError('Slot duration must be between 0.5 and 10 seconds, and the maximum at least the minimum.');
      return;
    }
    if (!Number.isInteger(ttl) || ttl < 1 || ttl > 168) {
      setError('Cache TTL must be a whole number of hours between 1 and 168.');
      return;
    }
    setSaving(true); setMessage(''); setError('');
    try {
      const s = await updateBrollSettings({
        max_slots: slots, min_slot_sec: min, max_slot_sec: max, cache_ttl_sec: ttl * 3600,
      });
      setSettings(s);
      setMaxSlots(String(s.max_slots));
      setMinSec(String(s.min_slot_sec));
      setMaxSec(String(s.max_slot_sec));
      setTtlHours(String(Math.round(s.cache_ttl_sec / 3600)));
      setMessage(`B-roll settings saved — up to ${s.max_slots} moments per clip, ${s.min_slot_sec}–${s.max_slot_sec}s each.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save the B-roll settings.');
    }
    setSaving(false);
  }

  const pixabay = providers?.providers.pixabay;
  const pexels = providers?.providers.pexels;
  const cache = providers?.cache;

  return (
    <AdminShell active="broll" title="Stock B-roll" description="Stock-video inserts over rendered clips — providers, moment settings, cache and licence.">
      <p className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
        Stock B-roll is Studio Pro and above only, and off by default per clip — a user turns it on for a clip, the AI
        picks moments, and the user picks the stock video for each one. Inserts are short clips edited inside the
        user&apos;s own Short; the raw stock file is never sold or handed out.
      </p>
      {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <section className="mt-4 rounded-lg border border-[var(--ss-line)] bg-[var(--ss-surface)] p-4">
        <h2 className="text-base font-semibold">Stock providers</h2>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">
          Stock search and download happen server-side only — the API keys never reach the browser, and this page shows
          only whether each provider is configured, never the key itself.
        </p>
        <div className="mt-3 space-y-3">
          {pixabay && (
            <div className="rounded-lg border border-[var(--ss-line)] p-3">
              <p className="text-sm font-medium">
                Pixabay — {pixabay.configured ? 'configured ✓' : 'not configured'}
              </p>
              <p className="mt-1 text-xs text-[var(--ss-muted)]">{pixabay.licence}</p>
              <p className="mt-1 text-xs text-[var(--ss-muted)]">{pixabay.rate_limit}</p>
              {!pixabay.configured && <p className="mt-1 text-xs text-amber-300">{pixabay.key_note}</p>}
            </div>
          )}
          {pexels && (
            <div className="rounded-lg border border-[var(--ss-line)] p-3">
              <p className="text-sm font-medium">
                Pexels — {pexels.configured ? 'configured ✓' : 'not configured'}
              </p>
              <p className="mt-1 text-xs text-[var(--ss-muted)]">{pexels.licence}</p>
              <p className="mt-1 text-xs text-[var(--ss-muted)]">{pexels.rate_limit}</p>
              <p className="mt-1 text-xs text-amber-300">
                {pexels.configured
                  ? 'Pexels is active — Pixabay is still searched first, Pexels second.'
                  : 'Pexels has paused new API key requests, so Pixabay is used on its own until a Pexels key is configured.'}
              </p>
            </div>
          )}
          {!providers && <p className="text-sm text-[var(--ss-muted)]">Loading providers…</p>}
        </div>
      </section>

      <section className="mt-4 rounded-lg border border-[var(--ss-line)] bg-[var(--ss-surface)] p-4">
        <h2 className="text-base font-semibold">Moment settings</h2>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">
          How many B-roll moments the AI may suggest per clip, and how long each insert may be.
        </p>
        <div className="mt-3 flex flex-wrap items-end gap-2">
          <div>
            <label className="field-label" htmlFor="broll-max-slots">Max moments per clip</label>
            <input id="broll-max-slots" type="number" min={1} max={10} step={1} className="field w-32" value={maxSlots} onChange={(e) => setMaxSlots(e.target.value)} />
          </div>
          <div>
            <label className="field-label" htmlFor="broll-min-sec">Shortest insert (seconds)</label>
            <input id="broll-min-sec" type="number" min={0.5} max={10} step={0.5} className="field w-32" value={minSec} onChange={(e) => setMinSec(e.target.value)} />
          </div>
          <div>
            <label className="field-label" htmlFor="broll-max-sec">Longest insert (seconds)</label>
            <input id="broll-max-sec" type="number" min={0.5} max={10} step={0.5} className="field w-32" value={maxSec} onChange={(e) => setMaxSec(e.target.value)} />
          </div>
          <div>
            <label className="field-label" htmlFor="broll-ttl">Search cache (hours)</label>
            <input id="broll-ttl" type="number" min={1} max={168} step={1} className="field w-32" value={ttlHours} onChange={(e) => setTtlHours(e.target.value)} />
          </div>
          <button className="btn-brand justify-center" onClick={save} disabled={saving || !settings}>
            {saving ? 'Saving…' : 'Save B-roll settings'}
          </button>
        </div>
        <p className="mt-2 text-xs text-[var(--ss-faint)]">
          Stock searches are cached per keyword for the cache time above (default 24 hours — Pixabay&apos;s terms require
          search results to be cached for 24 hours).
        </p>
      </section>

      <section className="mt-4 rounded-lg border border-[var(--ss-line)] bg-[var(--ss-surface)] p-4">
        <h2 className="text-base font-semibold">Stock cache</h2>
        {cache ? (
          <p className="mt-1 text-sm text-[var(--ss-muted)]">
            {cache.keywords_cached} keyword(s) cached · {cache.files} downloaded stock file(s) ·{' '}
            {(cache.bytes / (1024 * 1024)).toFixed(1)} MB on disk · cache time {Math.round(cache.ttl_sec / 3600)} hour(s).
          </p>
        ) : (
          <p className="mt-1 text-sm text-[var(--ss-muted)]">Loading cache stats…</p>
        )}
      </section>

      <section className="mt-4 rounded-lg border border-[var(--ss-line)] bg-[var(--ss-surface)] p-4">
        <h2 className="text-base font-semibold">Licence summary</h2>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">
          Pixabay and Pexels both allow free commercial use with modification and no required attribution. Both forbid
          selling or redistributing clips unaltered, putting them on other stock platforms, using them as a trademark,
          and showing identifiable people in a bad light or implying endorsement. Pexels videos have no audio. Every
          clip used stores its source, author and URL, and the clip editor shows the credit
          (“Video by {'{author}'} on Pixabay/Pexels”) — appreciated by both providers, and required by Pexels&apos;
          API guidelines for API apps.
        </p>
      </section>
    </AdminShell>
  );
}
