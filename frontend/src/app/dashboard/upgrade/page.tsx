'use client';
import { useEffect, useState } from 'react';
import {
  fetchPlans, fetchSubscription, fetchPaymentGateways, createPaymentOrder, fetchPaymentOrder,
  finalizePaymentOrder, fetchMyBetaFeatures,
  type Plan, type SubscriptionInfo, type PaymentGatewayInfo, type PaymentOrderResult, type BetaFeature,
} from '@/lib/api';

/** Upgrade / pay for a plan — SERVER-ONLY pricing. The page only
 *  displays prices the server returns (plans + order responses) and
 *  only sends plan_slug + gateway + billing to the server. It never
 *  computes, sends or trusts an amount, price, currency or discount
 *  from the client. One fresh Idempotency-Key is generated per
 *  checkout attempt and reused only when retrying that same attempt.
 *  Test/sandbox mode only: no real payment is taken here. */
export default function UpgradePage() {
  const [plans, setPlans] = useState<Plan[] | null>(null);
  const [sub, setSub] = useState<SubscriptionInfo | null>(null);
  const [gateways, setGateways] = useState<PaymentGatewayInfo[] | null>(null);
  const [billing, setBilling] = useState<'monthly' | 'yearly'>('monthly');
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

  useEffect(() => {
    (async () => {
      try {
        const [p, s, g] = await Promise.all([fetchPlans(), fetchSubscription(), fetchPaymentGateways()]);
        setPlans(p);
        setSub(s);
        setGateways(g);
        const current = s.plan_slug || 'starter';
        setPlanSlug(current);
        const firstConfigured = g.find((x) => x.configured);
        if (firstConfigured) setGateway(firstConfigured.gateway);
      } catch (e) {
        setError(e instanceof Error ? e.message : 'Could not load plans.');
      }
    })();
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

  function pickBilling(b: 'monthly' | 'yearly') {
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
    if (sel && !sel.enabled) {
      setError('This plan is disabled. Please choose another plan.');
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
        ? `Your picked gateway (${result.requested_gateway}) was not available, so the order was placed with ${result.gateway_used} instead. Test mode — no real payment is taken. The plan activates only after a verified payment.`
        : 'Order created. Test mode — no real payment is taken. The plan activates only after a verified payment.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Checkout failed.');
    }
    setBusy(false);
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

  function priceLine(plan: Plan): string {
    if (billing === 'yearly' && plan.yearly_enabled) {
      return `₹${plan.yearly_monthly_inr} / $${plan.yearly_monthly_usd} per month, billed yearly (₹${plan.yearly_total_inr} / $${plan.yearly_total_usd})`;
    }
    return `₹${plan.price_inr} / $${plan.price_usd} per month`;
  }

  if (!plans || !sub || !gateways) {
    return (
      <div>
        <h1 className="text-2xl font-bold md:text-3xl">Upgrade plan</h1>
        {error
          ? <p role="alert" className="mt-4 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>
          : <p className="mt-4 text-gray-400">Loading plans…</p>}
      </div>
    );
  }

  const selected = plans.find((p) => p.slug === planSlug) ?? null;
  const isFree = selected !== null && selected.price_inr === 0 && selected.price_usd === 0;
  const isCurrent = selected !== null && sub.plan_slug === selected.slug && sub.billing === billing;
  const configuredGateways = gateways.filter((g) => g.configured);
  const selectedGateway = gateways.find((g) => g.gateway === gateway) ?? null;

  return (
    <div>
      <h1 className="text-2xl font-bold md:text-3xl">Upgrade plan</h1>
      <p className="mt-1 text-gray-400">
        Your current plan is <strong className="text-gray-200">{sub.plan_name}</strong>
        {sub.billing ? ` (${sub.billing})` : ''}. Prices below come from the server — what you pay is decided by the server, never by this page.
      </p>

      {error && <p role="alert" className="mt-4 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-4 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <div className="mt-6 flex gap-2" role="group" aria-label="Billing period">
        <button type="button" onClick={() => pickBilling('monthly')} className={billing === 'monthly' ? 'btn-primary' : 'btn-ghost'} aria-pressed={billing === 'monthly'}>Monthly</button>
        <button type="button" onClick={() => pickBilling('yearly')} className={billing === 'yearly' ? 'btn-primary' : 'btn-ghost'} aria-pressed={billing === 'yearly'}>
          Yearly{plans.some((p) => p.yearly_enabled && p.yearly_discount_pct > 0) ? ` — save up to ${Math.max(...plans.map((p) => p.yearly_discount_pct))}%` : ''}
        </button>
      </div>

      <div className="mt-4 grid gap-4 md:grid-cols-2 lg:grid-cols-4">
        {plans.map((plan) => {
          const active = plan.slug === planSlug;
          const current = sub.plan_slug === plan.slug;
          return (
            <button
              key={plan.slug}
              type="button"
              onClick={() => pickPlan(plan.slug)}
              aria-pressed={active}
              className={`card p-5 text-left transition ${active ? 'border-[#7C3AED] ring-1 ring-[#7C3AED]' : 'hover:border-[#7C3AED]/60'} ${plan.enabled ? '' : 'opacity-60'}`}
            >
              <p className="font-semibold text-white">{plan.name}{current ? ' (current)' : ''}{!plan.enabled && (
                <span className="ml-2 rounded-full bg-gray-600 px-2 py-0.5 align-middle text-[11px] font-semibold text-white">Disabled</span>
              )}</p>
              <p className="mt-2 text-lg font-bold text-white">{priceLine(plan)}</p>
              {billing === 'yearly' && plan.yearly_enabled && plan.yearly_discount_pct > 0 && (
                <p className="mt-1 text-xs font-semibold text-green-300">Save {plan.yearly_discount_pct}% with yearly billing</p>
              )}
              <p className="mt-2 text-sm text-gray-400">{plan.minutes_monthly} min / month · {plan.clips_per_month} clips / month</p>
              <p className="mt-1 text-sm text-gray-400">Up to {plan.clips_per_video} clips per video · {plan.quality}</p>
              {(plan.features ?? []).slice(0, 3).map((f) => (
                <p key={f} className="mt-1 text-xs text-gray-500">• {f}</p>
              ))}
            </button>
          );
        })}
      </div>

      {(betaFeatures ?? []).length > 0 && (
        <section className="card mt-6 p-6" aria-label="Beta features you are testing">
          <h2 className="text-lg font-semibold">Beta features you&rsquo;re testing</h2>
          <p className="mt-1 text-sm text-gray-400">
            Early access to features still being tried out. A feature marked Beta is still being tested;
            one without the badge has been released to everyone.
          </p>
          <ul className="mt-4 space-y-3">
            {betaFeatures!.map((f) => (
              <li key={f.id} className="rounded-lg border border-white/10 bg-white/[0.03] p-4">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold text-white">{f.name}</span>
                  {f.status === 'beta' && (
                    <span className="rounded-full bg-violet-600 px-2 py-0.5 text-[11px] font-semibold text-white">Beta</span>
                  )}
                </div>
                {f.description && <p className="mt-1 text-sm text-gray-400">{f.description}</p>}
              </li>
            ))}
          </ul>
        </section>
      )}

      <div className="card mt-6 p-6">
        <h2 className="text-lg font-semibold">Pay with</h2>
        {configuredGateways.length === 0 && (
          <p className="mt-2 text-sm text-amber-300">No payment gateway is configured yet — the admin needs to add gateway keys in the admin panel before anyone can pay.</p>
        )}
        <div className="mt-3 space-y-2">
          {gateways.map((g) => (
            <label key={g.gateway} className={`flex items-start gap-3 rounded-lg border p-3 text-sm ${g.configured ? 'border-[#262B3D] cursor-pointer' : 'border-[#262B3D] opacity-60'}`}>
              <input
                type="radio"
                name="gateway"
                value={g.gateway}
                checked={gateway === g.gateway}
                disabled={!g.configured}
                onChange={() => pickGateway(g.gateway)}
                className="mt-1"
              />
              <span>
                <strong>{g.name}</strong>
                <span className="text-gray-400"> — {g.currencies.join(', ')}{g.configured ? '' : ' · not configured'}</span>
              </span>
            </label>
          ))}
        </div>

        {gateway === 'easybuzz' && (
          <div className="mt-3">
            <label className="label" htmlFor="upgrade-phone">Phone number (required by Easybuzz)</label>
            <input
              id="upgrade-phone"
              className="input"
              type="tel"
              value={phone}
              onChange={(e) => setPhone(e.target.value)}
              placeholder="10-digit mobile number"
              autoComplete="tel"
            />
            <p className="mt-1 text-xs text-gray-500">Easybuzz needs a phone number to start the payment. It is sent to the server only — never used for pricing.</p>
          </div>
        )}

        {selected && !selected.enabled && (
          <p role="alert" className="mt-5 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">This plan is disabled. Please choose another plan.</p>
        )}
        {selected && !isFree && !isCurrent && (
          <button id="checkout-pay" className="btn-primary mt-5" onClick={() => checkout(false)} disabled={busy || !gateway || !selectedGateway?.configured}>
            {busy ? 'Creating order…' : `Pay for ${selected.name} (${billing})`}
          </button>
        )}
        {selected && isFree && (
          <p className="mt-5 text-sm text-gray-300">The {selected.name} plan is free — no payment needed.</p>
        )}
        {selected && isCurrent && (
          <p className="mt-5 text-sm text-gray-300">This is your current plan{ billing === sub.billing ? '' : ' — pick the other billing period above to switch billing'}. Pick a different plan to upgrade.</p>
        )}
        {order && (
          <div className="mt-5 rounded-lg border border-[#262B3D] p-4">
            <p className="text-sm font-semibold text-white">Order {order.order.order_id}</p>
            <p className="mt-1 text-sm text-gray-300">
              Amount (from the server): <strong className="text-white">{order.order.amount_major} {order.order.currency}</strong>
              {' · '}Status: <strong className="text-white">{orderStatus || order.order.status}</strong>
              {' · '}Gateway: {order.gateway_used ?? order.order.gateway}
            </p>
            {order.fallback_used && (
              <p className="mt-1 text-sm text-amber-300">
                Your picked gateway ({order.requested_gateway}) was not available, so this order was placed with {order.gateway_used} instead.
              </p>
            )}
            {order.order.gateway_order_id && (
              <p className="mt-1 text-xs text-gray-500">Gateway order: {order.order.gateway_order_id}</p>
            )}
            {(typeof order.checkout.approve_url === 'string' || typeof order.checkout.redirect_url === 'string' || typeof order.checkout.pay_url === 'string') && (
              <p className="mt-3">
                <a
                  className="btn-primary inline-block"
                  href={String(order.checkout.approve_url ?? order.checkout.redirect_url ?? order.checkout.pay_url)}
                  target="_blank"
                  rel="noreferrer"
                >
                  Continue to payment
                </a>
              </p>
            )}
            <p className="mt-2 text-xs text-gray-500">Test mode — no real payment is taken. The plan activates only after a verified payment. If the payment page did not open or the submit failed, press “Try again” — it reuses the same order instead of creating a second one.</p>
            <div className="mt-3 flex gap-2">
              <button type="button" className="btn-ghost" onClick={() => checkout(true)} disabled={busy}>Try again (same order)</button>
              <button type="button" className="btn-ghost" onClick={refreshOrder} disabled={busy}>Refresh order status</button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
