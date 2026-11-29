'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { useParams } from 'next/navigation';
import { fetchPublicShare, type PublicShareView } from '@/lib/api';

/** Public share view (§7.1) — NO auth required, no dashboard
 *  navigation, no edit controls, no upload. The project name and
 *  rendered clip players come from GET /api/share/{token}. The
 *  source video is never included. Unknown / expired / revoked
 *  tokens all answer the same 404. */
export default function SharePage() {
  const params = useParams();
  const token = String(params.token ?? '');
  const [view, setView] = useState<PublicShareView | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    if (!token) { setError('This share link is not available.'); setLoading(false); return; }
    let alive = true;
    fetchPublicShare(token)
      .then((v) => { if (alive) setView(v); })
      .catch((err: unknown) => { if (alive) setError(err instanceof Error ? err.message : 'This share link is not available.'); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
    /* eslint-disable-next-line react-hooks/exhaustive-deps */
  }, [token]);

  return (
    <div className="mx-auto max-w-3xl px-4 py-8">
      <p className="text-sm font-semibold text-[var(--ss-muted)]">ShortSage</p>
      {loading && <p className="mt-6 text-sm text-[var(--ss-muted)]">Loading…</p>}
      {!loading && error && (
        <div className="card mt-6 p-5">
          <h1 className="text-xl font-bold">Share link not available</h1>
          <p role="alert" className="mt-2 text-sm text-[var(--ss-muted)]">{error}</p>
          <p className="mt-2 text-sm text-[var(--ss-muted)]">The link may have expired or been revoked. Ask the person who shared it for a new link.</p>
        </div>
      )}
      {!loading && view && (
        <div>
          <h1 className="mt-2 text-2xl font-bold">{view.project.name}</h1>
          {view.clips.length === 0 && (
            <p className="mt-4 text-sm text-[var(--ss-muted)]">This project has no rendered clips to show yet.</p>
          )}
          <ul className="mt-6 space-y-6">
            {view.clips.map((clip) => (
              <li key={clip.id} className="card p-4">
                <p className="font-semibold">{clip.title ?? 'Clip'}</p>
                {clip.duration_sec !== null && clip.duration_sec !== undefined && (
                  <p className="mt-1 text-sm text-[var(--ss-muted)]">{Math.round(clip.duration_sec)} seconds</p>
                )}
                <video className="mt-3 w-full rounded-lg bg-black" controls preload="metadata" src={clip.video_url} />
                {clip.srt_url && (
                  <p className="mt-2 text-sm">
                    <a href={clip.srt_url} download className="font-semibold hover:underline">Download captions (SRT)</a>
                  </p>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
      <p className="mt-8 text-center text-sm text-[var(--ss-faint)]">
        Shared with ShortSage · <Link href="/" className="hover:underline">Make your own Shorts</Link>
      </p>
    </div>
  );
}
