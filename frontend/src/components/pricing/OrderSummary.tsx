'use client';

import { useEffect, useState } from 'react';
import type { Plan, PaymentOrderResult } from '@/lib/api';
import { fetchBillingSettings } from '@/lib/api';
import { formatMoney, isFreePlan, planTotal, type Billing, type Currency } from './pricing-utils';

/** Order summary shown before paying. Every amount comes from the
 *  server: the plan price while choosing, the created order's amount
 *  once it exists. The GST line ("GST included" / "GST extra") comes
 *  from the admin billing setting (GET /api/billing/settings).
 *
 *  Launch offer: when the server created the order with the offer
 *  (first yearly purchase only), the summary shows the discount line
 *  and the reduced total — the total is the order's discounted
 *  amount, never a client computation. The discount text follows
 *  the admin-set value (months_free, or percent for a percent-off
 *  offer), never a hardcoded "first month free". Before the order
 *  exists, a hint says the first yearly purchase gets the discount
 *  (offerActive comes from the public offers endpoint). A live
 *  flash sale is the same shape: saleMinor / saleTotalMinor are the
 *  server-computed sale prices for this plan + billing + currency,
 *  shown before the order exists; once the order exists its own
 *  amount rules. */
export default function OrderSummary({
  plan, billing, currency, order, offerActive = false, saleMinor = null, saleTotalMinor = null,
}: {
  plan: Plan | null;
  billing: Billing;
  currency: Currency;
  order: PaymentOrderResult | null;
  offerActive?: boolean;
  saleMinor?: number | null;
  saleTotalMinor?: number | null;
}) {
  const [gstText, setGstText] = useState<string | null>(null);
  useEffect(() => {
    fetchBillingSettings().then((s) => setGstText(s.gst_text)).catch(() => {});
  }, []);
  if (!plan) return null;
  const isFree = isFreePlan(plan);
  const offer = order?.order.offer ?? null;
  const total = order
    ? `${order.order.amount_major} ${order.order.currency}`
    : formatMoney(planTotal(plan, billing, currency, saleTotalMinor), currency);
  // Prices are stored in minor units (paise / cents) — divide by
  // 100 for display.
  const priceLine = billing === 'yearly' && plan.yearly_enabled
    ? `${formatMoney((saleMinor ?? ((currency === 'INR' ? plan.price_yearly_monthly_equiv_inr_paise : plan.price_yearly_monthly_equiv_usd_cents) ?? 0)) / 100, currency)} / month`
    : `${formatMoney((saleMinor ?? ((currency === 'INR' ? plan.price_monthly_inr_paise : plan.price_monthly_usd_cents) ?? 0)) / 100, currency)} / month`;
  const offerLabel = offer
    ? offer.kind === 'flash_sale'
      ? `Flash sale — ${offer.percent}% off`
      : offer.kind === 'first_yearly_percent_off'
        ? `Launch offer — ${offer.percent}% off the first year`
        : `Launch offer — first ${offer.months_free ?? 1} month${(offer.months_free ?? 1) > 1 ? 's' : ''} free`
    : null;
  return (
    <div className="surface p-5">
      <h3 className="font-display text-base font-semibold">Order summary</h3>
      <dl className="mt-3 space-y-2 text-sm">
        <div className="flex items-center justify-between gap-3">
          <dt className="text-muted">Plan</dt>
          <dd className="font-semibold">{plan.name}</dd>
        </div>
        <div className="flex items-center justify-between gap-3">
          <dt className="text-muted">Billing period</dt>
          <dd className="font-semibold">{billing === 'yearly' ? 'Yearly' : 'Monthly'}</dd>
        </div>
        <div className="flex items-center justify-between gap-3">
          <dt className="text-muted">Price</dt>
          <dd className="font-semibold">{isFree ? 'Free' : priceLine}</dd>
        </div>
        {offer && (
          <div className="flex items-center justify-between gap-3">
            <dt className="text-ok">{offerLabel}</dt>
            <dd className="text-ok font-semibold">
              −{formatMoney(offer.discount_major, currency)}
            </dd>
          </div>
        )}
        <div className="flex items-center justify-between gap-3 border-t border-[color:var(--ss-line)] pt-2">
          <dt className="text-muted">Total{order ? ' (confirmed by the server)' : ''}</dt>
          <dd className="font-display text-lg font-semibold tabular-nums">{isFree ? 'Free' : total}</dd>
        </div>
        {gstText && !isFree && (
          <div className="flex items-center justify-between gap-3">
            <dt className="text-muted">Tax</dt>
            <dd className="font-semibold">{gstText}</dd>
          </div>
        )}
      </dl>
      {offer && (
        <p className="text-ok mt-3 text-xs leading-relaxed">
          Your first year costs {formatMoney(offer.base_amount_major - offer.discount_major, currency)} instead of{' '}
          {formatMoney(offer.base_amount_major, currency)}{offer.kind === 'first_yearly_percent_off' ? ` — ${offer.percent}% off.` : ` — the first ${offer.months_free ?? 1} month${(offer.months_free ?? 1) > 1 ? 's are' : ' is'} free.`}
        </p>
      )}
      {!order && !offer && offerActive && billing === 'yearly' && !isFree && (
        <p className="text-ok mt-3 text-xs leading-relaxed">
          Launch offer: your first yearly purchase gets a discount on the first year — the order will show the reduced total.
        </p>
      )}
      <p className="text-faint mt-3 text-xs leading-relaxed">
        The total is the plan price from the server. When the order is created the server confirms the exact amount
        before you pay — nothing extra is added at checkout.
      </p>
    </div>
  );
}
