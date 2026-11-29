'use client';

import { useCallback, useEffect, useState } from 'react';
import {
  fetchBillingSettings, fetchPaymentGateways, fetchPlans, resolveCurrency,
  type PaymentGatewayInfo, type Plan,
} from '@/lib/api';
import PricingGrid from '@/components/pricing/PricingGrid';
import CompareTable from '@/components/pricing/CompareTable';
import FaqAccordion from '@/components/pricing/FaqAccordion';
import PricingCta from '@/components/pricing/PricingCta';
import { FlashSaleBanner } from '@/components/FlashSaleBanner';
import { maxYearlyDiscount, type Currency } from '@/components/pricing/pricing-utils';

/** The interactive pricing body (client component). Currency is
 *  resolved once per visitor (locked country > region choice > IP
 *  geo > browser timezone > INR) and the plans are fetched for that
 *  country — the server nulls the other currency's prices, so the
 *  page can only ever show this currency. "Change region" (in the
 *  grid) re-fetches the plans for the picked country. The GST line
 *  comes from the admin billing setting. */
export default function PricingPageBody() {
  const [plans, setPlans] = useState<Plan[] | null>(null);
  const [gateways, setGateways] = useState<PaymentGatewayInfo[]>([]);
  const [currency, setCurrency] = useState<Currency>('INR');
  const [gstText, setGstText] = useState('');
  const [error, setError] = useState('');

  const loadPlans = useCallback(async (country: string) => {
    const p = await fetchPlans(country);
    setPlans(p);
    setCurrency(country === 'IN' ? 'INR' : 'USD');
  }, []);

  useEffect(() => {
    (async () => {
      try {
        const resolved = await resolveCurrency();
        await loadPlans(resolved.country);
      } catch {
        setError('Pricing could not be loaded from the API right now. Please try again in a moment.');
      }
      try {
        setGateways(await fetchPaymentGateways());
      } catch {
        setGateways([]);
      }
      try {
        const s = await fetchBillingSettings();
        setGstText(s.gst_text);
      } catch {
        setGstText('');
      }
    })();
  }, [loadPlans]);

  async function handleRegionChange(country: string) {
    try {
      if (!country) {
        const resolved = await resolveCurrency();
        await loadPlans(resolved.country);
        return;
      }
      await loadPlans(country);
    } catch {
      setError('Pricing could not be loaded from the API right now. Please try again in a moment.');
    }
  }

  const savePct = plans ? maxYearlyDiscount(plans, currency) : 0;
  return (
    <div>
      <h1 className="page-title text-center md:text-4xl">Pricing — Free &amp; Pro Plans</h1>
      <p className="lede mx-auto mt-3 max-w-2xl text-center">
        Start free. Upgrade when you need more. Prices show in your currency — India pays in ₹, everywhere else in $.
        {savePct > 0 ? ` Yearly billing saves up to ${savePct}%.` : ''} No unlimited rendering on any plan.
        {gstText ? ` ${gstText}.` : ''}
      </p>
      <p className="mx-auto mt-3 max-w-2xl text-center text-sm text-[var(--ss-muted)]">
        Every plan gives you a set number of processing minutes each week. Unused minutes do not roll over — weekly minutes reset
        at the start of your billing-anchored week.
      </p>
      {error && <p className="alert-warn mt-4">{error}</p>}
      <div className="mt-6"><FlashSaleBanner /></div>
      {!plans && !error && <p className="mt-8 text-center text-sm text-faint">Loading plans…</p>}
      {plans && (
        <div className="mt-8">
          <PricingGrid plans={plans} currency={currency} mode="public" onRegionChange={handleRegionChange} />
        </div>
      )}
      <p className="text-faint mx-auto mt-8 max-w-2xl text-center text-sm">
        Export quality is a maximum: a clip renders at source resolution when the source is lower — never upscaled.
        Failed renders are not charged.
      </p>
      {plans && <CompareTable plans={plans} />}
      {plans && <FaqAccordion plans={plans} gateways={gateways} />}
      <PricingCta mode="public" />
    </div>
  );
}
