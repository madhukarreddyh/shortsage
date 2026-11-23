'use client';

import { useState } from 'react';
import { Check, ChevronDown, Minus } from 'lucide-react';
import type { Plan } from '@/lib/api';
import { captionLine, displayQuality, planHasFeature, UNLIMITED } from './pricing-utils';

/** "Compare all plans" — grouped into collapsible sections. Every
 *  row is mapped to a real server field/flag; a feature shows as
 *  available only when the server says so. "Coming soon" marks a
 *  feature that is not built yet (no server flag exists for team
 *  seats / API on Business). Business shows "Custom" for numeric
 *  limits. Desktop: full table. Mobile: plan-switcher tabs showing
 *  one plan at a time. */

type Cell =
  | { kind: 'check' }
  | { kind: 'dash' }
  | { kind: 'text'; text: string }
  | { kind: 'soon' };

type Row = { label: string; values: Cell[] };
type Section = { title: string; rows: Row[] };

const check: Cell = { kind: 'check' };
const dash: Cell = { kind: 'dash' };
const soon: Cell = { kind: 'soon' };
const text = (t: string): Cell => ({ kind: 'text', text: t });
const custom: Cell = text('Custom');

function minutesCell(p: Plan): Cell {
  if (p.pricing_mode === 'contact') return custom;
  const v = p.weekly_minutes;
  if (v == null) return text('Custom');
  return text(v >= UNLIMITED ? 'Unlimited' : String(v));
}

function buildSections(plans: Plan[]): Section[] {
  // The table is built from the plans array exactly as the server
  // returns it — no hardcoded slugs, so an admin-added or renamed
  // plan appears here instead of vanishing.
  const ordered = plans;
  const col = (fn: (p: Plan) => Cell): Cell[] => ordered.map(fn);
  return [
    {
      title: 'AI clipping',
      rows: [
        // Weekly processing minutes, from the plan record.
        // Clip counts are never listed here — the per-project clip
        // cap is hidden, and there is no clips-per-month limit.
        { label: 'Processing minutes / week', values: col((p) => minutesCell(p)) },
        { label: 'Max video length', values: col((p) => (p.pricing_mode === 'contact' ? custom : text(`${p.max_video_minutes} min`))) },
        // Clip length is a global setting (clip_duration.py), not
        // plan-gated: every plan clips 15–180 seconds (default 60).
        { label: 'Clip length range', values: col(() => text('15–180 sec')) },
        // Virality / hook scores are computed for every clip
        // (ai_providers.py) — not plan-gated.
        { label: 'Hook / engagement scores', values: col(() => check) },
      ],
    },
    {
      title: 'Captions',
      rows: [
        { label: 'Hindi, Telugu & English captions', values: col((p) => (captionLine(p) === 'English captions' ? text('English only') : check)) },
        // Caption editing, SRT download and translation are
        // per-plan server flags (caption_editing, srt_download,
        // translation_enabled) — the table follows the plan record.
        { label: 'Caption editing', values: col((p) => (p.caption_editing ? check : dash)) },
        { label: 'SRT download', values: col((p) => (p.srt_download ? check : dash)) },
        { label: 'Translation', values: col((p) => (p.translation_enabled ? check : dash)) },
      ],
    },
    {
      title: 'Vertical export',
      rows: [
        { label: '9:16 vertical', values: col(() => check) },
        { label: 'Center crop', values: col(() => check) },
        { label: 'Blurred background', values: col(() => check) },
        { label: 'Fit mode', values: col(() => check) },
        // The row is "max quality 1080p" per the pricing spec —
        // the display is capped at 1080p (see displayQuality).
        { label: 'Max quality', values: col((p) => text(displayQuality(p))) },
        { label: 'Watermark-free', values: col((p) => (p.watermark ? dash : check)) },
      ],
    },
    {
      title: 'Storage and retention',
      rows: [
        { label: 'Storage', values: col((p) => text(`${p.storage_gb} GB`)) },
        { label: 'Kept for', values: col((p) => (p.pricing_mode === 'contact' ? custom : p.retention_days === null ? text('Permanent') : text(`${p.retention_days} days`))) },
        // Permanent is an option the user can pick where the plan
        // allows it (retention_options includes null).
        { label: 'Permanent storage', values: col((p) => (p.pricing_mode === 'contact' ? custom : (p.retention_options ?? []).includes(null) ? text('Your choice') : dash)) },
      ],
    },
    {
      title: 'Support',
      rows: [
        { label: 'Email support', values: col((p) => (planHasFeature(p, 'email support', 'priority support', 'account manager') ? check : dash)) },
        { label: 'Priority queue', values: col((p) => (p.priority_queue ? check : dash)) },
      ],
    },
    {
      title: 'Team & API',
      rows: [
        // Team seats / API are not built yet (no server flag says
        // they are) — Business shows "Coming soon".
        { label: 'Team seats', values: col((p) => (p.pricing_mode === 'contact' ? soon : text(p.seats > 1 ? `${p.seats} seats` : '1 seat'))) },
        { label: 'API access', values: col((p) => (p.pricing_mode === 'contact' ? soon : dash)) },
      ],
    },
  ];
}

function CellView({ cell }: { cell: Cell }) {
  switch (cell.kind) {
    case 'check':
      return <Check size={18} className="text-brand mx-auto" aria-label="Included" />;
    case 'dash':
      return <Minus size={18} className="text-faint mx-auto" aria-label="Not included" />;
    case 'soon':
      return (
        <span className="chip chip-warn">
          Coming soon
        </span>
      );
    case 'text':
      return <span className="text-sm">{cell.text}</span>;
  }
}

export default function CompareTable({ plans }: { plans: Plan[] }) {
  const sections = buildSections(plans);
  // Same generic order as the sections: the plans array as the
  // server returns it (no hardcoded slugs).
  const ordered = plans;
  const [open, setOpen] = useState<Record<string, boolean>>({ 'AI clipping': true });
  const [mobilePlan, setMobilePlan] = useState(0);
  const mobile = ordered[Math.min(mobilePlan, ordered.length - 1)];

  return (
    <section className="pricing-card mt-10 p-4 sm:p-6" aria-label="Compare all plans">
      <h2 className="font-display text-xl font-semibold">Compare all plans</h2>
      <p className="text-muted mt-1 text-sm">Everything each plan includes, side by side.</p>

      {/* Mobile: plan-switcher tabs, one plan at a time */}
      <div className="mt-4 flex flex-wrap gap-2 md:hidden" role="tablist" aria-label="Choose a plan to compare">
        {ordered.map((p, i) => (
          <button
            key={p.slug}
            type="button"
            role="tab"
            aria-selected={mobilePlan === i}
            onClick={() => setMobilePlan(i)}
            className={`rounded-lg px-4 py-2 text-sm font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-[color:var(--ss-ember)] ${
              mobilePlan === i ? 'bg-[color:var(--ss-ember)] text-white' : 'text-muted border border-[color:var(--ss-line-strong)]'
            }`}
          >
            {p.name}
          </button>
        ))}
      </div>

      {mobile && (
        <div className="mt-4 md:hidden">
          {sections.map((section) => (
            <div key={section.title} className="border-t border-[color:var(--ss-line)] first:border-t-0">
              <button
                type="button"
                className="flex w-full items-center justify-between py-3 text-left focus-visible:outline-2 focus-visible:outline-[color:var(--ss-ember)]"
                aria-expanded={open[section.title] ?? false}
                onClick={() => setOpen((o) => ({ ...o, [section.title]: !(o[section.title] ?? false) }))}
              >
                <span className="text-sm font-semibold">{section.title}</span>
                <ChevronDown size={18} className={`text-muted transition-transform ${open[section.title] ? 'rotate-180' : ''}`} aria-hidden="true" />
              </button>
              {open[section.title] && (
                <dl className="pb-3">
                  {section.rows.map((row) => {
                    const cell = row.values[ordered.indexOf(mobile)];
                    return (
                      <div key={row.label} className="flex items-center justify-between gap-3 border-t border-[color:var(--ss-line)] py-2.5 first:border-t-0">
                        <dt className="text-muted text-sm">{row.label}</dt>
                        <dd className="shrink-0 text-right"><CellView cell={cell} /></dd>
                      </div>
                    );
                  })}
                </dl>
              )}
            </div>
          ))}
        </div>
      )}

      {/* Desktop: full table, first column sticky */}
      <div className="mt-4 hidden overflow-x-auto md:block">
        <table className="w-full border-collapse text-left">
          <thead>
            <tr className="border-b border-[color:var(--ss-line)]">
              <th scope="col" className="text-muted sticky left-0 bg-[color:var(--ss-surface)] py-3 pr-4 text-sm font-semibold">Feature</th>
              {ordered.map((p) => (
                <th key={p.slug} scope="col" className="min-w-[120px] px-3 py-3 text-center text-sm font-bold">{p.name}</th>
              ))}
            </tr>
          </thead>
          {sections.map((section) => (
            <tbody key={section.title}>
              <tr>
                <td colSpan={ordered.length + 1} className="pt-5">
                  <button
                    type="button"
                    className="flex items-center gap-2 text-sm font-semibold focus-visible:outline-2 focus-visible:outline-[color:var(--ss-ember)]"
                    aria-expanded={open[section.title] ?? false}
                    onClick={() => setOpen((o) => ({ ...o, [section.title]: !(o[section.title] ?? false) }))}
                  >
                    <ChevronDown size={16} className={`text-muted transition-transform ${open[section.title] ? 'rotate-180' : ''}`} aria-hidden="true" />
                    {section.title}
                  </button>
                </td>
              </tr>
              {open[section.title] && section.rows.map((row) => (
                <tr key={row.label} className="border-b border-[color:var(--ss-line)]">
                  <th scope="row" className="text-muted sticky left-0 bg-[color:var(--ss-surface)] py-3 pr-4 text-sm font-normal">{row.label}</th>
                  {row.values.map((cell, i) => (
                    <td key={ordered[i].slug} className="px-3 py-3 text-center"><CellView cell={cell} /></td>
                  ))}
                </tr>
              ))}
            </tbody>
          ))}
        </table>
      </div>
      <p className="text-faint mt-4 text-xs">
        Caption languages: {ordered.map((p) => `${p.name} — ${captionLine(p)}`).join(' · ')}.
      </p>
    </section>
  );
}
