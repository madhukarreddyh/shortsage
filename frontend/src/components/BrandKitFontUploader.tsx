'use client';
import { useRef, useState } from 'react';
import Link from 'next/link';
import { BrandKitError, deleteFont, uploadFont, type BrandFont } from '@/lib/brandkit';

const MAX_BYTES = 5 * 1024 * 1024;

/** Custom fonts — upload (TTF/OTF/WOFF2, max 5 MB), list with a
 *  glyph-coverage warning when the backend reports missing
 *  characters, delete. The rights notice is always shown next to
 *  the upload — never hidden behind a toggle. */
export default function BrandKitFontUploader({
  fonts,
  maxFonts,
  onFontsChange,
}: {
  fonts: BrandFont[];
  maxFonts: number;
  onFontsChange: (fonts: BrandFont[]) => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  const notAllowed = maxFonts === 0;
  const atLimit = !notAllowed && fonts.length >= maxFonts;

  async function handleFile(file: File | undefined) {
    if (!file) return;
    setError(''); setMessage('');
    if (!/\.(ttf|otf|woff2?)$/i.test(file.name)) {
      setError('That file is not a font. Upload a TTF, OTF or WOFF2 file.');
      return;
    }
    if (file.size > MAX_BYTES) {
      setError('That font is too big. Fonts must be 5 MB or smaller.');
      return;
    }
    setBusy(true);
    try {
      const saved = await uploadFont(file);
      onFontsChange([...fonts, saved]);
      setMessage(`Font “${saved.name}” added.`);
    } catch (e) {
      if (e instanceof BrandKitError && e.status === 401) window.location.href = '/login';
      setError(e instanceof Error ? e.message : 'Could not upload the font. Try again.');
    }
    setBusy(false);
  }

  async function handleDelete(font: BrandFont) {
    if (!window.confirm(`Remove the font “${font.name}”? Clips using it will fall back to the normal font.`)) return;
    setError(''); setMessage('');
    setBusy(true);
    try {
      await deleteFont(font.id);
      onFontsChange(fonts.filter((f) => f.id !== font.id));
      setMessage(`Font “${font.name}” removed.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not remove the font.');
    }
    setBusy(false);
  }

  return (
    <div>
      <p className="mt-1 text-sm text-[var(--ss-muted)]">
        Your fonts are used for captions on your clips. {fonts.length} of {maxFonts} font{maxFonts === 1 ? '' : 's'} used.
      </p>

      {notAllowed && (
        <p role="status" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
          Your plan does not include custom fonts.{' '}
          <Link href="/dashboard/upgrade" className="font-semibold underline">Upgrade</Link>{' '}
          to use your own fonts on captions.
        </p>
      )}

      {atLimit && (
        <p role="status" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
          You have used all {maxFonts} font{maxFonts === 1 ? '' : 's'} on your plan. Delete one to add another, or{' '}
          <Link href="/dashboard/upgrade" className="font-semibold underline">upgrade</Link>{' '}
          for more.
        </p>
      )}

      <div className="mt-3">
        <input
          ref={inputRef}
          type="file"
          accept=".ttf,.otf,.woff,.woff2"
          className="hidden"
          onChange={(e) => { void handleFile(e.target.files?.[0]); e.target.value = ''; }}
        />
        <button type="button" className="btn-brand justify-center" disabled={busy || notAllowed || atLimit} onClick={() => inputRef.current?.click()}>
          {busy ? 'Uploading…' : 'Upload a font'}
        </button>
        <p className="mt-2 text-xs text-[var(--ss-faint)]">TTF, OTF or WOFF2. Max 5 MB.</p>
        <p className="mt-1 text-sm font-medium">You must have the right to use this font.</p>
      </div>

      {fonts.length === 0 ? (
        <p className="mt-3 text-sm text-[var(--ss-muted)]">No custom fonts yet.</p>
      ) : (
        <ul className="mt-3 space-y-2">
          {fonts.map((font) => (
            <li key={font.id} className="rounded-lg border border-[var(--ss-line)] p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-base font-semibold" style={{ fontFamily: 'inherit' }}>{font.name}</p>
                <button type="button" className="btn-outline !px-2 !py-1 text-xs" disabled={busy} onClick={() => void handleDelete(font)}>
                  Remove
                </button>
              </div>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">Sample: The quick brown fox jumps over the lazy dog</p>
              {font.coverage_warnings.length > 0 && (
                <p role="alert" className="mt-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-2 text-sm text-amber-200">
                  This font cannot draw some letters: {font.coverage_warnings.join(', ')}. Captions with those letters will fall back to the normal font.
                </p>
              )}
            </li>
          ))}
        </ul>
      )}

      {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
    </div>
  );
}
