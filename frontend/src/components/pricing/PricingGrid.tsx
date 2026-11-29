'use client';

import { useEffect, useState } from 'react';
import type { Plan } from '@/lib/api';
import { clearRegionChoice, fetchActiveOffers, resolveCurrency, setRegionChoice } from '@/lib/api';
import BillingToggle from './BillingToggle';
import PlanCard from './PlanCard';
import StickyPayBar from './StickyPayBar';
import { salePriceFor, useFlashSale } from '@/components/FlashSaleBanner';
import { formatMoney, isFreePlan, maxYearlyDiscount, monthlyMinor, planTotal, yearlyIsPay10Get12, type Billing, type Currency } from './pricing-utils';

/** Shared plan grid used by the public Pricing page and the
 *  dashboard Upgrade page. One card per row on mobile, 2 columns
 *  on tablet, 4 on desktop. Billing state lives here; the parent is
 *  told about changes through onBillingChange (the upgrade page
 *  needs it for the order summary and checkout).
 *
 *  mode "public": the card button selects the plan (Free: "Create
 *  free account", paid: "Choose [plan]", contact: "Contact us") and
 *  the mobile sticky bar appears with "Continue" (sign-up) or
 *  "Contact us" (contact form) — the button itself never pays.
 *  A disabled plan shows the disabled-plan message instead.
 *  mode "dashboard": the card button is Current plan (disabled) /
 *  Upgrade / Downgrade and selects the plan for checkout — except a
 *  "contact" plan, whose button is "Contact us" (no checkout). */
export default function PricingGrid({
  plans, currency, mode, currentSlug, currentBilling, selectedSlug, onSelect, onBillingChange, onRegionChange,
}: {
  plans: Plan[];
  /** The currency the parent resolved for the plans it fetched —
   *  always pass it: the grid must show the same currency the plans
   *  were priced in, or a region switch desyncs plans and currency
   *  (US plans with INR prices nulled render "Custom pricing"). */
  currency?: Currency;
  mode: 'public' | 'dashboard';
  /** Dashboard only: the user's current plan slug. */
  currentSlug?: string;
  /** Dashboard only: the user's current billing period. */
  currentBilling?: string;
  /** Dashboard only: the plan currently picked for checkout. */
  selectedSlug?: string;
  /** Dashboard only: pick a plan for checkout. */
  onSelect?: (slug: string) => void;
  onBillingChange?: (b: Billing) => void;
  /** Public only: the visitor picked a region ("Change region") —
   *  the parent re-fetches plans for that country. */
  onRegionChange?: (country: string) => void;
}) {
  const [billing, setBilling] = useState<Billing>('monthly');
  const [disabledMsg, setDisabledMsg] = useState('');
  const [geoCurrency, setGeoCurrency] = useState<Currency>('INR');
  const [geoCountry, setGeoCountry] = useState('IN');
  const [showRegion, setShowRegion] = useState(false);
  const [offerActive, setOfferActive] = useState(false);
  const [offerLabel, setOfferLabel] = useState<string | undefined>(undefined);
  // The live flash sale (if any): its prices are server-computed;
  // the grid shows them on the covered cards and in the sticky bar.
  const flashSale = useFlashSale();
  const saleFor = (slug: string) => salePriceFor(flashSale, slug, billing, shownCurrency);
  // Public mode keeps its own selection (the public page is a
  // server component); dashboard mode is driven by props.
  const [publicSelected, setPublicSelected] = useState('');
  const shownCurrency: Currency = currency ?? geoCurrency;
  // The "Save X%" badge and the pay-10-get-12 tagline are per
  // currency (Studio Pro: 20% INR, 17% USD) — always for the
  // currency actually shown.
  const savePct = maxYearlyDiscount(plans, shownCurrency);
  // Yearly billing is gated on the server flag: when NO shown plan
  // has yearly_enabled, the Yearly option is hidden and monthly is
  // forced (see the effect below).
  const yearlyAvailable = plans.some((p) => p.yearly_enabled);
  const pay10Get12 = yearlyIsPay10Get12(plans, shownCurrency);
  const current = plans.find((p) => p.slug === currentSlug) ?? null;

  // Public page: resolve the visitor's currency once (locked
  // country > region choice > IP geo > browser timezone > INR).
  // The plans the parent fetched are already nulled to this
  // currency server-side, so the grid can only ever show it.
  useEffect(() => {
    if (currency) return;
    resolveCurrency()
      .then((r) => { setGeoCurrency(r.currency); setGeoCountry(r.country); })
      .catch(() => {});
  }, [currency]);

  function pickRegion(country: string) {
    setRegionChoice(country);
    setShowRegion(false);
    onRegionChange?.(country);
  }

  // Launch offer: the badge on the yearly option shows only while
  // the server says an offer is active, and its text follows the
  // admin-set discount (months_free, or percent for a percent-off
  // offer) — never a hardcoded "First month free".
  useEffect(() => {
    fetchActiveOffers()
      .then((offers) => {
        const o = offers.find((x) => x.kind === 'first_yearly_month_free' || x.kind === 'first_yearly_percent_off');
        setOfferActive(!!o);
        if (!o) { setOfferLabel(undefined); return; }
        if (o.kind === 'first_yearly_percent_off' && o.percent) {
          setOfferLabel(`${o.percent}% off your first year`);
        } else {
          const months = o.months_free ?? 1;
          setOfferLabel(`First ${months} month${months > 1 ? 's' : ''} free on your first year`);
        }
      })
      .catch(() => setOfferActive(false));
  }, []);

  // Force monthly when yearly becomes unavailable (e.g. the admin
  // switched every plan's yearly billing off).
  useEffect(() => {
    if (!yearlyAvailable && billing === 'yearly') {
      setBilling('monthly');
      onBillingChange?.('monthly');
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [yearlyAvailable]);

  function changeBilling(b: Billing) {
    setBilling(b);
    onBillingChange?.(b);
  }

  function dashboardCta(plan: Plan) {
    if (!plan.is_active) {
      return (
        <button type="button" disabled className="btn-outline w-full justify-center">
          Disabled
        </button>
      );
    }
    if (plan.slug === currentSlug && billing === currentBilling) {
      return (
        <button type="button" disabled className="btn-outline w-full justify-center">
          Current plan
        </button>
      );
    }
    // A "contact" plan is never checked out: it goes to the
    // contact form, never to payment.
    if (plan.pricing_mode === 'contact') {
      return (
        <a href={`/contact?plan=${plan.slug}`} className="btn-brand w-full justify-center">
          Contact us
        </a>
      );
    }
    if (plan.slug === currentSlug) {
      return (
        <button type="button" className="btn-brand w-full justify-center" onClick={() => onSelect?.(plan.slug)}>
          Switch to {billing === 'yearly' ? 'yearly' : 'monthly'}
        </button>
      );
    }
    const higher = current
      ? (monthlyMinor(plan, shownCurrency) ?? 0) > (monthlyMinor(current, shownCurrency) ?? 0)
      : (monthlyMinor(plan, shownCurrency) ?? 0) > 0;
    const selected = plan.slug === selectedSlug;
    return (
      <button
        type="button"
        className={`${selected ? 'btn-brand' : 'btn-outline'} w-full justify-center`}
        onClick={() => onSelect?.(plan.slug)}
      >
        {higher ? 'Upgrade' : 'Downgrade'}
      </button>
    );
  }

  function publicCta(plan: Plan) {
    const label = plan.pricing_mode === 'contact'
      ? 'Contact us'
      : isFreePlan(plan)
        ? 'Create free account'
        : `Choose ${plan.name}`;
    const selected = plan.slug === publicSelected;
    if (!plan.is_active) {
      return (
        <button
          type="button"
          className="btn-brand w-full justify-center"
          onClick={() => setDisabledMsg('This plan is disabled. Please choose another plan.')}
        >
          {label}
        </button>
      );
    }
    // A "contact" plan goes straight to the contact form, never to
    // checkout and never through the plan-select step.
    if (plan.pricing_mode === 'contact') {
      return (
        <a href={`/contact?plan=${plan.slug}`} className="btn-brand w-full justify-center">
          Contact us
        </a>
      );
    }
    return (
      <button
        type="button"
        className={`${selected ? 'btn-brand' : 'btn-outline'} w-full justify-center`}
        onClick={() => setPublicSelected(plan.slug)}
      >
        {label}
      </button>
    );
  }

  const publicSelectedPlan = mode === 'public'
    ? plans.find((p) => p.slug === publicSelected) ?? null
    : null;
  // The sale total for the selected plan (yearly: the full-year
  // total; monthly: the monthly price) — the sticky bar must show
  // the same server price the checkout will charge.
  const publicSelectedSale = publicSelectedPlan ? saleFor(publicSelectedPlan.slug) : null;
  const publicSelectedSaleTotal = publicSelectedSale
    ? (billing === 'yearly' ? publicSelectedSale.sale_total_minor : publicSelectedSale.sale_minor)
    : null;

  return (
    <div>
      <BillingToggle billing={billing} onChange={changeBilling} savePct={savePct} yearlyAvailable={yearlyAvailable} pay10Get12={pay10Get12} offerActive={offerActive} offerLabel={offerLabel} />
      {mode === 'public' && (
        <p className="mt-3 text-center text-sm text-faint">
          Prices in {shownCurrency === 'INR' ? '₹ (INR)' : '$ (USD)'}.{' '}
          <button type="button" className="underline" onClick={() => setShowRegion((v) => !v)}>
            Change region
          </button>
          {showRegion && (
            <span className="ml-2 inline-flex gap-2">
              <button type="button" className="underline" onClick={() => pickRegion('IN')}>India (₹)</button>
              <button type="button" className="underline" onClick={() => pickRegion('US')}>Outside India ($)</button>
              <button type="button" className="underline" onClick={() => { clearRegionChoice(); setShowRegion(false); onRegionChange?.(''); }}>Auto-detect</button>
            </span>
          )}
        </p>
      )}
      {disabledMsg && (
        <p role="alert" className="alert-bad mx-auto mt-4 w-fit">
          {disabledMsg}
        </p>
      )}
      <div className="mt-6 grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-4">
        {plans.map((plan) => {
          const sale = saleFor(plan.slug);
          return (
            <PlanCard
              key={plan.slug}
              plan={plan}
              currency={shownCurrency}
              billing={billing}
              isCurrent={plan.slug === currentSlug}
              isSelected={mode === 'dashboard' ? plan.slug === selectedSlug : plan.slug === publicSelected}
              salePrice={sale ? { saleMinor: sale.sale_minor, saleTotalMinor: sale.sale_total_minor, percent: sale.percent } : null}
              cta={mode === 'dashboard' ? dashboardCta(plan) : publicCta(plan)}
            />
          );
        })}
      </div>

      {publicSelectedPlan && (
        <StickyPayBar
          planName={publicSelectedPlan.name}
          totalLabel={
            publicSelectedPlan.pricing_mode === 'contact'
              ? 'Custom pricing'
              : isFreePlan(publicSelectedPlan)
                ? 'Free'
                : formatMoney(planTotal(publicSelectedPlan, billing, shownCurrency, publicSelectedSaleTotal), shownCurrency)
          }
          disabled={false}
          busy={false}
          onPay={() => {}}
          actionLabel={publicSelectedPlan.pricing_mode === 'contact' ? 'Contact us' : 'Continue'}
          actionHref={publicSelectedPlan.pricing_mode === 'contact' ? `/contact?plan=${publicSelectedPlan.slug}` : '/register'}
        />
      )}
    </div>
  );
}
