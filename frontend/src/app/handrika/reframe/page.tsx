'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  fetchMediaBlob, fetchReframeAccuracy,
  type ReframeAccuracy, type ReframeAccuracyRow,
} from '@/lib/api';

/** Admin — smart reframe accuracy (Phase 4). One row per analysed
 *  clip: sample frames with the crop box drawn, frames checked /
 *  with a face, fallback + rate, analysis seconds, render seconds,
 *  mode. The sample stills are user-authenticated, so they load
 *  only when this browser also holds a signed-in user session —
 *  otherwise the page says so instead of showing broken images. */
export default function AdminReframePage() {
  const [data, setData] = useState<ReframeAccuracy | null>(null);
  const [error, setError] = useState('');
  const [frames, setFrames] = useState<Record<string, string>>({});
  const [framesNote, setFramesNote] = useState('');

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const d = await fetchReframeAccuracy();
        if (!alive) return;
        setData(d);
        // Sample frames: load each still through the signed-in
        // user's token (blob URL). Failures are collected, never
        // hidden — the note below says what to do about them.
        let failed = 0;
        let loaded = 0;
        const next: Record<string, string> = {};
        for (const row of d.rows) {
          for (const f of row.sample_frames) {
            const key = `${row.clip_id}@${f.t}`;
            try {
              next[key] = await fetchMediaBlob(f.preview_frame_url);
              loaded += 1;
            } catch { failed += 1; }
          }
        }
        if (!alive) return;
        setFrames(next);
        if (failed > 0 && loaded === 0) {
          setFramesNote('Sample frames need a signed-in user session in this browser — sign in as a user (any account that owns these clips) and reload this page.');
        } else if (failed > 0) {
          setFramesNote(`${failed} sample frame${failed === 1 ? '' : 's'} could not be loaded (that clip may belong to another account).`);
        }
      } catch (e) {
        if (alive) setError(e instanceof Error ? e.message : 'Could not load reframe accuracy.');
      }
    })();
    return () => { alive = false; };
  }, []);

  const s = data?.summary;
  const cards: { label: string; value: string }[] = s ? [
    { label: 'Clips analysed', value: String(s.analysed_clips) },
    { label: 'Fallback rate', value: `${(s.fallback_rate * 100).toFixed(1)}% (${s.fallback_clips} of ${s.analysed_clips} fell back to centre crop)` },
    { label: 'Two-person clips', value: String(s.two_person_clips) },
    { label: 'Avg analysis time', value: `${s.avg_analysis_seconds}s per clip` },
    { label: 'Avg per video minute', value: `${s.avg_seconds_per_video_minute}s` },
    { label: 'Total render seconds', value: `${s.total_render_seconds}s` },
  ] : [];

  return (
    <AdminShell active="reframe" title="Smart reframe accuracy" description="How well face tracking holds up on real clips — sample frames with the crop box, face-hit rate, fallbacks and timings.">
      {error && <p role="alert" className="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {!data && !error && <p className="text-sm text-[var(--ss-muted)]">Loading accuracy…</p>}
      {data && (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-3">
            {cards.map((c) => (
              <div key={c.label} className="surface p-4">
                <p className="text-xs text-[var(--ss-muted)]">{c.label}</p>
                <p className="mt-1 text-lg font-semibold">{c.value}</p>
              </div>
            ))}
          </div>
          {framesNote && <p role="status" className="mt-4 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">{framesNote}</p>}
          {data.rows.length === 0 ? (
            <p className="mt-6 text-sm text-[var(--ss-muted)]">No clips have been analysed for framing yet — run “Analyze framing” on a clip in the clip editor and it shows up here.</p>
          ) : (
            <div className="mt-6 space-y-4">
              {data.rows.map((row: ReframeAccuracyRow) => (
                <article key={row.clip_id} className="surface p-4">
                  <div className="flex flex-wrap items-baseline justify-between gap-2">
                    <h2 className="text-base font-semibold">{row.title ?? row.clip_id}</h2>
                    <span className="text-xs text-[var(--ss-muted)]">{row.clip_id}</span>
                  </div>
                  <div className="mt-2 flex flex-wrap gap-2 text-xs">
                    <span className="rounded-lg border border-[var(--ss-line)] px-2 py-1">Mode: <strong>{row.mode}</strong></span>
                    <span className="rounded-lg border border-[var(--ss-line)] px-2 py-1">{row.tracked ? 'Tracked' : 'Not tracked'}</span>
                    <span className="rounded-lg border border-[var(--ss-line)] px-2 py-1">Content: {row.content_type}</span>
                    <span className="rounded-lg border border-[var(--ss-line)] px-2 py-1">Recommended: {row.recommended_mode}</span>
                    {row.two_person && <span className="rounded-lg border border-[var(--ss-accent)]/60 bg-brand-soft px-2 py-1 text-brand">Two-person</span>}
                    {row.truncated && <span className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-2 py-1 text-amber-200">Analysis stopped early (2-min cap)</span>}
                  </div>
                  <dl className="mt-3 grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
                    <div><dt className="text-xs text-[var(--ss-muted)]">Frames with face</dt><dd className="font-medium">{row.frames_with_face} of {row.frames_checked} ({(row.face_ratio * 100).toFixed(0)}%)</dd></div>
                    <div><dt className="text-xs text-[var(--ss-muted)]">Analysis time</dt><dd className="font-medium">{row.analysis_seconds}s ({row.seconds_per_video_minute}s per video minute)</dd></div>
                    <div><dt className="text-xs text-[var(--ss-muted)]">Render seconds</dt><dd className="font-medium">{row.render_seconds}s</dd></div>
                    <div><dt className="text-xs text-[var(--ss-muted)]">Scene cuts</dt><dd className="font-medium">{row.cuts.length > 0 ? row.cuts.join(', ') : 'none'}</dd></div>
                  </dl>
                  {row.fallback ? (
                    <p className="mt-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-2 text-sm text-amber-200">
                      Fell back to centre crop — {row.fallback_reason || 'no face was found in most of the clip.'}
                    </p>
                  ) : (
                    <p className="mt-2 text-sm text-green-300">Face tracked — no fallback.</p>
                  )}
                  {row.sample_frames.length > 0 && (
                    <div className="mt-3">
                      <p className="text-xs text-[var(--ss-muted)]">Sample frames — crop box drawn on the wide frame:</p>
                      <div className="mt-2 flex flex-wrap gap-3">
                        {row.sample_frames.map((f) => {
                          const key = `${row.clip_id}@${f.t}`;
                          const src = frames[key];
                          return (
                            <figure key={key} className="w-64 shrink-0">
                              {src ? (
                                // eslint-disable-next-line @next/next/no-img-element
                                <img src={src} alt={`Sample frame at ${f.t}s for ${row.title ?? row.clip_id}`} className="w-full rounded-lg border border-[var(--ss-line)]" />
                              ) : (
                                <div className="flex aspect-video w-full items-center justify-center rounded-lg border border-[var(--ss-line)] text-xs text-[var(--ss-muted)]">Frame unavailable</div>
                              )}
                              <figcaption className="mt-1 text-xs text-[var(--ss-muted)]">t = {f.t}s</figcaption>
                            </figure>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </article>
              ))}
            </div>
          )}
        </>
      )}
    </AdminShell>
  );
}
