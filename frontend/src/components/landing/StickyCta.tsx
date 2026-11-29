'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';

// Sticky bottom CTA pill: appears once the visitor has scrolled past
// the hero, so the signup action is always one tap away.
export default function StickyCta() {
  const [visible, setVisible] = useState(false);
  const [dismissed, setDismissed] = useState(false);

  useEffect(() => {
    const onScroll = () => setVisible(window.scrollY > 720);
    onScroll();
    window.addEventListener('scroll', onScroll, { passive: true });
    return () => window.removeEventListener('scroll', onScroll);
  }, []);

  if (dismissed) return null;

  return (
    <div
      className={`fixed bottom-5 left-1/2 z-50 flex -translate-x-1/2 items-center gap-3 rounded-full border border-white/10 bg-[#17181c]/95 py-2 pl-4 pr-2 shadow-[0_16px_48px_rgba(0,0,0,0.6)] backdrop-blur transition-all duration-500 ${
        visible ? 'translate-y-0 opacity-100' : 'pointer-events-none translate-y-4 opacity-0'
      }`}
      role="region"
      aria-label="Get started"
    >
      <img src="/logo.png" alt="" width={22} height={22} className="h-[22px] w-[22px]" />
      <span className="hidden text-sm font-medium text-white/85 sm:inline">Turn your next video into Shorts</span>
      <Link href="/register" className="rounded-full bg-white px-4 py-2 text-sm font-semibold text-black transition hover:bg-white/90">
        Start free
      </Link>
      <button
        type="button"
        onClick={() => setDismissed(true)}
        aria-label="Dismiss"
        className="rounded-full px-2 py-1 text-base leading-none text-white/50 transition hover:bg-white/10 hover:text-white"
      >
        ×
      </button>
    </div>
  );
}
