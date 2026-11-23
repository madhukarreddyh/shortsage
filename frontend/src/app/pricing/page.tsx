import { pageMeta, jsonLd } from '@/lib/seo';
import { fetchPlans } from '@/lib/api';
import PricingToggle from '@/components/PricingToggle';
export const metadata = pageMeta({ title: 'Pricing — Free & Pro Plans | ShortSage', description: 'Start free. Upgrade to Creator ₹299/mo ($4.99), Studio Pro ₹799/mo ($12.99) or Enterprise. India and international pricing.', path: '/pricing', keywords: ['ShortSage pricing', 'AI shorts maker price India', 'Creator plan 299'] });
export const dynamic = 'force-dynamic';
const productLd = { '@context': 'https://schema.org', '@type': 'Product', name: 'ShortSage', offers: [{ '@type': 'Offer', name: 'Creator', price: '299', priceCurrency: 'INR' }, { '@type': 'Offer', name: 'Creator', price: '4.99', priceCurrency: 'USD' }, { '@type': 'Offer', name: 'Studio Pro', price: '799', priceCurrency: 'INR' }, { '@type': 'Offer', name: 'Enterprise', price: '2499', priceCurrency: 'INR' }] };
export default async function Pricing() {
  let plans: Awaited<ReturnType<typeof fetchPlans>> = [];
  let error = '';
  try { plans = await fetchPlans(); } catch { error = 'Pricing could not be loaded from the API right now. The plans below are the published prices from our pricing page.'; }
  return (<div className="mx-auto max-w-6xl px-4 py-14">
    <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: jsonLd(productLd) }} />
    <h1 className="text-3xl font-bold md:text-4xl">Pricing — Free &amp; Pro Plans</h1>
    <p className="mt-3 max-w-2xl text-gray-400">Start free. Prices show India (₹) and international ($). Your country decides the currency at checkout. No unlimited rendering on any plan.</p>
    <p className="mt-2 max-w-2xl text-sm text-gray-400">Monthly or yearly — yearly billing saves 20% by default (admin-configurable per plan). Yearly shows the full-year total and the per-month equivalent.</p>
    {error && <p className="mt-4 rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-sm text-amber-200">{error}</p>}
    <PricingToggle plans={plans} />
    <p className="mt-6 text-sm text-gray-500">Watermark: Starter (Free) and Creator (₹299 / $4.99) clips carry a ShortSage watermark, burned into the video pixels — the bold text jumps to a different corner every 2 seconds, the logo stays fixed bottom-right, two faint copies scroll diagonally across the frame, and every clip also carries an invisible forensic code, so cropping or blurring one spot cannot cleanly remove it. Studio Pro and Enterprise clips have no watermark. Retention: you pick it on your plan — Starter 7 days (fixed), Creator 7 / 14 / 30 days, Studio Pro 30 / 60 / 90 days or Permanent, Enterprise Permanent by default. Permanent means no auto-delete; you can still delete a project or your account anytime. The nightly cleanup only deletes expired, non-permanent files. Export quality is a maximum: Studio Pro and Enterprise go up to 4K (2160x3840), but a clip renders at source resolution when the source is lower — never upscaled. No video ever generates more than 20 clips. Failed renders are not charged.</p>
  </div>);
}
