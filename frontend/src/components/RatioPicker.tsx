'use client';
import { useEffect, useState } from 'react';
import { fetchRatios, type VideoRatio } from '@/lib/api';

/** Built-in fallback so the picker still renders if the API is down —
 *  the server is the real gate; these are display-only defaults. */
const FALLBACK: VideoRatio[] = [
  { id: '9:16', aspect: '9:16', label: 'Shorts / Reels', width: 1080, height: 1920, is_default: true, enabled: true, min_plan: 'starter', plans_allowed: ['starter', 'creator', 'studio-pro', 'enterprise'], min_plan_name: 'Starter' },
  { id: '16:9', aspect: '16:9', label: 'YouTube', width: 1920, height: 1080, is_default: false, enabled: true, min_plan: 'creator', plans_allowed: ['creator', 'studio-pro', 'enterprise'], min_plan_name: 'Creator' },
  { id: '1:1', aspect: '1:1', label: 'Feed', width: 1080, height: 1080, is_default: false, enabled: true, min_plan: 'creator', plans_allowed: ['creator', 'studio-pro', 'enterprise'], min_plan_name: 'Creator' },
  { id: '4:5', aspect: '4:5', label: 'Feed portrait', width: 1080, height: 1350, is_default: false, enabled: true, min_plan: 'studio-pro', plans_allowed: ['studio-pro', 'enterprise'], min_plan_name: 'Studio Pro' },
];

function LockIcon() {
  return (
    <svg aria-hidden="true" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" className="inline-block">
      <rect x="4" y="11" width="16" height="10" rx="2" />
      <path d="M8 11V7a4 4 0 0 1 8 0v4" />
    </svg>
  );
}

/** Video ratio picker — visual boxes in the ratio's own shape, so the
 *  creator sees the frame they will get. 9:16 (Shorts / Reels) is the
 *  default on every plan; wider ratios are plan-gated and show a lock
 *  with the plan they need. Locked ratios cannot be picked here, and
 *  the server rejects them with a 422 anyway. */
export default function RatioPicker({
  value,
  onChange,
  planSlug = 'starter',
  label = 'Video ratio',
}: {
  value: string;
  onChange: (ratioId: string) => void;
  planSlug?: string;
  label?: string;
}) {
  const [ratios, setRatios] = useState<VideoRatio[]>(FALLBACK);
  const [error, setError] = useState('');

  useEffect(() => {
    (async () => {
      try { setRatios(await fetchRatios()); }
      catch (e) { setError(e instanceof Error ? e.message : 'Could not load ratios — showing defaults.'); }
    })();
  }, []);

  const selected = ratios.find((r) => r.id === value) ?? ratios.find((r) => r.is_default) ?? ratios[0];

  return (
    <div>
      <p className="field-label">{label}</p>
      <div className="mt-2 flex flex-wrap items-end gap-3" role="radiogroup" aria-label={label}>
        {ratios.map((r) => {
          const locked = !r.plans_allowed.includes(planSlug);
          const active = selected?.id === r.id;
          // Visual box: fixed height, width follows the ratio (capped).
          const boxH = 56;
          const boxW = Math.min(100, Math.round((boxH * r.width) / r.height));
          return (
            <button
              key={r.id}
              type="button"
              role="radio"
              aria-checked={active}
              disabled={locked}
              onClick={() => onChange(r.id)}
              title={locked ? `${r.id} needs the ${r.min_plan_name} plan or above` : `${r.label} — ${r.width}x${r.height}`}
              className={`flex flex-col items-center gap-1.5 rounded-xl border px-3 py-2 text-center transition ${
                active
                  ? 'border-brand bg-brand-soft'
                  : locked
                    ? 'cursor-not-allowed border-[var(--ss-line)] bg-[var(--ss-surface)] opacity-60'
                    : 'border-[var(--ss-line)] bg-[var(--ss-surface)] hover:border-[var(--ss-accent)]'
              }`}
            >
              <span
                aria-hidden="true"
                className={`rounded-sm border-2 ${active ? 'border-[var(--ss-accent)] bg-[var(--ss-accent-soft)]' : 'border-[var(--ss-faint)] bg-[var(--ss-raised)]'}`}
                style={{ width: boxW, height: boxH }}
              />
              <span className="text-sm font-semibold">{r.id}{r.is_default ? ' · default' : ''}</span>
              <span className="text-xs text-[var(--ss-muted)]">{r.label}</span>
              <span className="text-xs text-[var(--ss-faint)]">{r.width}×{r.height}</span>
              {locked && (
                <span className="flex items-center gap-1 text-xs font-semibold text-amber-300">
                  <LockIcon /> {r.min_plan_name}+
                </span>
              )}
            </button>
          );
        })}
      </div>
      {selected && (
        <p className="mt-2 text-sm text-[var(--ss-muted)]">
          Selected: <strong>{selected.id} {selected.label}</strong> ({selected.width}×{selected.height})
          {selected.is_default ? ' — the default Shorts / Reels ratio.' : ''}
        </p>
      )}
      {error && <p role="alert" className="mt-2 text-sm text-red-300">{error}</p>}
      <p className="mt-1 text-xs text-[var(--ss-faint)]">Clips render at the ratio you pick, never upscaled beyond your source video. Wider ratios need a higher plan — upgrade to unlock them.</p>
    </div>
  );
}
