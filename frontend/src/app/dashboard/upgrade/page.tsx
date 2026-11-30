'use client';
import { useEffect, useMemo, useState } from 'react';
import {
  fetchPlans, fetchSubscription, fetchPaymentGateways, createPaymentOrder, fetchPaymentOrder,
  finalizePaymentOrder, fetchMyBetaFeatures, resolveCurrency,
  fetchActiveOffers, fetchBillingMe, loadRazorpayCheckout, subscribeBilling, verifyBillingCheckout,
  adminMe,
  type BillingMe, type Plan, type SubscriptionInfo, type PaymentGatewayInfo, type PaymentOrderResult, type BetaFeature,
} from '@/lib/api';
import PricingGrid from '@/components/pricing/PricingGrid';
import OrderSummary from '@/components/pricing/OrderSummary';
import StickyPayBar from '@/components/pricing/StickyPayBar';
import CompareTable from '@/components/pricing/CompareTable';
import FaqAccordion from '@/components/pricing/FaqAccordion';
import PricingCta from '@/components/pricing/PricingCta';
import { FlashSaleBanner, salePriceFor, useFlashSale } from '@/components/FlashSaleBanner';
import { formatMoney, isFreePlan, planTotal, type Billing, type Currency } from '@/components/pricing/pricing-utils';

/** Upgrade / pay for a plan — SERVER-ONLY pricing. The page only
 *  displays prices the server returns (plans + order responses) and
 *  only sends plan_slug + gateway + billing to the server. It never
 *  computes, sends or trusts an amount, price, currency or discount
 *  from the client. One fresh Idempotency-Key is generated per
 *  checkout attempt and reused only when retrying that same attempt.
 *  Real payments: the user is charged the amount shown, and the plan
 *  activates only after a verified payment — never from this page.
 *
 *  Gateways shown are only the ones that are configured AND enabled
 *  AND accept the user's currency (India/INR: the INR gateways;
 *  international/USD: Stripe + PayPal). */
export default function UpgradePage() {
  const [plans, setPlans] = useState<Plan[] | null>(null);
  const [sub, setSub] = useState<SubscriptionInfo | null>(null);
  const [gateways, setGateways] = useState<PaymentGatewayInfo[] | null>(null);
  const [billing, setBilling] = useState<Billing>('monthly');
  const [currency, setCurrency] = useState<Currency>('INR');
  const [isAdmin, setIsAdmin] = useState(false);
  const [planSlug, setPlanSlug] = useState('');
  const [gateway, setGateway] = useState('');
  const [phone, setPhone] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [attemptKey, setAttemptKey] = useState('');
  const [order, setOrder] = useState<PaymentOrderResult | null>(null);
  const [orderStatus, setOrderStatus] = useState('');
  const [betaFeatures, setBetaFeatures] = useState<BetaFeature[] | null>(null);
  const [offerActive, setOfferActive] = useState(false);
  const [billingMe, setBillingMe] = useState<BillingMe | null>(null);
  const [subscribeBusy, setSubscribeBusy] = useState(false);
  const [subscribeStatus, setSubscribeStatus] = useState<'idle' | 'checkout' | 'activating' | 'active' | 'failed'>('idle');
  const [subscribeMsg, setSubscribeMsg] = useState('');
  // The live flash sale (server-computed prices). Called here, at
  // the top, before any early return — hooks must run every render.
  const flashSale = useFlashSale();

  // Launch offer: the order summary shows the "first month free"
  // hint while the server says an offer is active. The offer itself
  // is applied server-side at order creation — this only decides
  // whether the hint is shown.
  useEffect(() => {
    fetchActiveOffers()
      .then((offers) => setOfferActive(offers.some((o) => o.kind === 'first_yearly_month_free')))
      .catch(() => setOfferActive(false));
  }, []);

  useEffect(() => {
    // Beta features are a separate, best-effort load: a failure here
    // must never block the plans. Only features this user actually
    // gets are returned — anything else is simply not shown.
    (async () => {
      try {
        setBetaFeatures(await fetchMyBetaFeatures());
      } catch {
        setBetaFeatures([]);
      }
    })();
  }, []);

  // Currency + plans resolve together: the single resolver
  // (locked country > region choice > IP geo > timezone > INR)
  // picks the currency, and the plans are fetched FOR that
  // country — the server nulls the other currency's prices, so
  // the page can only ever show this currency.
  useEffect(() => {
    (async () => {
      try {
        const resolved = await resolveCurrency();
        setCurrency(resolved.currency);
        const [p, s, g] = await Promise.all([fetchPlans(resolved.country), fetchSubscription(), fetchPaymentGateways()]);
        setPlans(p);
        setSub(s);
        setGateways(g);
        setPlanSlug(s.plan_slug || 'starter');
        // Razorpay subscription state (tolerant — a failure here
        // must never block the plans).
        try {
          setBillingMe(await fetchBillingMe());
        } catch {
          setBillingMe(null);
        }
      } catch (e) {
        setError(e instanceof Error ? e.message : 'Could not load plans.');
      }
    })();
  }, []);

  // Admin-only: the "no gateway configured" help line is shown only
  // to an admin. A best-effort adminMe() — a 401 just means "not an
  // admin" and is not an error.
  useEffect(() => {
    adminMe().then(() => setIsAdmin(true)).catch(() => setIsAdmin(false));
  }, []);

  // Return from PayPal / PhonePe: the server captures the payment
  // (PayPal) or checks its status (PhonePe) and activates the plan
  // exactly once — the same as a webhook. The order id is carried
  // in the return URL the server built at checkout.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const orderId = params.get('order_id') ?? '';
    if (!orderId || (!params.has('paypal') && !params.has('phonepe'))) return;
    (async () => {
      setBusy(true);
      try {
        const res = await finalizePaymentOrder(orderId);
        setOrderStatus(res.order.status);
        setMessage(res.activated
          ? 'Payment confirmed — your plan is now active.'
          : 'Payment was already processed — your plan status is unchanged.');
      } catch (e) {
        setError(e instanceof Error ? e.message : 'Could not confirm the payment.');
      }
      setBusy(false);
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Only gateways that are configured AND enabled AND accept the
  // user's currency are ever offered. Unconfigured or disabled
  // gateways are not listed at all.
  const availableGateways = useMemo(
    () => (gateways ?? []).filter((g) => g.configured && g.enabled !== false && g.currencies.includes(currency)),
    [gateways, currency],
  );

  // Keep the picked gateway valid as the list changes (currency
  // resolving, admin toggling a gateway off). Defaults to the first
  // available gateway.
  useEffect(() => {
    if (!gateways) return;
    if (!availableGateways.some((g) => g.gateway === gateway)) {
      setGateway(availableGateways[0]?.gateway ?? '');
    }
  }, [availableGateways, gateway, gateways]);

  function pickPlan(slug: string) {
    setPlanSlug(slug);
    setOrder(null);
    setOrderStatus('');
    setAttemptKey(''); // a different plan is a new attempt — fresh key
    setError('');
    setMessage('');
  }

  function pickGateway(gw: string) {
    setGateway(gw);
    setOrder(null);
    setOrderStatus('');
    setAttemptKey('');
    setError('');
    setMessage('');
  }

  function pickBilling(b: Billing) {
    setBilling(b);
    setOrder(null);
    setOrderStatus('');
    setAttemptKey('');
    setError('');
    setMessage('');
  }

  async function checkout(reuseKey: boolean) {
    if (!planSlug || !gateway) return;
    // A disabled plan is still listed, but the upgrade click must say
    // so plainly. The server enforces the same rule (payments.py).
    const sel = (plans ?? []).find((p) => p.slug === planSlug) ?? null;
    if (sel && !sel.is_active) {
      setError('This plan is disabled. Please choose another plan.');
      setMessage('');
      return;
    }
    // A "contact" plan is never checked out — it goes to the
    // contact form. The server refuses such orders too.
    if (sel && sel.pricing_mode === 'contact') {
      setError('This plan is sold by talking to us — please use the contact form instead of checkout.');
      setMessage('');
      return;
    }
    setBusy(true); setError(''); setMessage('');
    // One key per attempt: fresh on a new attempt, same key on retry.
    const key = reuseKey && attemptKey ? attemptKey : crypto.randomUUID();
    if (!reuseKey || !attemptKey) setAttemptKey(key);
    try {
      const result = await createPaymentOrder(gateway, planSlug, billing, key, phone || undefined);
      setOrder(result);
      setOrderStatus(result.order.status);
      setMessage(result.fallback_used
        ? `Your picked gateway (${result.requested_gateway}) was not available, so the order was placed with ${result.gateway_used} instead. You will be charged the amount shown. The plan activates only after a verified payment.`
        : 'Order created. You will be charged the amount shown. The plan activates only after a verified payment.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Checkout failed.');
    }
    setBusy(false);
  }

  /** Subscribe with Razorpay (auto-renew): create the subscription
   *  server-side, open Razorpay Checkout with the subscription id,
   *  verify the checkout, then poll /billing/me until the webhook
   *  activates the plan ("Activating your plan..."). The plan is
   *  granted only by the webhook — never by this page. */
  async function subscribeWithRazorpay() {
    if (!planSlug) return;
    setSubscribeBusy(true);
    setSubscribeStatus('checkout');
    setSubscribeMsg('');
    setError('');
    try {
      const sub = await subscribeBilling(planSlug, billing);
      const Razorpay = await loadRazorpayCheckout();
      if (!Razorpay) throw new Error('Razorpay Checkout could not be loaded. Please try again.');
      const rzp = new Razorpay({
        key: sub.key_id,
        subscription_id: sub.razorpay_subscription_id,
        name: 'ShortSage',
        description: `${selected?.name ?? planSlug} — ${billing} subscription (auto-renews)`,
        handler: async (resp: { razorpay_payment_id: string; razorpay_subscription_id: string; razorpay_signature: string }) => {
          try {
            await verifyBillingCheckout(resp.razorpay_payment_id, resp.razorpay_subscription_id, resp.razorpay_signature);
            setSubscribeStatus('activating');
            setSubscribeMsg('Payment received, activating your plan...');
            // Poll until the webhook activates the subscription
            // (up to ~30s); a slow webhook just means waiting longer.
            let active = false;
            for (let i = 0; i < 15; i++) {
              await new Promise((r) => setTimeout(r, 2000));
              try {
                const me = await fetchBillingMe();
                setBillingMe(me);
                if (me.subscription?.status === 'active' && me.plan_slug === planSlug) {
                  active = true;
                  break;
                }
              } catch {
                /* keep polling */
              }
            }
            if (active) {
              setSubscribeStatus('active');
              setSubscribeMsg('Your plan is now active — it renews automatically.');
            } else {
              setSubscribeStatus('activating');
              setSubscribeMsg('Payment received — activation is taking longer than usual. Check your profile in a moment; the plan activates once the payment is confirmed.');
            }
          } catch (e) {
            setSubscribeStatus('failed');
            setSubscribeMsg(e instanceof Error ? e.message : 'Could not verify the payment. Please try again.');
          }
          setSubscribeBusy(false);
        },
        modal: { ondismiss: () => { setSubscribeBusy(false); if (subscribeStatus === 'checkout') setSubscribeStatus('idle'); } },
      });
      rzp.open();
    } catch (e) {
      setSubscribeStatus('failed');
      setSubscribeMsg(e instanceof Error ? e.message : 'Could not start the subscription. Please try again.');
      setSubscribeBusy(false);
    }
  }

  async function refreshOrder() {
    if (!order) return;
    setBusy(true); setError('');
    try {
      const o = await fetchPaymentOrder(order.order.order_id);
      setOrderStatus(o.status);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not refresh the order.');
    }
    setBusy(false);
  }

  if (!plans || !sub || !gateways) {
    return (
      <div className="pb-24 md:pb-0">
        <h1 className="page-title">Upgrade plan</h1>
        {error
          ? <p role="alert" className="alert-bad mt-4">{error}</p>
          : <p className="text-muted mt-4">Loading plans…</p>}
      </div>
    );
  }

  const selected = plans.find((p) => p.slug === planSlug) ?? null;
  const isFree = selected !== null && isFreePlan(selected);
  const isContact = selected !== null && selected.pricing_mode === 'contact';
  const isCurrent = selected !== null && sub.plan_slug === selected.slug && sub.billing === billing;
  const canPay = selected !== null && !isFree && !isContact && !isCurrent && selected.is_active
    && availableGateways.length > 0 && gateway !== '';
  // The live flash sale: the summary and the sticky bar show the
  // server's sale price for the selected plan + billing; the
  // checkout charges the same server price.
  const selectedSale = selected ? salePriceFor(flashSale, selected.slug, billing, currency) : null;
  const selectedSaleTotal = selectedSale
    ? (billing === 'yearly' ? selectedSale.sale_total_minor : selectedSale.sale_minor)
    : null;
  const totalLabel = selected
    ? (isContact ? 'Custom pricing' : isFree ? 'Free' : formatMoney(planTotal(selected, billing, currency, selectedSaleTotal), currency))
    : '';

  return (
    <div className="pb-24 md:pb-0">
      <div className="pricing-section rounded-2xl p-4 sm:p-6">
        <h1 className="page-title">Upgrade plan</h1>
        <p className="lede mt-1">Start free. Upgrade when you need more.</p>
        <p className="text-muted mt-1 text-sm">
          Your plan gives you a set number of processing minutes each week. Unused minutes do not roll over — weekly minutes reset
          at the start of your billing-anchored week.
        </p>
        <p className="text-muted mt-1 text-sm">
          Your current plan is <strong>{sub.plan_name}</strong>
          {sub.billing ? ` (${sub.billing})` : ''}. Prices below come from the server — what you pay is decided by the server, never by this page.
        </p>

        {error && <p role="alert" className="alert-bad mt-4">{error}</p>}
        {message && <p role="status" className="alert-ok mt-4">{message}</p>}

        <div className="mt-6">
          <PricingGrid
            plans={plans}
            currency={currency}
            mode="dashboard"
            currentSlug={sub.plan_slug}
            currentBilling={sub.billing}
            selectedSlug={planSlug}
            onSelect={pickPlan}
            onBillingChange={pickBilling}
          />
        </div>

        {(betaFeatures ?? []).length > 0 && (
          <section className="pricing-card mt-6 p-6" aria-label="Beta features you are testing">
            <h2 className="section-title">Beta features you&rsquo;re testing</h2>
            <p className="text-muted mt-1 text-sm">
              Early access to features still being tried out. A feature marked Beta is still being tested;
              one without the badge has been released to everyone.
            </p>
            <ul className="mt-4 space-y-3">
              {betaFeatures!.map((f) => (
                <li key={f.id} className="rounded-[10px] border border-[color:var(--ss-line)] bg-[color:var(--ss-raised)] p-4">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold">{f.name}</span>
                    {f.status === 'beta' && (
                      <span className="chip chip-brand">Beta</span>
                    )}
                  </div>
                  {f.description && <p className="text-muted mt-1 text-sm">{f.description}</p>}
                </li>
              ))}
            </ul>
          </section>
        )}

        {isContact ? (
          <div className="pricing-card mt-6 p-6" id="contact-section">
            <h2 className="section-title">Talk to us</h2>
            <p className="text-muted mt-2 text-sm">
              {selected?.name} is custom-priced for agencies, teams and high-volume creators — there is no checkout
              for this plan. Tell us how much video you process and we will reply within 1 to 2 working days.
            </p>
            <a href={`/contact?plan=${selected?.slug ?? 'business'}`} className="btn-brand mt-5 inline-flex justify-center">
              Contact us
            </a>
          </div>
        ) : (
        <div className="pricing-card mt-6 p-6" id="payment-section">
          <h2 className="section-title">Pay with</h2>
          {availableGateways.length === 0 ? (
            <div className="mt-3">
              <p className="text-muted text-sm">Payments are opening soon.</p>
              {isAdmin && (
                <p className="text-warn mt-1 text-sm">No payment gateway is enabled and configured for {currency} yet — add gateway keys in /handrika/payments and switch the gateway on.</p>
              )}
            </div>
          ) : (
            <div className="mt-3 space-y-2" role="radiogroup" aria-label="Payment gateway">
              {availableGateways.map((g) => (
                <label key={g.gateway} className="flex cursor-pointer items-start gap-3 rounded-[10px] border border-[color:var(--ss-line)] p-3 text-sm hover:border-[color:var(--ss-accent)]">
                  <input
                    type="radio"
                    name="gateway"
                    value={g.gateway}
                    checked={gateway === g.gateway}
                    onChange={() => pickGateway(g.gateway)}
                    className="mt-1 accent-[color:var(--ss-accent)]"
                  />
                  <span>
                    <strong>{g.name}</strong>
                    <span className="text-muted"> — {g.currencies.join(', ')}</span>
                  </span>
                </label>
              ))}
            </div>
          )}

          {gateway === 'easybuzz' && (
            <div className="mt-4">
              <label className="field-label" htmlFor="upgrade-phone">Phone number (required by Easybuzz)</label>
              <input
                id="upgrade-phone"
                className="field"
                type="tel"
                value={phone}
                onChange={(e) => setPhone(e.target.value)}
                placeholder="10-digit mobile number"
                autoComplete="tel"
              />
              <p className="text-faint mt-1 text-xs">Easybuzz needs a phone number to start the payment. It is sent to the server only — never used for pricing.</p>
            </div>
          )}

          <div className="mt-5">
            <OrderSummary plan={selected} billing={billing} currency={currency} order={order} offerActive={offerActive} saleMinor={selectedSale?.sale_minor ?? null} saleTotalMinor={selectedSaleTotal} />
          </div>

          {currency === 'INR' && billingMe?.razorpay_configured && selected && !isFree && !isContact && !isCurrent && (
            <h3 className="mt-5 text-sm font-semibold">Choose how to pay</h3>
          )}
          {currency === 'INR' && billingMe?.razorpay_configured && selected && !isFree && !isContact && !isCurrent && (
            <div className="mt-3 rounded-[10px] border border-[color:var(--ss-line)] p-4">
              <p className="text-sm font-semibold">Option 1 — Auto-pay (auto-renews)</p>
              <p className="text-muted mt-1 text-sm">
                Your plan renews automatically. You can cancel anytime. Banks may send a notice before each charge.
              </p>
              <button
                type="button"
                className="btn-brand mt-3"
                disabled={subscribeBusy || subscribeStatus === 'active'}
                onClick={subscribeWithRazorpay}
              >
                {subscribeBusy
                  ? (subscribeStatus === 'activating' ? 'Activating your plan…' : 'Opening Razorpay…')
                  : subscribeStatus === 'active'
                    ? 'Subscribed — plan active'
                    : `Subscribe to ${selected.name} (${billing})`}
              </button>
              {subscribeMsg && (
                <p role="status" className={`mt-2 text-sm ${subscribeStatus === 'failed' ? 'text-red-300' : 'text-[var(--ss-muted)]'}`}>
                  {subscribeMsg}
                  {subscribeStatus === 'failed' && (
                    <button type="button" className="ml-2 underline" onClick={subscribeWithRazorpay}>Try again</button>
                  )}
                </p>
              )}
            </div>
          )}
          {currency === 'INR' && billingMe && !billingMe.razorpay_configured && selected && !isFree && !isContact && (
            <p className="text-muted mt-5 text-sm">Razorpay subscriptions are opening soon — the one-time payment options above still work.</p>
          )}

          {selected && !selected.is_active && (
            <p role="alert" className="alert-bad mt-5">This plan is disabled. Please choose another plan.</p>
          )}
          {selected && !isFree && !isCurrent && (
            <div className="mt-3 rounded-[10px] border border-[color:var(--ss-line)] p-4">
              <p className="text-sm font-semibold">
                {currency === 'INR' && billingMe?.razorpay_configured ? 'Option 2 — One-time payment' : 'One-time payment'}
              </p>
              <p className="text-muted mt-1 text-sm">
                Pay once for this {billing} period. No auto-renewal — buy again when it ends.
              </p>
              <button id="checkout-pay" className="btn-brand mt-3" onClick={() => checkout(false)} disabled={busy || !canPay}>
                {busy ? 'Creating order…' : `Pay for ${selected.name} (${billing})`}
              </button>
            </div>
          )}
          {selected && isFree && !isCurrent && (
            <p className="text-muted mt-5 text-sm">The {selected.name} plan is free — no payment needed.</p>
          )}
          {selected && isCurrent && (
            <p className="text-muted mt-5 text-sm">This is your current plan. Pick a different plan — or the other billing period above — to change it.</p>
          )}
          {order && (
            <div className="mt-5 rounded-[10px] border border-[color:var(--ss-line)] p-4">
              <p className="text-sm font-semibold">Order {order.order.order_id}</p>
              <p className="text-muted mt-1 text-sm">
                Amount (from the server): <strong>{order.order.amount_major} {order.order.currency}</strong>
                {' · '}Status: <strong>{orderStatus || order.order.status}</strong>
                {' · '}Gateway: {order.gateway_used ?? order.order.gateway}
              </p>
              {order.fallback_used && (
                <p className="text-warn mt-1 text-sm">
                  Your picked gateway ({order.requested_gateway}) was not available, so this order was placed with {order.gateway_used} instead.
                </p>
              )}
              {order.order.gateway_order_id && (
                <p className="text-faint mt-1 text-xs">Gateway order: {order.order.gateway_order_id}</p>
              )}
              {(typeof order.checkout.approve_url === 'string' || typeof order.checkout.redirect_url === 'string' || typeof order.checkout.pay_url === 'string') && (
                <p className="mt-3">
                  <a
                    className="btn-brand inline-block"
                    href={String(order.checkout.approve_url ?? order.checkout.redirect_url ?? order.checkout.pay_url)}
                    target="_blank"
                    rel="noreferrer"
                  >
                    Continue to payment
                  </a>
                </p>
              )}
              <p className="text-faint mt-2 text-xs">You will be charged the amount shown. The plan activates only after a verified payment. If the payment page did not open or the submit failed, press “Try again” — it reuses the same order instead of creating a second one.</p>
              <div className="mt-3 flex gap-2">
                <button type="button" className="btn-outline" onClick={() => checkout(true)} disabled={busy}>Try again (same order)</button>
                <button type="button" className="btn-outline" onClick={refreshOrder} disabled={busy}>Refresh order status</button>
              </div>
            </div>
          )}
        </div>
        )}
      </div>

      <CompareTable plans={plans} />
      <FaqAccordion plans={plans} gateways={gateways ?? []} />
      <PricingCta mode="dashboard" />

      {selected && isContact && !isCurrent && (
        <StickyPayBar
          planName={selected.name}
          totalLabel={totalLabel}
          disabled={false}
          busy={false}
          onPay={() => {}}
          actionLabel="Contact us"
          actionHref={`/contact?plan=${selected.slug}`}
        />
      )}
      {selected && !isFree && !isContact && !isCurrent && (
        <StickyPayBar
          planName={`${selected.name} (${billing})`}
          totalLabel={totalLabel}
          disabled={!canPay}
          busy={busy}
          onPay={() => checkout(false)}
        />
      )}
    </div>
  );
}
