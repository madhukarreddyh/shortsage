'use client';

import { useEffect, useState } from 'react';
import { LANDING_CLIPS, type LandingClip } from './clips';
import { fetchShowcaseWeek, type ShowcaseCreator } from '@/lib/api';
import styles from './landing.module.css';

/** The home-page showcase: the weekly clip marquee plus the creators
 *  row. The week's set comes from GET /api/showcase/week; when the
 *  API is unreachable (or returns nothing usable) the static stock
 *  set is shown, so the page never breaks.
 *
 *  The caption under the marquee follows what is actually shown:
 *  the stock-only line while the week is all stock clips, and a
 *  "top clips this week" line once real user clips are in the set —
 *  the old line ("real highlights from one 3:04 video") would be
 *  wrong then.
 *
 *  The creators row renders ONLY when the API returns featured
 *  creators. With zero featured creators the section is hidden
 *  entirely — no fake names, no placeholder profiles, no invented
 *  counts. A creator card shows initials (no photo is stored for
 *  users), the real display name, and a subscriber count only when
 *  one is actually known. */
function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  const first = parts[0]?.[0] ?? 'S';
  const second = parts[1]?.[0] ?? '';
  return (first + second).toUpperCase();
}

function formatCount(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, '')}M`;
  if (n >= 1_000) return `${Math.round(n / 1_000)}K`;
  return String(n);
}

export default function ShowcaseSection() {
  const [clips, setClips] = useState<LandingClip[]>(LANDING_CLIPS);
  const [creators, setCreators] = useState<ShowcaseCreator[]>([]);
  const [hasUserClips, setHasUserClips] = useState(false);

  useEffect(() => {
    let live = true;
    fetchShowcaseWeek().then((week) => {
      if (!live || !week || !Array.isArray(week.clips) || week.clips.length === 0) return;
      setClips(
        week.clips.map((c) => ({
          img: c.thumbnail_url,
          video: c.video_url,
          score: c.score ?? 0,
          duration: c.duration,
          range: c.range,
          emotion: c.emotion,
          caption: c.caption,
        })),
      );
      setHasUserClips(week.clips.some((c) => c.source === 'user'));
      setCreators(Array.isArray(week.creators) ? week.creators : []);
    });
    return () => {
      live = false;
    };
  }, []);

  return (
    <>
      <div className={styles.marquee}>
        <div className={styles.marqueeTrack}>
          {[...clips, ...clips].map((clip, i) => (
            <figure
              key={`${clip.img}-${i}`}
              className="relative mx-2 w-[132px] shrink-0 overflow-hidden rounded-2xl border border-white/10 bg-black"
              aria-hidden={i >= clips.length}
            >
              <img src={clip.img} alt="" className="aspect-[9/16] w-full object-cover" />
              <span className="absolute right-2 top-2 rounded-full bg-black/80 px-2 py-0.5 text-[11px] font-semibold text-white">{clip.duration}</span>
              <span className="absolute bottom-2 left-2 rounded-full bg-[#c9f24b] px-2 py-0.5 text-[11px] font-bold text-black">SCORE {clip.score}</span>
            </figure>
          ))}
        </div>
      </div>
      <p className="mt-6 text-center text-sm text-[#6b7280]">
        {hasUserClips
          ? 'Top clips this week, picked automatically by virality score · Scores are ShortSage virality scores'
          : 'Clips above are real highlights from one 3:04 video · Scores are ShortSage virality scores'}
      </p>
      <p className="mt-2 text-center text-sm text-[#6b7280]">Auto-curated top moments—fresh viral clips are automatically detected, scored, and added here as creators generate them.</p>

      {creators.length > 0 && (
        <div className="mx-auto mt-14 max-w-[1200px] px-4">
          <p className="text-center text-xs font-semibold uppercase tracking-[0.14em] text-[#9ca3af]">Featured creators</p>
          <div className={`${styles.marquee} mt-6`}>
            <div className={styles.marqueeTrack}>
              {[...creators, ...creators].map((creator, i) => (
                <figure
                  key={`${creator.name}-${i}`}
                  className="mx-3 flex w-[140px] shrink-0 flex-col items-center text-center"
                  aria-hidden={i >= creators.length}
                >
                  <span className="flex h-16 w-16 items-center justify-center rounded-full bg-[#c9f24b] text-lg font-bold text-black">
                    {initials(creator.name)}
                  </span>
                  <figcaption className="mt-3 text-sm font-semibold text-white">{creator.name}</figcaption>
                  {creator.subscribers != null && (
                    <span className="text-xs text-[#9ca3af]">{formatCount(creator.subscribers)} subscribers</span>
                  )}
                  {creator.platform === 'youtube' && <span className="text-xs text-[#6b7280]">YouTube</span>}
                </figure>
              ))}
            </div>
          </div>
        </div>
      )}
    </>
  );
}
