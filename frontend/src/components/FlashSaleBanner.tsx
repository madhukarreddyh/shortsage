'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';
import { fetchFlashSale, type FlashSale } from '@/lib/api';

/** The live flash sale, shared by the banner, the marquee and the
 *  pricing grid. The payload is the server's answer — prices are
 *  server-computed sale prices, never discounted in the browser.
 *  Re-fetched every minute so an expired sale disappears and the
 *  price reverts to standard without a page reload. */
export function useFlashSale() {
  const [sale, setSale] = useState<FlashSale | null>(null);
  useEffect(() => {
    let alive = true;
    const load = () => {
      fetchFlashSale()
        .then((s) => { if (alive) setSale(s); })
        .catch(() => { if (alive) setSale(null); });
    };
    load();
    const t = setInterval(load, 60_000);
    return () => { alive = false; clearInterval(t); };
  }, []);
  return sale;
}

/** The sale price entry covering one plan + billing + currency,
 *  or null when the live sale does not cover it. The entry's
 *  amounts are the server's — the page never discounts a price. */
export function salePriceFor(sale: FlashSale | null, slug: string, billing: string, currency: string) {
  if (!sale?.active) return null;
  return sale.prices.find((p) => p.plan_slug === slug && p.billing === billing && p.currency === currency) ?? null;
}

/** A real countdown, ticking every second from the SERVER clock
 *  (server_now offsets the visitor's clock, so a wrong local clock
 *  cannot stretch the sale). When it reaches zero the sale is over
 *  and the parent hides itself. */
export function FlashSaleCountdown({ endsAt, serverNow }: { endsAt: string; serverNow: string }) {
  const [now, setNow] = useState(() => Date.now());
  // Fixed at mount: how far the server clock is ahead of this
  // device's clock. A wrong local clock cannot stretch the sale.
  const [offset] = useState(() => new Date(serverNow).getTime() - Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  const remainingMs = Math.max(0, new Date(endsAt).getTime() - (now + offset));
  const totalSeconds = Math.floor(remainingMs / 1000);
  const days = Math.floor(totalSeconds / 86400);
  const hours = Math.floor((totalSeconds % 86400) / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  const pad = (n: number) => String(n).padStart(2, '0');
  const parts = days > 0
    ? [`${days}d`, `${pad(hours)}h`, `${pad(minutes)}m`, `${pad(seconds)}s`]
    : [`${pad(hours)}h`, `${pad(minutes)}m`, `${pad(seconds)}s`];
  return (
    <span className="inline-flex items-center gap-1 font-mono text-sm font-semibold tabular-nums" aria-live="off">
      {parts.map((p) => (
        <span key={p} className="rounded-md bg-black/15 px-1.5 py-0.5">{p}</span>
      ))}
    </span>
  );
}

/** The designed sale banner: title, description, the live
 *  countdown and a link to pricing. Shown on the pricing page and
 *  the dashboard while a sale is live. */
export function FlashSaleBanner() {
  const sale = useFlashSale();
  if (!sale?.active || !sale.sale) return null;
  return (
    <div className="flash-sale-banner" data-purpose="flash-sale-banner">
      <div className="mx-auto flex max-w-5xl flex-col items-center gap-3 px-4 py-5 text-center sm:flex-row sm:justify-between sm:text-left">
        <div>
          <p className="text-xs font-bold tracking-widest uppercase opacity-80">Flash sale — limited time</p>
          <h2 className="mt-1 font-display text-xl font-semibold">{sale.sale.name}</h2>
          {sale.sale.description && <p className="mt-1 text-sm opacity-90">{sale.sale.description}</p>}
        </div>
        <div className="flex shrink-0 flex-col items-center gap-2 sm:items-end">
          <FlashSaleCountdown endsAt={sale.sale.ends_at ?? ''} serverNow={sale.server_now} />
          <Link href="/pricing" className="btn-flash-sale">See the sale prices</Link>
        </div>
      </div>
    </div>
  );
}

/** The scrolling sale strip, shown at the very top of every public
 *  page while a sale is live. Clicking it goes to the pricing page.
 *  The text is duplicated for a seamless loop; the duplicate is
 *  hidden from screen readers. */
export function FlashSaleMarquee() {
  const sale = useFlashSale();
  if (!sale?.active || !sale.sale) return null;
  const text = `${sale.sale.name} — ${sale.sale.percent ? `${sale.sale.percent}% off selected plans` : 'limited-time offer'} — ends soon — `;
  return (
    <Link href="/pricing" className="flash-sale-marquee" data-purpose="flash-sale-marquee" aria-label={`${sale.sale.name}. See pricing.`}>
      <span className="flash-marquee-track" aria-hidden="true">
        <span>{text.repeat(6)}</span>
        <span>{text.repeat(6)}</span>
      </span>
    </Link>
  );
}
