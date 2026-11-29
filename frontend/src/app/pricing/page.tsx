import { headers } from 'next/headers';
import { pageMeta, jsonLd } from '@/lib/seo';
import { fetchPlans } from '@/lib/api';
import PricingPageBody from '@/components/pricing/PricingPageBody';

export const metadata = pageMeta({
  title: 'Pricing — Free & Pro Plans | ShortSage',
  description: 'Start free. Upgrade for more processing minutes each week, and higher export quality. India pays in ₹, everywhere else in $.',
  path: '/pricing',
  keywords: ['ShortSage pricing', 'AI shorts maker price India', 'Creator plan'],
});
export const dynamic = 'force-dynamic';
export const runtime = 'edge'; // Cloudflare Pages (next-on-pages): all non-static routes must run on the Edge Runtime.

/** Pricing page (server component: metadata + structured data only).
 *  The interactive body (PricingPageBody) resolves the visitor's
 *  currency client-side and fetches the plans for it. The JSON-LD
 *  below is built from the same server plans — the visitor's country
 *  comes from the request headers (Cloudflare CF-IPCountry or
 *  Vercel's x-vercel-ip-country; INR default) — and lists ONLY that
 *  currency's offer per plan, never both, per the strict currency
 *  rule. "Contact" plans have no price, so they are left out. */
export default async function Pricing() {
  const h = await headers();
  const headerCountry = h.get('cf-ipcountry') ?? h.get('x-vercel-ip-country') ?? 'IN';
  const country = /^[A-Z]{2}$/i.test(headerCountry) ? headerCountry.toUpperCase() : 'IN';
  const currency = country === 'IN' ? 'INR' : 'USD';
  let plans: Awaited<ReturnType<typeof fetchPlans>> = [];
  try {
    plans = await fetchPlans(country);
  } catch {
    plans = [];
  }
  // Structured data built from the same server plans shown on the
  // page — never hardcoded prices. Prices are stored in minor units
  // (paise / cents); the offer carries the major-unit price in the
  // visitor's currency only.
  const productLd = {
    '@context': 'https://schema.org',
    '@type': 'Product',
    name: 'ShortSage',
    offers: plans.filter((p) => p.pricing_mode === 'fixed').flatMap((p) => {
      const minor = currency === 'INR' ? p.price_monthly_inr_paise : p.price_monthly_usd_cents;
      if (minor === null || minor === undefined) return [];
      return [{ '@type': 'Offer', name: p.name, price: String(minor / 100), priceCurrency: currency }];
    }),
  };
  return (
    <div className="mx-auto max-w-6xl px-4 py-14">
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: jsonLd(productLd) }} />
      <div className="pricing-section rounded-2xl p-4 sm:p-6">
        <PricingPageBody />
      </div>
    </div>
  );
}
