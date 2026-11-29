'use client';
import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import {
  BrandKitError, brandFileObjectUrl, deleteLogo, updateLogoSettings, uploadLogo,
  type BrandLogo, type LogoCorner,
} from '@/lib/brandkit';

const CORNERS: { value: LogoCorner; label: string }[] = [
  { value: 'top-left', label: 'Top left' },
  { value: 'top-right', label: 'Top right' },
  { value: 'bottom-left', label: 'Bottom left' },
  { value: 'bottom-right', label: 'Bottom right' },
];

const MAX_BYTES = 2 * 1024 * 1024;

function cornerStyle(corner: LogoCorner): React.CSSProperties {
  const base: React.CSSProperties = { position: 'absolute' };
  if (corner.includes('top')) base.top = 10;
  else base.bottom = 10;
  if (corner.includes('left')) base.left = 10;
  else base.right = 10;
  return base;
}

/** Logo — upload (PNG/JPG/SVG, max 2 MB), preview with corner /
 *  size / opacity controls, delete. The user's logo is separate
 *  from the ShortSage watermark on Free — the note below says so. */
export default function BrandKitLogoUploader({
  logo,
  maxLogos,
  onLogoChange,
}: {
  logo: BrandLogo | null;
  maxLogos: number;
  onLogoChange: (logo: BrandLogo | null) => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [corner, setCorner] = useState<LogoCorner>(logo?.corner ?? 'bottom-right');
  const [size, setSize] = useState(logo?.size ?? 12);
  const [opacity, setOpacity] = useState(logo?.opacity ?? 100);
  /** The logo file needs the Bearer token, which an <img> tag cannot
   *  send — so fetch the bytes with the token and preview from a blob
   *  URL. Revoked when the logo changes or this unmounts. */
  const [imgSrc, setImgSrc] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    let objectUrl: string | null = null;
    setImgSrc(null);
    if (logo?.url) {
      brandFileObjectUrl(logo.url)
        .then((u) => { if (alive) { objectUrl = u; setImgSrc(u); } })
        .catch(() => { if (alive) setImgSrc(null); });
    }
    return () => { alive = false; if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [logo?.url]);

  const notAllowed = maxLogos === 0;

  async function handleFile(file: File | undefined) {
    if (!file) return;
    setError(''); setMessage('');
    if (!['image/png', 'image/jpeg', 'image/svg+xml'].includes(file.type) && !/\.(png|jpe?g|svg)$/i.test(file.name)) {
      setError('That file is not a picture. Upload a PNG, JPG or SVG file.');
      return;
    }
    if (file.size > MAX_BYTES) {
      setError('That logo is too big. Logos must be 2 MB or smaller.');
      return;
    }
    setBusy(true);
    try {
      const saved = await uploadLogo(file);
      onLogoChange(saved);
      setCorner(saved.corner); setSize(saved.size); setOpacity(saved.opacity);
      setMessage('Logo uploaded.');
    } catch (e) {
      if (e instanceof BrandKitError && e.status === 401) window.location.href = '/login';
      setError(e instanceof Error ? e.message : 'Could not upload the logo. Try again.');
    }
    setBusy(false);
  }

  async function saveSettings() {
    if (!logo) return;
    setError(''); setMessage('');
    setBusy(true);
    try {
      const saved = await updateLogoSettings({ corner, size, opacity });
      onLogoChange(saved);
      setMessage('Logo position saved.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save the logo position.');
    }
    setBusy(false);
  }

  async function handleDelete() {
    if (!logo) return;
    if (!window.confirm('Remove your logo? New clips will not show it.')) return;
    setError(''); setMessage('');
    setBusy(true);
    try {
      await deleteLogo();
      onLogoChange(null);
      setMessage('Logo removed.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not remove the logo.');
    }
    setBusy(false);
  }

  return (
    <div>
      <p className="mt-1 text-sm text-[var(--ss-muted)]">
        Your logo appears on every clip you render. It is separate from the ShortSage
        watermark on the Free plan — that watermark stays unless you upgrade.
      </p>

      {notAllowed && (
        <p role="status" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
          Your plan does not include a custom logo.{' '}
          <Link href="/dashboard/upgrade" className="font-semibold underline">Upgrade</Link>{' '}
          to add your own logo to every clip.
        </p>
      )}

      {!logo && !notAllowed && (
        <div className="mt-3">
          <input
            ref={inputRef}
            type="file"
            accept="image/png,image/jpeg,image/svg+xml,.png,.jpg,.jpeg,.svg"
            className="hidden"
            onChange={(e) => { void handleFile(e.target.files?.[0]); e.target.value = ''; }}
          />
          <button type="button" className="btn-brand justify-center" disabled={busy} onClick={() => inputRef.current?.click()}>
            {busy ? 'Uploading…' : 'Upload your logo'}
          </button>
          <p className="mt-2 text-xs text-[var(--ss-faint)]">PNG, JPG or SVG. Max 2 MB. A clear logo on a plain background works best.</p>
        </div>
      )}

      {logo && (
        <div className="mt-3 space-y-3">
          {/* Preview: dark 9:16-ish frame with the logo where it will sit. */}
          <div className="relative mx-auto aspect-[9/16] w-44 overflow-hidden rounded-lg bg-black">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={imgSrc ?? undefined}
              alt="Your logo, as it will look on a clip"
              style={{ ...cornerStyle(corner), width: `${size}%`, opacity: opacity / 100 }}
            />
            <p className="absolute inset-x-0 bottom-1 text-center text-[11px] text-white/60">Preview</p>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div>
              <label className="field-label" htmlFor="logo-corner">Corner</label>
              <select id="logo-corner" className="field" value={corner} onChange={(e) => setCorner(e.target.value as LogoCorner)}>
                {CORNERS.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
              </select>
            </div>
            <div>
              <label className="field-label" htmlFor="logo-size">Size: {size}% of clip width</label>
              <input id="logo-size" type="range" min={5} max={25} value={size} className="mt-3 w-full accent-[var(--ss-accent)]" onChange={(e) => setSize(Number(e.target.value))} />
            </div>
            <div>
              <label className="field-label" htmlFor="logo-opacity">See-through: {opacity}%</label>
              <input id="logo-opacity" type="range" min={20} max={100} value={opacity} className="mt-3 w-full accent-[var(--ss-accent)]" onChange={(e) => setOpacity(Number(e.target.value))} />
            </div>
          </div>

          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn-brand justify-center" disabled={busy} onClick={() => void saveSettings()}>
              Save logo position
            </button>
            <button type="button" className="btn-outline justify-center" disabled={busy} onClick={() => inputRef.current?.click()}>
              Replace logo
            </button>
            <button type="button" className="btn-outline justify-center" disabled={busy} onClick={() => void handleDelete()}>
              Remove logo
            </button>
            <input
              ref={inputRef}
              type="file"
              accept="image/png,image/jpeg,image/svg+xml,.png,.jpg,.jpeg,.svg"
              className="hidden"
              onChange={(e) => { void handleFile(e.target.files?.[0]); e.target.value = ''; }}
            />
          </div>
        </div>
      )}

      {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
    </div>
  );
}
