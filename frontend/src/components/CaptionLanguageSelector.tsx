'use client';
import { useEffect, useMemo, useState } from 'react';
import { fetchCaptionLanguages, type CaptionLanguage } from '@/lib/api';

/** Caption language selector — searchable dropdown showing the native
 *  name first (తెలుగు, हिन्दी, தமிழ் …), so creators pick by script,
 *  not by English name. Only admin-enabled languages are listed. */
export default function CaptionLanguageSelector({
  value,
  onChange,
  label = 'Caption language',
}: {
  value: string;
  onChange: (code: string) => void;
  label?: string;
}) {
  const [languages, setLanguages] = useState<CaptionLanguage[]>([]);
  const [search, setSearch] = useState('');
  const [open, setOpen] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    (async () => {
      try { setLanguages(await fetchCaptionLanguages()); }
      catch (e) { setError(e instanceof Error ? e.message : 'Could not load caption languages.'); }
    })();
  }, []);

  const selected = languages.find((l) => l.code === value) ?? null;
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return languages;
    return languages.filter((l) =>
      l.name.toLowerCase().includes(q) || l.native_name.toLowerCase().includes(q) || l.code.toLowerCase().includes(q));
  }, [languages, search]);

  return (
    <div>
      <label className="field-label" htmlFor="caption-lang-search">{label}</label>
      <input
        id="caption-lang-search"
        className="field"
        value={search}
        placeholder="Search languages — try Telugu, हिन्दी, தமிழ்…"
        onChange={(e) => { setSearch(e.target.value); setOpen(true); }}
        onFocus={() => setOpen(true)}
        autoComplete="off"
      />
      {selected && (
        <p className="mt-2 text-sm text-[var(--ss-muted)]">
          Selected: <strong>{selected.native_name}</strong> ({selected.name}, {selected.code})
          {' · '}Font: {selected.font_family}{selected.direction === 'rtl' ? ' · Right-to-left' : ''}
        </p>
      )}
      {error && <p role="alert" className="mt-2 text-sm text-red-300">{error}</p>}
      {open && filtered.length > 0 && (
        <ul className="mt-2 max-h-64 overflow-y-auto rounded-xl border border-[var(--ss-line)] bg-[var(--ss-surface)] p-1">
          {filtered.map((l) => (
            <li key={l.code}>
              <button
                type="button"
                className="flex w-full items-center justify-between gap-2 rounded-lg px-3 py-2 text-left text-sm hover:bg-[var(--ss-raised)]"
                onClick={() => { onChange(l.code); setSearch(''); setOpen(false); }}
              >
                <span><span className="font-semibold">{l.native_name}</span> <span className="text-[var(--ss-muted)]">— {l.name}</span></span>
                <span className="text-xs text-[var(--ss-faint)]">{l.code}{l.is_default ? ' · default' : ''}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {open && filtered.length === 0 && languages.length > 0 && (
        <p className="mt-2 text-sm text-[var(--ss-muted)]">No enabled caption language matches “{search}”. An admin can add it at /handrika/captions/languages.</p>
      )}
    </div>
  );
}
