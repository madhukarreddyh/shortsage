'use client';

import type { ReactNode } from 'react';
import { Check } from 'lucide-react';
import type { Plan } from '@/lib/api';
import { isMostPopular, planChecklist, planDisplayPrice, planTagline, type Billing, type Currency } from './pricing-utils';

/** One plan card. The recommended ("Most popular") card gets a 2px
 *  ember border; every other card is the plain warm surface. A
 *  selected card gets an ember ring. Body text is 14px minimum
 *  throughout; prices use the display face. */
export default function PlanCard({
  plan, currency, billing, isCurrent, isSelected, cta,
}: {
  plan: Plan;
  currency: Currency;
  billing: Billing;
  isCurrent?: boolean;
  isSelected?: boolean;
  cta: ReactNode;
}) {
  const price = planDisplayPrice(plan, billing, currency);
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
        {!plan.is_active && (
          <span className="chip">Disabled</span>
        )}
      </div>

      <p className="mt-3">
        <span className={`font-display font-semibold tabular-nums ${plan.pricing_mode === 'contact' ? 'text-2xl' : 'text-3xl'}`}>{price.big}</span>
        {price.bigSuffix && <span className="text-muted ml-1 text-base font-normal">{price.bigSuffix}</span>}
      </p>
      {price.small && <p className="text-muted mt-1 text-sm">{price.small}</p>}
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
