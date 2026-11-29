'use client';

import { useEffect, useRef, useState } from 'react';
import { LANDING_CLIPS, LONG_VIDEO } from './clips';
import styles from './landing.module.css';

// Loop: rest (long video waits) -> press (cursor taps Get clips) ->
// slice (long video splits into vertical clips) -> scored (lime score
// badges pop in) -> exit (row slides away, long video drops back in).
type Phase = 'rest' | 'press' | 'slice' | 'scored' | 'exit';
const PHASE_MS: Record<Phase, number> = { rest: 2400, press: 550, slice: 2600, scored: 5200, exit: 1000 };
const NEXT: Record<Phase, Phase> = { rest: 'press', press: 'slice', slice: 'scored', scored: 'exit', exit: 'rest' };

function PlatformIcon({ kind }: { kind: 'youtube' | 'instagram' | 'tiktok' }) {
  if (kind === 'youtube') {
    return (
      <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true">
        <rect x="1.5" y="4" width="21" height="16" rx="4.5" fill="#ff0033" />
        <path d="M10 9.2v5.6l5-2.8-5-2.8z" fill="#fff" />
      </svg>
    );
  }
  if (kind === 'instagram') {
    return (
      <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true">
        <rect x="2.5" y="2.5" width="19" height="19" rx="5.5" fill="none" stroke="#e1306c" strokeWidth="2" />
        <circle cx="12" cy="12" r="4.2" fill="none" stroke="#e1306c" strokeWidth="2" />
        <circle cx="17.2" cy="6.8" r="1.4" fill="#e1306c" />
      </svg>
    );
  }
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true">
      <path
        d="M14.5 3v10.8a3.7 3.7 0 1 1-3.2-3.67V6.4a7.4 7.4 0 1 0 6.9 7.4V8.6A6.3 6.3 0 0 0 21.5 10V6.5a6.4 6.4 0 0 1-3.3-1.4 6.6 6.6 0 0 1-1.2-2.1h-2.5z"
        fill="#25f4ee"
      />
      <path d="M14.5 3v10.8a3.7 3.7 0 1 1-3.2-3.67" fill="none" stroke="#fe2c55" strokeWidth="1.6" />
    </svg>
  );
}

export default function HeroDemo() {
  const [phase, setPhase] = useState<Phase>('rest');
  const [reduced, setReduced] = useState(false);
  const longVideoRef = useRef<HTMLVideoElement | null>(null);
  const clipVideoRefs = useRef<(HTMLVideoElement | null)[]>([]);

  useEffect(() => {
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      setReduced(true);
      setPhase('scored');
      return;
    }
    let timer: ReturnType<typeof setTimeout>;
    const tick = (p: Phase) => {
      timer = setTimeout(() => {
        const next = NEXT[p];
        setPhase(next);
        tick(next);
      }, PHASE_MS[p]);
    };
    tick('rest');
    return () => clearTimeout(timer);
  }, []);

  const clipsOut = phase === 'rest' || phase === 'press';
  const clipsVisible = !clipsOut;
  const exiting = phase === 'exit';
  const longVisible = phase === 'rest' || phase === 'press' || phase === 'exit';
  const badgesVisible = phase === 'scored' || phase === 'exit';
  const iconsVisible = phase === 'slice' || phase === 'scored' || phase === 'exit';

  // Play only the video on screen: the long source while it is shown,
  // the vertical clips while they are fanned out. Paused videos keep
  // their poster frame, so nothing ever shows a black box.
  useEffect(() => {
    const long = longVideoRef.current;
    if (long) {
      if (longVisible) long.play().catch(() => {});
      else long.pause();
    }
    clipVideoRefs.current.forEach((v) => {
      if (!v) return;
      if (clipsVisible) v.play().catch(() => {});
      else v.pause();
    });
  }, [clipsVisible, longVisible]);

  return (
    <div className="rounded-[24px] border border-white/10 bg-[#101014] p-4 text-left shadow-[0_32px_80px_rgba(0,0,0,0.55)] md:p-6">
      {/* Demo input row: a long video is already dropped in. */}
      <div className="mx-auto flex max-w-xl items-center gap-2 rounded-full border border-white/10 bg-black/50 py-1.5 pl-4 pr-1.5">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#9ca3af" strokeWidth="2" aria-hidden="true">
          <path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7" />
          <path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7" />
        </svg>
        <span className="min-w-0 flex-1 truncate text-sm text-[#9ca3af]">Drop a long video and…</span>
        <span className="relative shrink-0">
          <span
            className={`inline-flex items-center rounded-full bg-white px-4 py-2 text-sm font-semibold text-black transition-transform duration-150 ${
              phase === 'press' ? 'scale-95' : 'scale-100'
            }`}
          >
            Get clips
          </span>
          {/* Hand cursor that taps the button. */}
          <span
            className="pointer-events-none absolute -right-1 -top-1 transition-transform duration-300"
            style={{ transform: phase === 'press' ? 'translate(2px, 5px)' : 'translate(0, 0)' }}
            aria-hidden="true"
          >
            <span className={`absolute inset-0 rounded-full border-2 border-white/70 ${phase === 'rest' && !reduced ? styles.cursorPulse : 'hidden'}`} />
            <svg width="22" height="22" viewBox="0 0 24 24" className="relative drop-shadow-[0_2px_4px_rgba(0,0,0,0.8)]">
              <path d="M4 2l12 9.5-5.2.8L13 19l-2.6 1.2L8.2 13 4 16.5V2z" fill="#fff" stroke="#111" strokeWidth="1.2" />
            </svg>
          </span>
        </span>
      </div>

      {/* Stage: long video <-> fanned-out vertical clips. */}
      <div className="relative mx-auto mt-5 h-[300px] max-w-3xl sm:h-[420px] md:h-[440px]">
        {/* Long video, resting state. */}
        <div
          className="absolute inset-x-0 top-1/2 -translate-y-1/2 transition-all duration-700 ease-out"
          style={{ opacity: longVisible && !exiting ? 1 : 0, transform: `translateY(-50%) scale(${longVisible && !exiting ? 1 : 0.94})` }}
        >
          <div className="relative mx-auto max-w-[560px] overflow-hidden rounded-2xl border border-white/10">
            <video
              ref={longVideoRef}
              src={LONG_VIDEO.video}
              poster={LONG_VIDEO.img}
              muted
              loop
              playsInline
              preload="auto"
              aria-label="Long video: woman recording a podcast, 1 minute 9 seconds"
              className="aspect-video w-full object-cover"
            />
            <span className="absolute bottom-3 right-3 rounded-full bg-black/80 px-2.5 py-1 text-xs font-semibold text-white">{LONG_VIDEO.duration}</span>
            <span className="absolute left-3 top-3 rounded-full bg-black/70 px-2.5 py-1 text-[11px] font-semibold tracking-wide text-white/85">LONG VIDEO · 16:9</span>
          </div>
          <p className="mt-3 text-center text-sm text-[#9ca3af]">
            <span className="text-white/85">{LONG_VIDEO.title}</span> · {LONG_VIDEO.duration} · {LONG_VIDEO.quality}
          </p>
        </div>

        {/* Platform row + fanned-out clips. */}
        <div
          className="absolute inset-0 flex flex-col items-center justify-center transition-all duration-500"
          style={{ opacity: clipsVisible ? 1 : 0, transform: clipsVisible && exiting ? 'translateX(90px)' : 'translateX(0)' }}
          aria-hidden={!clipsVisible}
        >
          <div
            className="mb-4 flex flex-wrap items-center justify-center gap-2 transition-opacity duration-500"
            style={{ opacity: iconsVisible ? 1 : 0 }}
          >
            <span className="flex items-center gap-1.5 rounded-full border border-white/10 bg-white/5 px-3 py-1.5">
              <PlatformIcon kind="youtube" />
              <span className="text-xs font-semibold text-white/85">Shorts</span>
            </span>
            <span className="flex items-center gap-1.5 rounded-full border border-white/10 bg-white/5 px-3 py-1.5">
              <PlatformIcon kind="instagram" />
              <span className="text-xs font-semibold text-white/85">Reels</span>
            </span>
            <span className="flex items-center gap-1.5 rounded-full border border-white/10 bg-white/5 px-3 py-1.5">
              <PlatformIcon kind="tiktok" />
              <span className="text-xs font-semibold text-white/85">TikTok</span>
            </span>
          </div>
          {/* Fanned clips: on a phone the five clips share the row
              (flex-1, shrinkable) instead of a fixed 552px width that
              overflowed the card and the page. The row needs w-full —
              as a centred column item it would otherwise size to its
              content and the w-0 figures would collapse to zero. */}
          <div className="flex w-full items-end justify-center gap-1.5 sm:gap-3">
            {LANDING_CLIPS.map((clip, i) => (
              <figure
                key={clip.img}
                className="relative w-0 min-w-0 flex-1 overflow-hidden rounded-xl border border-white/10 bg-black transition-all duration-700 ease-[cubic-bezier(0.22,1,0.36,1)] max-w-[104px] sm:max-w-[128px] md:max-w-[148px]"
                style={{
                  opacity: clipsVisible ? 1 : 0,
                  transform: clipsVisible
                    ? `translateY(0) scale(1) rotate(${(i - 2) * 1.6}deg)`
                    : 'translateY(56px) scale(0.82) rotate(-5deg)',
                  transitionDelay: clipsVisible && !exiting ? `${i * 120}ms` : '0ms',
                }}
              >
                <video
                  ref={(el) => {
                    clipVideoRefs.current[i] = el;
                  }}
                  src={clip.video}
                  poster={clip.img}
                  muted
                  loop
                  playsInline
                  preload="auto"
                  aria-label={`Highlight clip ${i + 1}, ${clip.duration}`}
                  className="aspect-[9/16] w-full object-cover"
                />
                <span className="absolute right-1 top-1 rounded-full bg-black/80 px-1.5 py-0.5 text-[10px] font-semibold text-white sm:right-2 sm:top-2 sm:px-2 sm:text-[11px]">{clip.duration}</span>
                {/* Emotion tag: pops in with the score badge once the clip settles.
                    On a narrow phone only the dot shows — the word does not fit. */}
                <span
                  className="absolute left-1 top-1 flex items-center gap-1 rounded-full bg-black/80 px-1.5 py-0.5 text-[10px] font-semibold text-white transition-all duration-300 sm:left-2 sm:top-2 sm:px-2 sm:text-[11px]"
                  style={{
                    opacity: badgesVisible ? 1 : 0,
                    transform: badgesVisible ? 'scale(1)' : 'scale(0.5)',
                    transitionDelay: badgesVisible ? `${300 + i * 90}ms` : '0ms',
                  }}
                >
                  <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[#c9f24b]" aria-hidden="true" />
                  <span className="hidden min-[400px]:inline">{clip.emotion}</span>
                </span>
                {/* Animated caption line, burned in like the real captions.
                    Hidden on a phone — at clip width it would wrap word by word. */}
                <span
                  className="absolute inset-x-2 bottom-9 hidden rounded-md bg-black/75 px-2 py-1 text-center text-[11px] font-semibold leading-snug text-white transition-all duration-500 sm:block"
                  style={{
                    opacity: badgesVisible ? 1 : 0,
                    transform: badgesVisible ? 'translateY(0)' : 'translateY(6px)',
                    transitionDelay: badgesVisible ? `${380 + i * 90}ms` : '0ms',
                  }}
                >
                  {clip.caption}
                </span>
                <span
                  className="absolute bottom-1 left-1 rounded-full bg-[#c9f24b] px-1.5 py-0.5 text-[10px] font-bold text-black transition-all duration-300 sm:bottom-2 sm:left-2 sm:px-2 sm:text-[11px]"
                  style={{
                    opacity: badgesVisible ? 1 : 0,
                    transform: badgesVisible ? 'scale(1)' : 'scale(0.5)',
                    transitionDelay: badgesVisible ? `${300 + i * 90}ms` : '0ms',
                  }}
                >
                  <span className="hidden min-[400px]:inline">SCORE </span>{clip.score}
                </span>
              </figure>
            ))}
          </div>
          <p className="mt-4 text-center text-sm text-[#9ca3af]">
            {LANDING_CLIPS.length} clips found · {LANDING_CLIPS.map((c) => c.range).join('  ·  ')}
          </p>
        </div>
      </div>
    </div>
  );
}
