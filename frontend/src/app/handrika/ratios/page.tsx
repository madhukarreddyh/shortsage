'use client';
import AdminShell from '@/components/AdminShell';
import { useEffect, useState } from 'react';
import { adminFetchRatios, adminUpdateRatio, type VideoRatio } from '@/lib/api';

const PLANS = [
  { slug: 'starter', name: 'Starter (all plans)' },
  { slug: 'creator', name: 'Creator and above' },
  { slug: 'studio-pro', name: 'Studio Pro and above' },
  { slug: 'enterprise', name: 'Enterprise only' },
];

export default function AdminRatios() {
  const [ratios, setRatios] = useState<VideoRatio[] | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    setBusy(true); setError(''); setMessage('');
    try { setRatios(await adminFetchRatios()); setMessage('Loaded.'); }
    catch (e) { setError(e instanceof Error ? e.message : 'Could not load.'); setRatios(null); }
    setBusy(false);
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);


  async function patch(id: string, patchBody: Record<string, unknown>) {
    setBusy(true); setError(''); setMessage('');
    try { await adminUpdateRatio(id, patchBody); setMessage(`Updated ${id}.`); await load(); }
    catch (e) { setError(e instanceof Error ? e.message : 'Update failed.'); }
    setBusy(false);
  }

  return (
    <AdminShell active="ratios" title="Video ratios">
      <p className="mt-2 text-[var(--ss-muted)]">Users pick the frame their clips render in. The default is 9:16 (Shorts / Reels) on every plan. Wider ratios are plan-gated — 16:9 and 1:1 need Creator or above, 4:5 needs Studio Pro or above. Enable or disable a ratio, change which plan unlocks it, or move the default. The default ratio cannot be disabled — set another ratio as default first.</p>

      <div className="card mt-6 p-5">
        {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
        {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
      </div>

      {ratios && (
        <section className="card mt-6 p-5">
          <h2 className="section-title">Ratios ({ratios.length})</h2>
          <ul className="mt-3 space-y-2 text-sm">
            {ratios.map((r) => (
              <li key={r.id} className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-[var(--ss-raised)] px-3 py-2">
                <span>
                  <strong>{r.id}</strong> — {r.label} <span className="text-[var(--ss-faint)]">({r.width}×{r.height})</span>
                  {r.is_default ? ' · default' : ''}
                  <span className="text-[var(--ss-faint)]"> · unlocked by {r.min_plan_name} and above</span>
                  {!r.enabled ? ' · disabled' : ''}
                </span>
                <span className="flex flex-wrap items-center gap-2">
                  <select
                    className="input !w-auto !py-1 text-sm"
                    value={r.min_plan}
                    onChange={(e) => patch(r.id, { min_plan: e.target.value })}
                    disabled={busy}
                    aria-label={`Minimum plan for ${r.id}`}
                  >
                    {PLANS.map((p) => <option key={p.slug} value={p.slug}>{p.name}</option>)}
                  </select>
                  <button className="btn-ghost" onClick={() => patch(r.id, { enabled: !r.enabled })} disabled={busy || (r.is_default && r.enabled)} title={r.is_default ? 'The default ratio cannot be disabled' : ''}>
                    {r.enabled ? 'Disable' : 'Enable'}
                  </button>
                  {!r.is_default && <button className="btn-ghost" onClick={() => patch(r.id, { is_default: true })} disabled={busy}>Set default</button>}
                </span>
              </li>
            ))}
          </ul>
          <p className="mt-3 text-xs text-[var(--ss-faint)]">Disabling a ratio hides it from the picker and makes the server reject it (422). Changing the default changes what a clip renders when the user picks nothing.</p>
        </section>
      )}
    </AdminShell>
  );
}
