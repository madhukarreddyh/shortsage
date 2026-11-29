'use client';

import { useState } from 'react';
import { ChevronDown } from 'lucide-react';
import type { Plan, PaymentGatewayInfo } from '@/lib/api';

/** Frequently asked questions. Every answer is true to the server
 *  config — retention days, watermark rule and refund policy come
 *  from the plans and the /refund page, never invented. The payment
 *  methods answer lists the gateways that are actually configured
 *  (passed in by the page); with none configured it says so
 *  honestly instead of naming methods that do not exist yet. */

export default function FaqAccordion({ plans, gateways }: { plans: Plan[]; gateways?: PaymentGatewayInfo[] }) {
  const [open, setOpen] = useState<number | null>(0);

  // Retention is built from the plans array, never hardcoded slugs:
  // an admin-added or renamed plan is listed with its own retention.
  const retention = (p: Plan) =>
    p.pricing_mode === 'contact' ? 'permanently (or your custom retention)' : p.retention_days === null ? 'permanently' : `${p.retention_days} days`;
  const retentionLine = plans.length > 0
    ? plans.map((p) => `${p.name} keeps videos ${retention(p)}`).join(', ')
    : '';
  const retentionAnswer = retentionLine
    ? `It depends on your plan: ${retentionLine}. Files are deleted automatically after that. Deleting a project deletes its files immediately.`
    : 'How long your videos are kept depends on your plan — each plan lists its own retention. Files are deleted automatically after that. Deleting a project deletes its files immediately.';
  const watermarkPlans = plans.filter((p) => p.watermark).map((p) => p.name).join(' and ');
  const noWatermarkPlans = plans.filter((p) => !p.watermark).map((p) => p.name).join(' and ');
  // A missing/empty plan list must never render a broken answer
  // ("Clips on the  plans…") — fall back to the generic rule.
  const watermarkAnswer = watermarkPlans && noWatermarkPlans
    ? `Yes. Clips on the ${watermarkPlans} plans carry a small ShortSage watermark. ${noWatermarkPlans} clips have no watermark.`
    : watermarkPlans
      ? `Yes. Clips on the ${watermarkPlans} plans carry a small ShortSage watermark.`
      : noWatermarkPlans
        ? `No. Clips on the ${noWatermarkPlans} plans have no watermark.`
        : 'The Free plan carries a small ShortSage watermark; paid plans have none.';
  const configuredGateways = (gateways ?? []).filter((g) => g.configured && g.enabled !== false);

  const items: { q: string; a: React.ReactNode }[] = [
    {
      q: 'What is a processing minute?',
      a: 'One processing minute is one minute of your video that ShortSage processes. A 10-minute video uses 10 processing minutes. Minutes are charged once per video at analysis — re-renders cost no extra minutes.',
    },
    {
      q: 'What happens to unused minutes?',
      a: 'They do not roll over. Your plan gives you a set number of processing minutes each week — weekly minutes reset at the start of your billing-anchored week, 7 days from your renewal date, in your timezone. Unused minutes expire at the reset; upgrade if you regularly run out.',
    },
    {
      q: 'What are fair-use limits?',
      a: (
        <>
          We apply fair-use limits to protect the service for everyone. These limits may change. If one blocks you, the app says
          so in plain words and tells you what to do next — see our{' '}
          <a href="/acceptable-use" className="text-brand underline underline-offset-2">Acceptable Use Policy</a>.
        </>
      ),
    },
    {
      q: 'Can I cancel anytime?',
      a: 'Yes. Switch to the Free plan from your dashboard — the change takes effect at your next billing date, so you keep your paid plan until then. Or contact us and we will cancel it for you.',
    },
    {
      q: 'What is the refund policy?',
      a: (
        <>
          Failed renders are never charged. For a paid plan, contact us within 7 days of the charge — approved refunds go back
          to your original payment method. Unused minutes on a cancelled plan are not refunded. Full policy:{' '}
          <a href="/refund" className="text-brand underline underline-offset-2">Refund policy</a>.
        </>
      ),
    },
    {
      q: 'How long are my videos stored?',
      a: retentionAnswer,
    },
    {
      q: 'Which payment methods can I use?',
      a: configuredGateways.length > 0
        ? `At checkout you can pay with ${configuredGateways.map((g) => g.name).join(', ')}. The exact options appear before you pay, and the amount is always the plan price shown here.`
        : 'Payment options appear at checkout once a payment gateway is enabled — no payment is taken until you choose a plan and a method.',
    },
    {
      q: 'Does the Free plan have a watermark?',
      a: watermarkAnswer,
    },
    {
      q: 'Is GST added at checkout?',
      a: 'No. The price you see is the total you pay — the order confirms the exact amount before you pay, and nothing extra is added at checkout.',
    },
  ];

  return (
    <section className="pricing-card mt-10 p-4 sm:p-6" aria-label="Frequently asked questions">
      <h2 className="font-display text-xl font-semibold">Frequently asked questions</h2>
      <div className="mt-4 divide-y divide-[color:var(--ss-line)]">
        {items.map((item, i) => (
          <div key={item.q}>
            <button
              type="button"
              className="flex w-full items-center justify-between gap-3 py-4 text-left focus-visible:outline-2 focus-visible:outline-[color:var(--ss-accent)]"
              aria-expanded={open === i}
              onClick={() => setOpen(open === i ? null : i)}
            >
              <span className="text-sm font-semibold sm:text-base">{item.q}</span>
              <ChevronDown size={18} className={`text-muted shrink-0 transition-transform ${open === i ? 'rotate-180' : ''}`} aria-hidden="true" />
            </button>
            {open === i && <p className="text-muted pb-4 text-sm leading-relaxed">{item.a}</p>}
          </div>
        ))}
      </div>
    </section>
  );
}
