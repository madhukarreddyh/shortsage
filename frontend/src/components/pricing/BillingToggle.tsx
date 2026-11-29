'use client';

import type { Billing } from './pricing-utils';

/** Segmented Monthly / Yearly toggle.
 *  - The "Save X%" badge comes from the server's yearly discount
 *    (max across plans, rounded) — hidden when no plan offers a
 *    yearly discount.
 *  - "Pay for 10 months, get 12." is derived from the server
 *    discount (yearlyIsPay10Get12), never hardcoded: it shows only
 *    when the discount really makes a year cost 10 months.
 *  - Yearly is hidden entirely when no shown plan has yearly
 *    enabled (yearlyAvailable false); the parent forces monthly.
 *  - When the launch offer is active (offerActive), a "First month
 *    free" badge sits on the yearly option. */
export default function BillingToggle({
  billing, onChange, savePct, yearlyAvailable = true, pay10Get12 = false, offerActive = false, offerLabel,
}: {
  billing: Billing;
  onChange: (b: Billing) => void;
  savePct: number;
  yearlyAvailable?: boolean;
  pay10Get12?: boolean;
  offerActive?: boolean;
  /** The offer badge text, from the admin-set offer (months_free or
   *  percent) — never hardcoded "First month free". */
  offerLabel?: string;
}) {
  const seg = (active: boolean) =>
    `rounded-lg px-5 py-2 text-sm font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-[color:var(--ss-accent)] ${
      active ? 'bg-[color:var(--ss-accent)] text-white' : 'text-muted hover:text-[color:var(--ss-text)]'
    }`;
  return (
    <div className="flex flex-wrap items-center justify-center gap-3">
      <div className="inline-flex rounded-[10px] border border-[color:var(--ss-line-strong)] bg-[color:var(--ss-surface)] p-1" role="group" aria-label="Billing period">
        <button type="button" onClick={() => onChange('monthly')} aria-pressed={billing === 'monthly'} className={seg(billing === 'monthly')}>
          Monthly
        </button>
        {yearlyAvailable && (
          <button type="button" onClick={() => onChange('yearly')} aria-pressed={billing === 'yearly'} className={seg(billing === 'yearly')}>
            Yearly
          </button>
        )}
      </div>
      {savePct > 0 && yearlyAvailable && (
        <span className="chip chip-ok">
          Save {savePct}% with yearly billing
        </span>
      )}
      {offerActive && yearlyAvailable && (
        <span className="chip chip-ok">
          {offerLabel ?? 'Discount on your first year'}
        </span>
      )}
      {billing === 'yearly' && pay10Get12 && (
        <span className="text-muted text-xs">Pay for 10 months, get 12.</span>
      )}
      {!yearlyAvailable && (
        <span className="text-muted text-xs">Yearly billing is not available right now.</span>
      )}
    </div>
  );
}
