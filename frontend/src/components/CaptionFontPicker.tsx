'use client';
import { useEffect, useMemo, useState } from 'react';
import {
  adminSetLanguageFont, captionFontUrl, fetchLanguageFonts,
  type CaptionLanguage, type CaptionLanguageFont,
} from '@/lib/api';

/**
 * Caption font picker — lists every font the server offers for one
 * caption language, Recommended first, with a live preview of the
 * language's sample sentence rendered in each font (loaded via
 * @font-face from GET /api/captions/fonts/{file}, so the preview is
 * the real font, never a fallback).
 *
 * There is NO per-clip font slot: the renderer always burns captions
 * in with the language's font. So in `admin` mode picking a font sets
 * the language default (POST /api/admin/.../font) and the next
 * re-render uses it. In `preview` mode (non-admin) picking only
 * changes the on-screen preview — it never claims to change a render.
 */
export default function CaptionFontPicker({
  code,
  currentFontFile,
  mode,
  onFontChanged,
  onPreviewFont,
}: {
  code: string;
  currentFontFile?: string | null;
  mode: 'admin' | 'preview';
  onFontChanged?: (lang: CaptionLanguage) => void;
  /** Called with the picked font (family + file) so the host page can
   *  apply it to its own live preview text. */
  onPreviewFont?: (font: CaptionLanguageFont | null) => void;
}) {
  const [fonts, setFonts] = useState<CaptionLanguageFont[] | null>(null);
  const [sample, setSample] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [selected, setSelected] = useState<string | null>(currentFontFile ?? null);

  useEffect(() => {
    setSelected(currentFontFile ?? null);
  }, [currentFontFile]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      setFonts(null); setSample(''); setError(''); setMessage('');
      try {
        const res = await fetchLanguageFonts(code);
        if (cancelled) return;
        setSample(res.sample);
        // Recommended first; keep the server order inside each group.
        setFonts([...res.fonts].sort((a, b) => Number(b.recommended) - Number(a.recommended)));
        if (!currentFontFile) {
          const rec = res.fonts.find((f) => f.recommended);
          if (rec) setSelected(rec.file);
        }
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : 'Could not load fonts.');
      }
    })();
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [code]);

  // Inject one @font-face per listed font so each preview renders in
  // that exact font. Family names are namespaced per file so two
  // languages never collide.
  useEffect(() => {
    if (!fonts) return;
    const el = document.createElement('style');
    el.dataset.captionFonts = code;
    el.textContent = fonts.map((f) => `@font-face { font-family: '${previewFamily(f.file)}'; font-weight: ${f.weight}; font-style: normal; font-display: swap; src: url('${captionFontUrl(f.file)}') format('truetype'); }`).join('\n');
    document.head.appendChild(el);
    return () => { el.remove(); };
  }, [fonts, code]);

  const current = useMemo(
    () => fonts?.find((f) => f.file === selected) ?? null,
    [fonts, selected],
  );

  async function pick(font: CaptionLanguageFont) {
    setSelected(font.file);
    onPreviewFont?.(font);
    if (mode === 'preview') {
      setMessage('Preview only — only an admin can change the caption font, so this does not change any render.');
      return;
    }
    setBusy(true); setError(''); setMessage('');
    try {
      const updated = await adminSetLanguageFont(code, font.file);
      setMessage(`Font saved — ${updated.native_name} captions will now render with ${font.family}. Re-render a clip to burn it in.`);
      onFontChanged?.(updated);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save the font.');
    }
    setBusy(false);
  }

  if (error) {
    return (
      <div className="rounded-lg border border-[var(--ss-line)] p-3">
        <p className="text-sm font-medium">Caption font</p>
        <p role="alert" className="mt-2 text-sm text-red-300">{error}</p>
        <p className="mt-1 text-xs text-[var(--ss-faint)]">The font list comes from the server — if the font API is not live yet, no fonts can be shown.</p>
      </div>
    );
  }
  if (!fonts) {
    return (
      <div className="rounded-lg border border-[var(--ss-line)] p-3">
        <p className="text-sm font-medium">Caption font</p>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">Loading fonts…</p>
      </div>
    );
  }
  if (fonts.length === 0) {
    return (
      <div className="rounded-lg border border-[var(--ss-line)] p-3">
        <p className="text-sm font-medium">Caption font</p>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">No fonts are available for this language yet.</p>
      </div>
    );
  }

  return (
    <div className="rounded-lg border border-[var(--ss-line)] p-3">
      <p className="text-sm font-medium">Caption font</p>
      <p className="mt-1 text-xs text-[var(--ss-muted)]">
        {mode === 'admin'
          ? 'Pick the font every caption in this language renders with. The next re-render burns it in.'
          : 'Preview how each font looks. Only an admin can change the caption font — picking here previews it and does not change any render.'}
      </p>
      <ul className="mt-3 space-y-2">
        {fonts.map((f) => {
          const isSelected = f.file === selected;
          const isCurrent = currentFontFile != null && f.file === currentFontFile;
          return (
            <li key={f.file}>
              <button
                type="button"
                onClick={() => pick(f)}
                disabled={busy}
                aria-pressed={isSelected}
                className={`w-full rounded-lg border p-3 text-left ${isSelected ? 'border-[var(--ss-accent)] bg-[var(--ss-accent-soft)]' : 'border-[var(--ss-line)] bg-[var(--ss-raised)] hover:border-[var(--ss-line-strong)]'}`}
              >
                <span className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-semibold">{f.family}</span>
                  <span className="text-xs text-[var(--ss-faint)]">Weight {f.weight} · {f.file}</span>
                  {f.recommended && (
                    <span className="rounded-full bg-[var(--ss-accent)] px-2 py-0.5 text-[11px] font-bold text-black">Recommended</span>
                  )}
                  {isCurrent && (
                    <span className="rounded-full border border-[var(--ss-ok)] px-2 py-0.5 text-[11px] font-bold text-[var(--ss-ok)]">Current</span>
                  )}
                  {isSelected && (
                    <span className="rounded-full border border-[var(--ss-accent)] px-2 py-0.5 text-[11px] font-bold text-[var(--ss-accent-text)]">Selected</span>
                  )}
                </span>
                <span
                  className="mt-2 block text-xl leading-snug"
                  style={{ fontFamily: `'${previewFamily(f.file)}', sans-serif` }}
                  lang={code}
                >
                  {sample || f.family}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
      {current && (
        <p className="mt-2 text-xs text-[var(--ss-muted)]">
          Selected: {current.family} ({current.file}){mode === 'admin' ? ' — this is the font future renders will use.' : ' — preview only.'}
        </p>
      )}
      {message && <p role="status" className="mt-2 rounded-lg border border-green-500/40 bg-green-500/10 p-2 text-xs text-green-300">{message}</p>}
      {busy && <p className="mt-2 text-xs text-[var(--ss-muted)]">Saving font…</p>}
    </div>
  );
}

function previewFamily(file: string): string {
  return `SSFontPreview-${file.replace(/[^A-Za-z0-9]/g, '')}`;
}

/** The @font-face family the picker registers for a font file, so a
 *  host page can apply the picked font to its own live preview. */
export function captionPreviewFontFamily(file: string): string {
  return previewFamily(file);
}
