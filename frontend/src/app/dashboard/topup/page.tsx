'use client';
import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import {
  ApiError, createTopupOrder, fetchBillingSettings, fetchTopupPackOffers, fetchUsage,
  loadRazorpayCheckout, verifyTopupOrder,
  type BillingSettings, type TopupPackOffer, type TopupPacksResponse,
} from '@/lib/api';
import { formatMoney, minorToMajor, type Currency } from '@/components/pricing/pricing-utils';
import { formatValidityDays } from '@/lib/topup';

type Stage = 'idle' | 'checkout' | 'activating' | 'done' | 'failed';

/** Buy extra processing minutes (Task 3). Packs, prices and
 *  eligibility come from GET /api/topups/packs — the page never
 *  hardcodes a price or a plan rule. Free users see the same page
 *  LOCKED ("Top-ups are available on paid plans") with an Upgrade
 *  button; USD users see "Coming soon" with no buy button until
 *  USD goes live. Payment opens the same Razorpay Checkout the
 *  subscribe flow uses; the minutes are granted only by the
 *  webhook, so after verify the page shows "Payment received,
 *  adding minutes", then polls GET /api/usage until the new bucket
 *  appears (up to ~30s) before showing success. */
export default function TopupPage() {
  const [packsRes, setPacksRes] = useState<TopupPacksResponse | null>(null);
  const [billing, setBilling] = useState<BillingSettings | null>(null);
  const [extraNow, setExtraNow] = useState<number | null>(null);
  const [error, setError] = useState('');
  const [loaded, setLoaded] = useState(false);
  const [selectedId, setSelectedId] = useState('');
  const [stage, setStage] = useState<Stage>('idle');
  const [stageMsg, setStageMsg] = useState('');
  const [busy, setBusy] = useState(false);
  // The Razorpay modal's ondismiss closes over the render where the
  // checkout opened — a ref keeps the CURRENT stage so a dismiss
  // after a successful payment cannot wipe the success message.
  const stageRef = useRef(stage);
  useEffect(() => { stageRef.current = stage; }, [stage]);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const [p, b] = await Promise.all([fetchTopupPackOffers(), fetchBillingSettings()]);
        if (!alive) return;
        setPacksRes(p);
        setBilling(b);
        if (p.packs.length > 0) setSelectedId(p.packs[0].id);
      } catch (e) {
        if (!alive) return;
        if (e instanceof ApiError && e.status === 401) return;
        setError(e instanceof Error ? e.message : 'Could not load top-up packs.');
      }
      try {
        const u = await fetchUsage();
        if (alive) setExtraNow(Math.floor(u.extra_minutes ?? u.topup_minutes ?? 0));
      } catch {
        /* balance line is best-effort — the packs still work */
      }
      if (alive) setLoaded(true);
    })();
    return () => { alive = false; };
  }, []);

  if (!loaded) {
    return (
      <div className="pb-24 md:pb-0">
        <h1 className="page-title">Buy minutes</h1>
        <p className="mt-4 text-[var(--ss-muted)]">Loading packs…</p>
      </div>
    );
  }

  if (error || !packsRes) {
    return (
      <div className="pb-24 md:pb-0">
        <h1 className="page-title">Buy minutes</h1>
        <p role="alert" className="alert-bad mt-4">{error || 'Could not load top-up packs. Please try again.'}</p>
        <Link href="/dashboard" className="btn-outline mt-4">Back to dashboard</Link>
      </div>
    );
  }

  const currency = (packsRes.currency === 'USD' ? 'USD' : 'INR') as Currency;
  const packs = packsRes.packs;
  const selected = packs.find((p) => p.id === selectedId) ?? packs[0] ?? null;

  async function buy() {
    if (!selected) return;
    setBusy(true);
    setStage('checkout');
    setStageMsg('');
    setError('');
    try {
      const order = await createTopupOrder(selected.id);
      const Razorpay = await loadRazorpayCheckout();
      if (!Razorpay) throw new Error('Razorpay Checkout could not be loaded. Please try again.');
      const before = extraNow ?? 0;
      const rzp = new Razorpay({
        key: order.key_id,
        order_id: order.razorpay_order_id,
        amount: order.amount_minor,
        currency: order.currency,
        name: 'ShortSage',
        description: `Top-up: ${selected.minutes} processing minutes`,
        handler: async (resp: { razorpay_payment_id: string; razorpay_order_id: string; razorpay_signature: string }) => {
          try {
            const v = await verifyTopupOrder({
              razorpay_order_id: resp.razorpay_order_id,
              razorpay_payment_id: resp.razorpay_payment_id,
              razorpay_signature: resp.razorpay_signature,
            });
            setStage('activating');
            setStageMsg(v.detail || 'Payment received, adding minutes');
            // The webhook grants the minutes — poll usage until the
            // new bucket shows up (up to ~30s); a slow webhook just
            // means waiting longer, not a failed payment.
            let confirmed = false;
            for (let i = 0; i < 15; i++) {
              await new Promise((r) => setTimeout(r, 2000));
              try {
                const u = await fetchUsage();
                const now = Math.floor(u.extra_minutes ?? u.topup_minutes ?? 0);
                setExtraNow(now);
                if (now >= before + selected.minutes) { confirmed = true; break; }
              } catch {
                /* keep polling */
              }
            }
            if (confirmed) {
              setStage('done');
              setStageMsg(`${selected.minutes} processing minutes added to your Extra minutes. They expire 6 months after you bought them.`);
            } else {
              setStage('activating');
              setStageMsg('Payment received — adding your minutes is taking longer than usual. Check Usage & Credits in a moment; the minutes appear once the payment is confirmed.');
            }
          } catch (e) {
            setStage('failed');
            setStageMsg(e instanceof Error ? e.message : 'Could not verify the payment. Please try again.');
          }
          setBusy(false);
        },
        modal: {
          ondismiss: () => {
            setBusy(false);
            if (stageRef.current === 'checkout') { setStage('idle'); setStageMsg(''); }
          },
        },
      });
      rzp.open();
    } catch (e) {
      setStage('failed');
      setStageMsg(e instanceof Error ? e.message : 'Could not start the top-up payment.');
      setBusy(false);
    }
  }

  return (
    <div className="pb-24 md:pb-0">
      <h1 className="page-title">Buy minutes</h1>
      <p className="mt-1 text-[var(--ss-muted)]">
        Extra processing minutes for when your plan minutes run out. They are used after your plan minutes, oldest expiry first.
      </p>
      {extraNow != null && (
        <p className="mt-2 text-sm text-[var(--ss-muted)]">
          You have <strong className="text-[var(--ss-text)]">{extraNow} Extra minutes</strong> right now.
        </p>
      )}

      {/* Locked for Free users: the server says eligible=false with
          the reason — the page shows the server's own words. */}
      {!packsRes.eligible && packsRes.reason !== 'coming_soon' && (
        <div className="surface mt-6 p-5">
          <p role="alert" className="text-base font-semibold">Top-ups are available on paid plans</p>
          <p className="mt-2 text-sm text-[var(--ss-muted)]">
            Top-up minutes are extra processing minutes you can buy when your plan minutes run out. Upgrade to a paid plan to buy them.
          </p>
          <p className="mt-2 text-sm text-[var(--ss-muted)]">
            Top-up minutes expire 6 months after you buy them. You can use them any time within those 6 months.
          </p>
          <Link href="/dashboard/upgrade" className="btn-brand mt-4">Upgrade plan</Link>
        </div>
      )}

      {/* USD not live yet: no packs, no buy button. */}
      {!packsRes.eligible && packsRes.reason === 'coming_soon' && (
        <div className="surface mt-6 p-5">
          <p role="alert" className="text-base font-semibold">Coming soon</p>
          <p className="mt-2 text-sm text-[var(--ss-muted)]">
            Top-ups are coming soon in your region. Your plan minutes still work as usual — check back here later.
          </p>
        </div>
      )}

      {packsRes.eligible && (
        <>
          {packs.length === 0 && (
            <p className="mt-6 text-sm text-[var(--ss-muted)]">No top-up packs are available right now. Please check back later.</p>
          )}
          {packs.length > 0 && (
            <div className="mt-6 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {packs.map((pack: TopupPackOffer) => {
                const price = formatMoney(minorToMajor(pack.price_minor), currency);
                const perMinute = pack.minutes > 0
                  ? formatMoney(minorToMajor(pack.price_minor) / pack.minutes, currency)
                  : '';
                const active = selected?.id === pack.id;
                return (
                  <button
                    key={pack.id}
                    type="button"
                    onClick={() => setSelectedId(pack.id)}
                    aria-pressed={active}
                    className={`surface p-5 text-left ${active ? 'ring-2 ring-[var(--ss-accent)]' : ''}`}
                  >
                    <p className="text-base font-semibold">{pack.name}</p>
                    <p className="mt-1 text-2xl font-bold tabular-nums">{pack.minutes} <span className="text-base font-semibold">processing minutes</span></p>
                    <p className="mt-1 text-lg font-semibold">{price}</p>
                    <p className="mt-1 text-sm text-[var(--ss-muted)]">{perMinute} per processing minute</p>
                    <p className="mt-1 text-xs text-[var(--ss-faint)]">{formatValidityDays(pack.validity_days)}</p>
                  </button>
                );
              })}
            </div>
          )}

          {selected && (
            <div className="surface mt-6 p-5">
              <h2 className="section-title">Summary</h2>
              <dl className="mt-3 space-y-1 text-sm">
                <div className="flex justify-between gap-3"><dt className="text-[var(--ss-muted)]">Pack</dt><dd className="font-semibold">{selected.name} — {selected.minutes} processing minutes</dd></div>
                <div className="flex justify-between gap-3"><dt className="text-[var(--ss-muted)]">Price</dt><dd className="font-semibold">{formatMoney(minorToMajor(selected.price_minor), currency)}</dd></div>
                {billing && (
                  <div className="flex justify-between gap-3"><dt className="text-[var(--ss-muted)]">GST</dt><dd className="text-[var(--ss-muted)]">{billing.gst_text}</dd></div>
                )}
                <div className="flex justify-between gap-3"><dt className="text-[var(--ss-muted)]">Validity</dt><dd className="text-[var(--ss-muted)]">{formatValidityDays(selected.validity_days)}</dd></div>
              </dl>
              <p className="mt-3 text-sm text-[var(--ss-muted)]">
                Top-up minutes expire 6 months after you buy them. You can use them any time within those 6 months.
              </p>
              <p className="mt-1 text-sm text-[var(--ss-muted)]">
                Top-up minutes are used after your plan minutes, and are not refundable once any of them are used.
              </p>

              {stage === 'activating' && (
                <p role="status" className="alert-warn mt-4">{stageMsg || 'Payment received, adding minutes…'}</p>
              )}
              {stage === 'done' && (
                <div role="status" className="alert-ok mt-4">
                  <p>{stageMsg}</p>
                  <Link href="/dashboard" className="mt-2 inline-block font-semibold text-brand">See your Extra minutes →</Link>
                </div>
              )}
              {stage === 'failed' && (
                <p role="alert" className="alert-bad mt-4">{stageMsg}</p>
              )}

              <button
                type="button"
                className="btn-brand mt-4 w-full sm:w-auto"
                onClick={buy}
                disabled={busy || stage === 'activating'}
              >
                {busy ? 'Opening checkout…' : `Pay ${formatMoney(minorToMajor(selected.price_minor), currency)} with Razorpay`}
              </button>
              <p className="mt-2 text-xs text-[var(--ss-faint)]">
                One-time payment — no subscription. The minutes are added once the payment is confirmed.
              </p>
            </div>
          )}
        </>
      )}

      <p className="mt-6 text-sm text-[var(--ss-faint)]">
        <Link href="/faq" className="font-semibold text-brand">How do top-up minutes work? Read the FAQ →</Link>
        {' · '}
        <Link href="/refund" className="font-semibold text-brand">Refund policy →</Link>
      </p>
    </div>
  );
}
