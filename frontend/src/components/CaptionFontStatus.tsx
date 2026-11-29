'use client';
import { useEffect, useState } from 'react';
import { fetchCaptionFontStatus } from '@/lib/api';

/** Caption font status — what the user sees for burned-in captions.
 *
 *  Driven only by the backend resolver, never by a hardcoded
 *  language list in the frontend:
 *  - Pass a clip's `status` / `note` / `fallback` (from the clip
 *    record) to show what the render actually did.
 *  - Pass a `code` to show the status for a language picked but not
 *    rendered yet (GET /api/captions/font-status).
 *  When a language gets a font later, the same display shows it as
 *  native with no frontend change. Shows nothing when the status is
 *  missing (older clips without the fields), unknown, or the lookup
 *  fails — never a wrong status. */
export default function CaptionFontStatus({
  status,
  note,
  fallback,
  fontFamily,
  code,
  className,
}: {
  status?: string | null;
  note?: string | null;
  fallback?: string | null;
  fontFamily?: string | null;
  code?: string | null;
  className?: string;
}) {
  const [lookedUp, setLookedUp] = useState<{ status: string; message: string; font_family: string } | null>(null);

  useEffect(() => {
    if (!code || status) { setLookedUp(null); return; }
    let alive = true;
    setLookedUp(null);
    fetchCaptionFontStatus(code)
      .then((r) => { if (alive) setLookedUp({ status: r.status, message: r.message, font_family: r.font_family }); })
      .catch(() => { /* lookup failed: show nothing, never a wrong status */ });
    return () => { alive = false; };
  }, [code, status]);

  const effectiveStatus = status ?? lookedUp?.status ?? null;
  if (!effectiveStatus) return null;

  if (effectiveStatus === 'native') {
    const family = fontFamily ?? lookedUp?.font_family ?? '';
    return (
      <span className={`block text-xs text-[var(--ss-muted)] ${className ?? ''}`}>
        Captions burn into the video{family ? ` with the ${family} font` : ''}.
      </span>
    );
  }
  if (effectiveStatus === 'script') {
    const text = note ?? lookedUp?.message ?? '';
    if (!text) return null;
    return (
      <span className={`block text-xs text-[var(--ss-muted)] ${className ?? ''}`}>{text}</span>
    );
  }
  if (effectiveStatus === 'unsupported') {
    const text = fallback ?? note ?? lookedUp?.message ?? '';
    if (!text) return null;
    return (
      <span className={`block text-xs text-amber-200 ${className ?? ''}`}>{text}</span>
    );
  }
  return null;
}
