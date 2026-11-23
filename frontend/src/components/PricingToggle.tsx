'use client';
import { useState } from 'react';
import { qualityLabel, retentionLabel, type Plan } from '@/lib/api';

export default function PricingToggle({ plans }: { plans: Plan[] }) {
  const [billing, setBilling] = useState<'monthly' | 'yearly'>('monthly');
  // A disabled plan stays listed (greyed, "Disabled" badge) — clicking
  // it shows this message instead of going to register.
  const [disabledMsg, setDisabledMsg] = useState('');
  const DISABLED_MSG = 'This plan is disabled. Please choose another plan.';

  return (
    <div>
      <div className="mt-6 flex items-center gap-3" role="group" aria-label="Billing period">
        <button
          type="button"
          onClick={() => setBilling('monthly')}
          aria-pressed={billing === 'monthly'}
          className={`rounded-xl px-5 py-2 text-sm font-semibold ${billing === 'monthly' ? 'bg-violet-600 text-white' : 'bg-[#1c1c2e] text-gray-300'}`}
        >
          Monthly
        </button>
        <button
          type="button"
          onClick={() => setBilling('yearly')}
          aria-pressed={billing === 'yearly'}
          className={`rounded-xl px-5 py-2 text-sm font-semibold ${billing === 'yearly' ? 'bg-violet-600 text-white' : 'bg-[#1c1c2e] text-gray-300'}`}
        >
          Yearly
        </button>
        <span className="rounded-full bg-green-500/15 px-3 py-1 text-xs font-semibold text-green-300">Save up to 20% on yearly</span>
      </div>

      {disabledMsg && (
        <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{disabledMsg}</p>
      )}

      <div className="mt-8 grid gap-4 md:grid-cols-2 lg:grid-cols-4">
        {plans.map((p) => {
          const yearly = billing === 'yearly' && p.yearly_enabled && p.price_inr > 0;
          const discount = p.yearly_discount_pct ?? 0;
          return (
            <article key={p.slug} className={`card flex flex-col p-6 ${p.enabled ? '' : 'opacity-60'}`}>
              <h2 className="text-xl font-bold">{p.name}{!p.enabled && (
                <span className="ml-2 rounded-full bg-gray-600 px-2 py-0.5 align-middle text-[11px] font-semibold text-white">Disabled</span>
              )}</h2>
              {yearly ? (
                <>
                  <p className="mt-2 text-3xl font-extrabold">₹{p.yearly_total_inr}<span className="text-base font-normal text-gray-400">/year</span></p>
                  <p className="text-gray-400">${p.yearly_total_usd}/year international</p>
                  <p className="mt-1 text-sm text-gray-300">That&apos;s ₹{p.yearly_monthly_inr}/mo · ${p.yearly_monthly_usd}/mo</p>
                  {discount > 0 && <span className="mt-2 w-fit rounded-full bg-green-500/15 px-3 py-1 text-xs font-semibold text-green-300">Save {discount}% vs monthly</span>}
                </>
              ) : (
                <>
                  <p className="mt-2 text-3xl font-extrabold">₹{p.price_inr}<span className="text-base font-normal text-gray-400">/mo</span></p>
                  <p className="text-gray-400">${p.price_usd}/mo international</p>
                  {billing === 'yearly' && p.price_inr > 0 && !p.yearly_enabled && (
                    <p className="mt-1 text-sm text-gray-400">Yearly billing is not available for this plan.</p>
                  )}
                  {billing === 'yearly' && p.price_inr === 0 && (
                    <p className="mt-1 text-sm text-gray-400">Free forever — no yearly plan needed.</p>
                  )}
                </>
              )}
              <ul className="mt-4 flex-1 space-y-2 text-sm text-gray-300">
                <li>{p.minutes_monthly} processing minutes / month</li>
                <li>{p.clips_per_month >= 1000000 ? 'Unlimited clips within minutes' : `${p.clips_per_month} clips / month`} · max {p.clips_per_video} per video</li>
                <li>Max video {p.max_duration_min} min · {p.max_file_mb} MB</li>
                <li>{qualityLabel(p.quality)} exports · {p.watermark ? 'Watermark on' : 'No watermark'}</li>
                <li>{p.storage_gb} GB storage · {retentionLabel(p.retention_days)} retention</li>
                <li>{p.translation ? 'Translation included' : 'English captions'}</li>
                <li>{p.seats} seat{p.seats > 1 ? 's' : ''}</li>
                {(p.features ?? []).slice(0, 3).map((f) => (<li key={f}>✓ {f}</li>))}
              </ul>
              {p.enabled ? (
                <a href="/register" className="btn-primary mt-6 justify-center">Choose {p.name}</a>
              ) : (
                <button type="button" className="btn-primary mt-6 justify-center" onClick={() => setDisabledMsg(DISABLED_MSG)}>Choose {p.name}</button>
              )}
            </article>
          );
        })}
      </div>
    </div>
  );
}
