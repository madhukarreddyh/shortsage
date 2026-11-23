'use client';
import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import { ApiError, deleteMyWatermark, fetchMyWatermark, fetchMyWatermarkLogoUrl, setMyWatermarkEnabled, uploadMyWatermark, type UserWatermarkStatus } from '@/lib/api';

/** Your watermark — a paid user uploads THEIR OWN logo, and it
 *  REPLACES the ShortSage mark on their clips (one mark only).
 *  Free users keep the ShortSage watermark forced ON.
 *  `initialStatus` / `initialLogoUrl` are for preview renders only
 *  (real server data passed in); the live page passes neither and
 *  the section loads its own data after mount. */
export default function UserWatermarkSection({
  initialStatus = null,
  initialLogoUrl = '',
}: {
  initialStatus?: UserWatermarkStatus | null;
  initialLogoUrl?: string;
}) {
  const router = useRouter();
  const [wm, setWm] = useState<UserWatermarkStatus | null>(initialStatus);
  const [wmError, setWmError] = useState('');
  const [wmMessage, setWmMessage] = useState('');
  const [wmBusy, setWmBusy] = useState(false);
  const [wmLogoUrl, setWmLogoUrl] = useState(initialLogoUrl);
  const [wmPicked, setWmPicked] = useState('');
  const wmFileRef = useRef<HTMLInputElement | null>(null);

  function toLogin() {
    router.push('/login?next=/dashboard/settings');
  }

  async function loadWatermark() {
    try {
      const s = await fetchMyWatermark();
      setWm(s);
      if (s.has_logo) {
        try {
          const url = await fetchMyWatermarkLogoUrl();
          setWmLogoUrl((old) => { if (old) URL.revokeObjectURL(old); return url; });
        } catch {
          // Preview unavailable — the status above still shows.
        }
      } else {
        setWmLogoUrl((old) => { if (old) URL.revokeObjectURL(old); return ''; });
      }
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { toLogin(); return; }
      setWmError(e instanceof Error ? e.message : 'Could not load your watermark.');
    }
  }

  useEffect(() => {
    if (initialStatus) return;
    loadWatermark();
    /* eslint-disable-next-line react-hooks/exhaustive-deps */
  }, []);

  async function uploadWatermark(file: File) {
    // Client-side checks are a convenience only — the server is the
    // authority (PNG/JPG, max 2 MB, paid plan).
    if (!['image/png', 'image/jpeg', 'image/jpg'].includes(file.type.toLowerCase())) {
      setWmError('Upload a PNG or JPG image.'); return;
    }
    if (file.size > 2 * 1024 * 1024) { setWmError('Logo is too big — max 2 MB.'); return; }
    setWmBusy(true); setWmError(''); setWmMessage('');
    try {
      const s = await uploadMyWatermark(file);
      setWm(s);
      // The file is saved now — clear the "Picked:" label.
      setWmPicked('');
      setWmMessage('Your watermark logo is saved. It will appear on your new clips.');
      await loadWatermark();
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { toLogin(); return; }
      setWmError(e instanceof Error ? e.message : 'Could not upload your logo.');
    }
    setWmBusy(false);
  }

  async function toggleWatermark(enabled: boolean) {
    setWmBusy(true); setWmError(''); setWmMessage('');
    try {
      const s = await setMyWatermarkEnabled(enabled);
      setWm(s);
      setWmMessage(enabled
        ? 'Your watermark is on — your logo will appear on your new clips.'
        : 'Your watermark is off — your clips will use the plan watermark instead.');
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { toLogin(); return; }
      setWmError(e instanceof Error ? e.message : 'Could not change your watermark.');
    }
    setWmBusy(false);
  }

  async function removeWatermark() {
    setWmBusy(true); setWmError(''); setWmMessage('');
    try {
      const s = await deleteMyWatermark();
      setWm(s);
      setWmLogoUrl((old) => { if (old) URL.revokeObjectURL(old); return ''; });
      setWmMessage('Your watermark logo is removed.');
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { toLogin(); return; }
      setWmError(e instanceof Error ? e.message : 'Could not remove your logo.');
    }
    setWmBusy(false);
  }

  return (
    <div className="surface mt-6 p-5">
      <h2 className="section-title">Your watermark</h2>
      <p className="mt-2 text-sm text-[var(--ss-muted)]">
        Your own logo on your clips. It replaces the ShortSage watermark — one mark only, moving corner to corner.
        PNG or JPG, max 2 MB. The background is removed automatically, so your logo never shows a white box.
      </p>
      {wmError && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{wmError}</p>}
      {wmMessage && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{wmMessage}</p>}
      {!wm && <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading…</p>}
      {wm && !wm.can_upload && (
        <p role="status" className="mt-4 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
          Your {wm.plan_name} plan includes the ShortSage watermark. <Link href="/dashboard/upgrade" className="font-semibold text-brand">Upgrade to a paid plan</Link> to add your own watermark.
        </p>
      )}
      {wm && wm.can_upload && (
        <>
          {wm.has_logo && wmLogoUrl && (
            <div className="mt-4 flex items-center gap-4">
              <img src={wmLogoUrl} alt="Your watermark logo" className="h-16 w-16 rounded-lg border border-[var(--ss-line)] bg-[var(--ss-raised)] object-contain p-1" />
              <div>
                <p className="text-sm font-semibold">{wm.active ? 'Your watermark is on' : 'Your watermark is off'}</p>
                <p className="text-xs text-[var(--ss-faint)]">{wm.active ? 'Your logo will be burned into your new clips.' : 'Turn it on below to use your logo on new clips.'}</p>
              </div>
            </div>
          )}
          {wm.has_logo && !wmLogoUrl && <p className="mt-4 text-sm text-[var(--ss-muted)]">Logo saved{wm.active ? ' and on' : ' but off'}.</p>}
          {!wm.has_logo && <p className="mt-4 text-sm text-[var(--ss-muted)]">No logo uploaded yet.</p>}
          <div className="mt-4 flex flex-wrap items-center gap-2">
            <label className="btn-outline cursor-pointer">
              {wm.has_logo ? 'Replace logo' : 'Upload logo'}
              <input ref={wmFileRef} type="file" accept="image/png,image/jpeg" className="hidden" onChange={(e) => { const f = e.target.files?.[0]; if (f) { setWmPicked(f.name); uploadWatermark(f); } e.target.value = ''; }} />
            </label>
            {wm.has_logo && (
              <button className="btn-outline" onClick={removeWatermark} disabled={wmBusy}>Remove logo</button>
            )}
          </div>
          {wmPicked && <p className="mt-2 text-xs text-[var(--ss-faint)]">Picked: {wmPicked}</p>}
          {wm.has_logo && (
            <label className="mt-4 flex cursor-pointer items-center gap-2 text-sm">
              <input type="checkbox" checked={wm.active} disabled={wmBusy} onChange={(e) => toggleWatermark(e.target.checked)} />
              Show my watermark on my clips
            </label>
          )}
        </>
      )}
    </div>
  );
}
