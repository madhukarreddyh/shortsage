'use client';

import type { ReactNode } from 'react';
import { Check } from 'lucide-react';
import type { Plan } from '@/lib/api';
import { formatMoney, isFreePlan, isMostPopular, planChecklist, planDisplayPrice, planTagline, type Billing, type Currency } from './pricing-utils';

/** One plan card. The recommended ("Most popular") card gets a 2px
 *  lime border; every other card is the plain warm surface. A
 *  selected card gets an lime ring. Body text is 14px minimum
 *  throughout; prices use the display face. When a flash sale
 *  covers this plan + billing, salePrice carries the server-computed
 *  sale price (per-month figure, plus the yearly total when yearly)
 *  and the card shows it big with the standard price struck through
 *  — the page never discounts a price itself. */
export default function PlanCard({
  plan, currency, billing, isCurrent, isSelected, cta, salePrice,
}: {
  plan: Plan;
  currency: Currency;
  billing: Billing;
  isCurrent?: boolean;
  isSelected?: boolean;
  cta: ReactNode;
  salePrice?: { saleMinor: number; saleTotalMinor: number | null; percent: number } | null;
}) {
  const price = planDisplayPrice(plan, billing, currency);
  const sale = salePrice && plan.pricing_mode !== 'contact' && !isFreePlan(plan) ? salePrice : null;
  const popular = isMostPopular(plan) && plan.is_active;
  const items = planChecklist(plan);
  return (
    <article
      className={`pricing-card flex h-full flex-col p-6 ${plan.is_active ? '' : 'opacity-60'} ${
        popular ? 'pricing-card-popular' : ''
      } ${isSelected ? 'pricing-card-selected' : ''}`}
    >
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="font-display text-lg font-semibold">{plan.name}</h3>
        {isCurrent && (
          <span className="chip chip-brand">Current plan</span>
        )}
        {popular && (
          <span className="chip chip-brand">Most popular</span>
        )}
        {sale && (
          <span className="chip chip-brand">Flash sale −{sale.percent}%</span>
        )}
        {!plan.is_active && (
          <span className="chip">Disabled</span>
        )}
      </div>

      <p className="mt-3">
        <span className={`font-display font-semibold tabular-nums ${plan.pricing_mode === 'contact' ? 'text-2xl' : 'text-3xl'}`}>{sale ? formatMoney(sale.saleMinor / 100, currency) : price.big}</span>
        <span className="text-muted ml-1 text-base font-normal">{sale ? '/mo' : price.bigSuffix}</span>
        {sale && (
          <span className="text-muted ml-2 text-base font-normal"><s>{price.big}{price.bigSuffix}</s></span>
        )}
      </p>
      {sale ? (
        <p className="text-muted mt-1 text-sm">
          {billing === 'yearly' && sale.saleTotalMinor !== null
            ? `${formatMoney(sale.saleTotalMinor / 100, currency)} billed yearly — sale price`
            : 'Billed monthly — sale price'}
        </p>
      ) : (
        price.small && <p className="text-muted mt-1 text-sm">{price.small}</p>
      )}
      <p className="text-muted mt-2 text-sm">{planTagline(plan)}</p>

      <ul className="mt-4 flex-1 space-y-2.5 text-sm">
        {items.map((item) => (
          <li key={item} className="flex items-start gap-2">
            <Check size={16} className="text-brand mt-0.5 shrink-0" aria-hidden="true" />
            <span>{item}</span>
          </li>
        ))}
      </ul>

      <div className="mt-6">{cta}</div>
    </article>
  );
}
