'use client';
import { useEffect, useMemo, useState } from 'react';
import { fetchCaptionLanguages, fetchTranscriptionLanguages, type CaptionLanguage } from '@/lib/api';

/** Language selector — searchable dropdown showing the native
 *  name first (తెలుగు, हिन्दी, தமிழ் …), so creators pick by script,
 *  not by English name.
 *
 *  Two sources (same search/grouping behaviour, different lists):
 *  - "caption" (default): only admin-enabled caption languages.
 *  - "transcription": all 100 languages transcription can be forced
 *    to (GET /api/transcription/languages). Rows for languages with
 *    no burned-in caption font say so plainly, so forcing one is an
 *    informed choice — transcription + transcript still work. */
type PickerLanguage = {
  code: string; name: string; native_name: string; direction: 'ltr' | 'rtl';
  font_family: string; font_status?: string; is_default?: boolean;
};

const RTL_CODES = new Set(['ar', 'he', 'fa', 'ur', 'ps', 'sd', 'ku']);

export default function CaptionLanguageSelector({
  value,
  onChange,
  label = 'Caption language',
  source = 'caption',
}: {
  value: string;
  onChange: (code: string) => void;
  label?: string;
  source?: 'caption' | 'transcription';
}) {
  const [languages, setLanguages] = useState<PickerLanguage[]>([]);
  const [search, setSearch] = useState('');
  const [open, setOpen] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    (async () => {
      try {
        if (source === 'transcription') {
          const list = await fetchTranscriptionLanguages();
          setLanguages(list.map((l) => ({
            code: l.code, name: l.name, native_name: l.native_name,
            direction: RTL_CODES.has(l.code) ? 'rtl' as const : 'ltr' as const,
            font_family: l.font_family, font_status: l.font_status,
          })));
        } else {
          const list: CaptionLanguage[] = await fetchCaptionLanguages();
          setLanguages(list.map((l) => ({
            code: l.code, name: l.name, native_name: l.native_name,
            direction: l.direction, font_family: l.font_family,
            is_default: l.is_default,
          })));
        }
      }
      catch (e) { setError(e instanceof Error ? e.message : 'Could not load languages.'); }
    })();
  }, [source]);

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
        placeholder="Search languages — try Hindi, Tamil, Bengali…"
        onChange={(e) => { setSearch(e.target.value); setOpen(true); }}
        onFocus={() => setOpen(true)}
        autoComplete="off"
      />
      {selected && (
        <p className="mt-2 text-sm text-[var(--ss-muted)]">
          Selected: <strong>{selected.native_name}</strong> ({selected.name}, {selected.code})
          {selected.font_status === 'unsupported'
            ? ' · No burned-in captions — the transcript is still available to download.'
            : <> · Font: {selected.font_family}</>}
          {selected.direction === 'rtl' ? ' · Right-to-left' : ''}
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
                <span className="text-xs text-[var(--ss-faint)]">{l.code}{l.is_default ? ' · default' : ''}{l.font_status === 'unsupported' ? ' · no burned-in captions' : ''}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {open && filtered.length === 0 && languages.length > 0 && (
        <p className="mt-2 text-sm text-[var(--ss-muted)]">
          {source === 'transcription'
            ? <>No transcription language matches “{search}”.</>
            : <>No enabled caption language matches “{search}”. An admin can add it at /handrika/captions/languages.</>}
        </p>
      )}
    </div>
  );
}
