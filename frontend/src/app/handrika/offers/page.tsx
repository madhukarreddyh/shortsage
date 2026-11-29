'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import { adminFetchOffers, adminUpdateOffer, adminCreateOffer, fetchPlans, type Offer, type Plan } from '@/lib/api';

/** Admin offers page: enable/disable an offer and set its end date.
 *  Offers are server-side only — the client never sends an amount or
 *  a discount; order creation applies an active offer itself. The
 *  launch offer ("Buy one year, get the first month free") applies
 *  to a FIRST yearly purchase only; renewals stay at the standard
 *  yearly price. An offer is live only while enabled and before its
 *  end date (empty end date = no end).
 *
 *  Flash sales are the time-boxed kind: the admin sets a percent
 *  off, the plans and billing it covers, and a start + end. While
 *  live, the pricing page shows the server-computed sale prices and
 *  the site-wide scrolling banner; when the end passes, the price
 *  reverts to standard automatically — no admin click needed. A
 *  flash sale REPLACES the launch offer on a purchase it covers
 *  (no stacking). */
type Draft = { name: string; description: string; enabled: boolean; endsAt: string; monthsFree: string; percent: string; startsAt: string; billing: string; planSlugs: string };
const emptyDraft = (): Draft => ({ name: '', description: '', enabled: true, endsAt: '', monthsFree: '1', percent: '', startsAt: '', billing: 'both', planSlugs: '' });

export default function AdminOffers() {
  const [offers, setOffers] = useState<Offer[] | null>(null);
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [plans, setPlans] = useState<Plan[]>([]);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busyId, setBusyId] = useState('');
  const [showCreate, setShowCreate] = useState(false);
  const [createDraft, setCreateDraft] = useState({ id: '', name: '', description: '', kind: 'first_yearly_month_free', monthsFree: '1', percent: '', enabled: true, endsAt: '', startsAt: '', billing: 'both', planSlugs: '' });

  // datetime-local wants "YYYY-MM-DDTHH:MM"; the server stores ISO with Z.
  const toLocalInput = (iso: string | null) => (iso ? iso.slice(0, 16) : '');
  const fromLocalInput = (v: string) => (v ? `${v}:00Z` : null);

  async function load() {
    try {
      const list = await adminFetchOffers();
      setOffers(list);
      setDrafts(Object.fromEntries(list.map((o) => [o.id, { ...emptyDraft(), name: o.name, description: o.description, enabled: o.enabled, endsAt: toLocalInput(o.ends_at), monthsFree: o.months_free == null ? '1' : String(o.months_free), percent: o.percent == null ? '' : String(o.percent), startsAt: toLocalInput(o.starts_at ?? null), billing: o.billing ?? 'both', planSlugs: (o.plan_slugs ?? []).join(', ') }])));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load offers.');
    }
    try {
      setPlans(await fetchPlans());
    } catch {
      setPlans([]);
    }
  }

  useEffect(() => {
    load();
  }, []);

  function statusOf(o: Offer): { label: string; live: boolean } {
    if (!o.enabled) return { label: 'Disabled', live: false };
    if (o.kind === 'flash_sale') {
      const now = Date.now();
      if (o.starts_at && new Date(o.starts_at).getTime() > now) return { label: 'Scheduled', live: false };
      if (o.ends_at && new Date(o.ends_at).getTime() <= now) return { label: 'Expired', live: false };
      return { label: 'Live', live: true };
    }
    if (o.ends_at && new Date(o.ends_at).getTime() <= Date.now()) return { label: 'Expired', live: false };
    return { label: 'Active', live: true };
  }

  function setDraft(id: string, patch: Partial<Draft>) {
    setDrafts((d) => ({ ...d, [id]: { ...d[id], ...patch } }));
  }

  async function save(id: string) {
    const d = drafts[id];
    if (!d) return;
    const offer = offers?.find((o) => o.id === id);
    setBusyId(id);
    setError('');
    setMessage('');
    try {
      const patch: { name: string; description: string; enabled: boolean; ends_at: string | null; months_free?: number | null; percent?: number | null; starts_at?: string | null; billing?: string; plan_slugs?: string[] } = { name: d.name, description: d.description, enabled: d.enabled, ends_at: fromLocalInput(d.endsAt) };
      // The discount itself is admin-editable (server validates:
      // months_free 1–11, percent 1–90). Only the field matching
      // this offer's kind is sent.
      if (offer?.kind === 'first_yearly_month_free') {
        patch.months_free = d.monthsFree.trim() === '' ? 1 : parseInt(d.monthsFree, 10);
      } else if (offer?.kind === 'first_yearly_percent_off') {
        patch.percent = d.percent.trim() === '' ? null : parseFloat(d.percent);
      } else if (offer?.kind === 'flash_sale') {
        patch.percent = d.percent.trim() === '' ? null : parseFloat(d.percent);
        patch.starts_at = fromLocalInput(d.startsAt);
        patch.billing = d.billing;
        patch.plan_slugs = d.planSlugs.split(',').map((s) => s.trim()).filter(Boolean);
      }
      const updated = await adminUpdateOffer(id, patch);
      setOffers((prev) => (prev ?? []).map((o) => (o.id === id ? updated : o)));
      setDrafts((prev) => ({ ...prev, [id]: { ...prev[id], monthsFree: updated.months_free == null ? '1' : String(updated.months_free), percent: updated.percent == null ? '' : String(updated.percent), startsAt: toLocalInput(updated.starts_at ?? null), billing: updated.billing ?? 'both', planSlugs: (updated.plan_slugs ?? []).join(', ') } }));
      setMessage(`Saved: ${updated.name}.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save the offer.');
    }
    setBusyId('');
  }

  async function create() {
    setBusyId('create');
    setError('');
    setMessage('');
    try {
      const body: { id: string; name: string; description: string; kind: string; months_free?: number | null; percent?: number | null; enabled: boolean; ends_at: string | null; starts_at?: string | null; billing?: string; plan_slugs?: string[] } = { id: createDraft.id.trim(), name: createDraft.name.trim(), description: createDraft.description.trim(), kind: createDraft.kind, enabled: createDraft.enabled, ends_at: fromLocalInput(createDraft.endsAt) };
      if (createDraft.kind === 'first_yearly_month_free') {
        body.months_free = createDraft.monthsFree.trim() === '' ? 1 : parseInt(createDraft.monthsFree, 10);
      } else if (createDraft.kind === 'first_yearly_percent_off') {
        body.percent = createDraft.percent.trim() === '' ? null : parseFloat(createDraft.percent);
      } else if (createDraft.kind === 'flash_sale') {
        body.percent = createDraft.percent.trim() === '' ? null : parseFloat(createDraft.percent);
        body.starts_at = fromLocalInput(createDraft.startsAt);
        body.billing = createDraft.billing;
        body.plan_slugs = createDraft.planSlugs.split(',').map((s) => s.trim()).filter(Boolean);
      }
      const created = await adminCreateOffer(body);
      setOffers((prev) => [...(prev ?? []), created]);
      setDrafts((d) => ({ ...d, [created.id]: { ...emptyDraft(), name: created.name, description: created.description, enabled: created.enabled, endsAt: toLocalInput(created.ends_at), monthsFree: created.months_free == null ? '1' : String(created.months_free), percent: created.percent == null ? '' : String(created.percent), startsAt: toLocalInput(created.starts_at ?? null), billing: created.billing ?? 'both', planSlugs: (created.plan_slugs ?? []).join(', ') } }));
      setShowCreate(false);
      setCreateDraft({ id: '', name: '', description: '', kind: 'first_yearly_month_free', monthsFree: '1', percent: '', enabled: true, endsAt: '', startsAt: '', billing: 'both', planSlugs: '' });
      setMessage(`Created: ${created.name}.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not create the offer.');
    }
    setBusyId('');
  }

  return (
    <AdminShell active="offers" title="Offers" description="Server-side price offers. The pricing page shows the badge only while an offer is live; order creation applies it — the client never sends an amount.">
      {error && <p role="alert" className="mb-4 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mb-4 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
      {offers === null ? (
        <p className="text-sm text-gray-400">Loading…</p>
      ) : offers.length === 0 ? (
        <p className="text-sm text-gray-400">No offers yet.</p>
      ) : (
        <ul className="space-y-4">
          {offers.map((o) => {
            const d = drafts[o.id];
            const status = statusOf(o);
            if (!d) return null;
            return (
              <li key={o.id} className="card p-5">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <p className="font-semibold text-white">{o.name}</p>
                    <p className="mt-1 text-sm text-gray-400">{o.id} · {o.kind}</p>
                  </div>
                  <span className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${status.live ? 'bg-emerald-500/15 text-emerald-300' : 'bg-gray-500/15 text-gray-300'}`}>
                    {status.label}
                  </span>
                </div>
                <div className="mt-4 grid gap-4 sm:grid-cols-2">
                  <div>
                    <label className="label" htmlFor={`${o.id}-name`}>Name</label>
                    <input id={`${o.id}-name`} className="input" value={d.name} onChange={(e) => setDraft(o.id, { name: e.target.value })} />
                  </div>
                  <div>
                    <label className="label" htmlFor={`${o.id}-ends`}>End date {o.kind === 'flash_sale' ? '(required)' : '(empty = no end)'}</label>
                    <input id={`${o.id}-ends`} type="datetime-local" className="input" value={d.endsAt} onChange={(e) => setDraft(o.id, { endsAt: e.target.value })} />
                  </div>
                  {o.kind === 'first_yearly_month_free' && (
                    <div>
                      <label className="label" htmlFor={`${o.id}-months-free`}>Months free (1–11)</label>
                      <input id={`${o.id}-months-free`} type="number" min={1} max={11} step={1} className="input" value={d.monthsFree} onChange={(e) => setDraft(o.id, { monthsFree: e.target.value })} />
                    </div>
                  )}
                  {o.kind === 'first_yearly_percent_off' && (
                    <div>
                      <label className="label" htmlFor={`${o.id}-percent`}>Percent off (1–90)</label>
                      <input id={`${o.id}-percent`} type="number" min={1} max={90} step={1} className="input" value={d.percent} onChange={(e) => setDraft(o.id, { percent: e.target.value })} />
                    </div>
                  )}
                  {o.kind === 'flash_sale' && (
                    <>
                      <div>
                        <label className="label" htmlFor={`${o.id}-percent`}>Percent off (1–90)</label>
                        <input id={`${o.id}-percent`} type="number" min={1} max={90} step={1} className="input" value={d.percent} onChange={(e) => setDraft(o.id, { percent: e.target.value })} />
                      </div>
                      <div>
                        <label className="label" htmlFor={`${o.id}-starts`}>Start date (required)</label>
                        <input id={`${o.id}-starts`} type="datetime-local" className="input" value={d.startsAt} onChange={(e) => setDraft(o.id, { startsAt: e.target.value })} />
                      </div>
                      <div>
                        <label className="label" htmlFor={`${o.id}-billing`}>Billing covered</label>
                        <select id={`${o.id}-billing`} className="input" value={d.billing} onChange={(e) => setDraft(o.id, { billing: e.target.value })}>
                          <option value="both">Monthly and yearly</option>
                          <option value="monthly">Monthly only</option>
                          <option value="yearly">Yearly only</option>
                        </select>
                      </div>
                      <div>
                        <label className="label" htmlFor={`${o.id}-plans`}>Plans (comma-separated slugs, empty = all paid plans)</label>
                        <input id={`${o.id}-plans`} className="input" value={d.planSlugs} onChange={(e) => setDraft(o.id, { planSlugs: e.target.value })} placeholder="creator, studio-pro" />
                        {plans.length > 0 && <p className="mt-1 text-xs text-gray-500">Paid plans: {plans.filter((p) => p.pricing_mode === 'fixed' && (p.price_monthly_inr_paise ?? 0) > 0).map((p) => p.slug).join(', ') || 'none'}</p>}
                      </div>
                    </>
                  )}
                </div>
                <div className="mt-4">
                  <label className="label" htmlFor={`${o.id}-desc`}>Description (shown on the pricing page)</label>
                  <input id={`${o.id}-desc`} className="input" value={d.description} onChange={(e) => setDraft(o.id, { description: e.target.value })} />
                </div>
                <div className="mt-4 flex flex-wrap items-center gap-4">
                  <label className="flex items-center gap-2 text-sm">
                    <input type="checkbox" checked={d.enabled} onChange={(e) => setDraft(o.id, { enabled: e.target.checked })} /> Enabled
                  </label>
                  <button type="button" className="btn-primary" onClick={() => save(o.id)} disabled={busyId === o.id}>
                    {busyId === o.id ? 'Saving…' : 'Save'}
                  </button>
                </div>
                {o.kind === 'first_yearly_month_free' && (
                  <p className="mt-3 text-xs text-gray-500">
                    First yearly purchase only: the first year costs the yearly total minus {d.monthsFree || '1'} free month{(d.monthsFree || '1') === '1' ? '' : 's'}. Renewals stay at the standard yearly price.
                  </p>
                )}
                {o.kind === 'first_yearly_percent_off' && (
                  <p className="mt-3 text-xs text-gray-500">
                    First yearly purchase only: the first year costs {d.percent || '—'}% less than the standard yearly price. Renewals stay at the standard yearly price.
                  </p>
                )}
                {o.kind === 'flash_sale' && (
                  <p className="mt-3 text-xs text-gray-500">
                    Flash sale: {d.percent || '—'}% off {d.planSlugs.trim() ? d.planSlugs : 'all paid plans'} ({d.billing === 'both' ? 'monthly and yearly' : d.billing}) from {d.startsAt || '—'} to {d.endsAt || '—'}. The sale price applies server-side while live and reverts to standard automatically at the end. It replaces the launch offer on any purchase it covers — no stacking.
                  </p>
                )}
              </li>
            );
          })}
        </ul>
      )}

      <div className="mt-6">
        {!showCreate ? (
          <button type="button" className="btn-ghost" onClick={() => setShowCreate(true)}>New offer</button>
        ) : (
          <div className="card p-5">
            <h2 className="text-base font-semibold text-white">New offer</h2>
            <div className="mt-4 grid gap-4 sm:grid-cols-2">
              <div><label className="label" htmlFor="new-id">ID (slug, e.g. launch-first-month-free)</label><input id="new-id" className="input" value={createDraft.id} onChange={(e) => setCreateDraft({ ...createDraft, id: e.target.value })} /></div>
              <div><label className="label" htmlFor="new-name">Name</label><input id="new-name" className="input" value={createDraft.name} onChange={(e) => setCreateDraft({ ...createDraft, name: e.target.value })} /></div>
              <div><label className="label" htmlFor="new-kind">Kind</label>
                <select id="new-kind" className="input" value={createDraft.kind} onChange={(e) => setCreateDraft({ ...createDraft, kind: e.target.value })}>
                  <option value="first_yearly_month_free">First yearly purchase — first month free</option>
                  <option value="first_yearly_percent_off">First yearly purchase — percent off</option>
                  <option value="flash_sale">Flash sale — percent off, time-boxed</option>
                </select>
              </div>
              {createDraft.kind === 'first_yearly_month_free' && (
                <div><label className="label" htmlFor="new-months-free">Months free (1–11)</label><input id="new-months-free" type="number" min={1} max={11} step={1} className="input" value={createDraft.monthsFree} onChange={(e) => setCreateDraft({ ...createDraft, monthsFree: e.target.value })} /></div>
              )}
              {createDraft.kind === 'first_yearly_percent_off' && (
                <div><label className="label" htmlFor="new-percent">Percent off (1–90)</label><input id="new-percent" type="number" min={1} max={90} step={1} className="input" value={createDraft.percent} onChange={(e) => setCreateDraft({ ...createDraft, percent: e.target.value })} /></div>
              )}
              {createDraft.kind === 'flash_sale' && (
                <>
                  <div><label className="label" htmlFor="new-percent">Percent off (1–90)</label><input id="new-percent" type="number" min={1} max={90} step={1} className="input" value={createDraft.percent} onChange={(e) => setCreateDraft({ ...createDraft, percent: e.target.value })} /></div>
                  <div><label className="label" htmlFor="new-starts">Start date (required)</label><input id="new-starts" type="datetime-local" className="input" value={createDraft.startsAt} onChange={(e) => setCreateDraft({ ...createDraft, startsAt: e.target.value })} /></div>
                  <div><label className="label" htmlFor="new-billing">Billing covered</label>
                    <select id="new-billing" className="input" value={createDraft.billing} onChange={(e) => setCreateDraft({ ...createDraft, billing: e.target.value })}>
                      <option value="both">Monthly and yearly</option>
                      <option value="monthly">Monthly only</option>
                      <option value="yearly">Yearly only</option>
                    </select>
                  </div>
                  <div><label className="label" htmlFor="new-plans">Plans (comma-separated slugs, empty = all paid plans)</label><input id="new-plans" className="input" value={createDraft.planSlugs} onChange={(e) => setCreateDraft({ ...createDraft, planSlugs: e.target.value })} placeholder="creator, studio-pro" />
                    {plans.length > 0 && <p className="mt-1 text-xs text-gray-500">Paid plans: {plans.filter((p) => p.pricing_mode === 'fixed' && (p.price_monthly_inr_paise ?? 0) > 0).map((p) => p.slug).join(', ') || 'none'}</p>}
                  </div>
                </>
              )}
              <div><label className="label" htmlFor="new-ends">End date (empty = no end{createDraft.kind === 'flash_sale' ? ', but a flash sale needs an end' : ''})</label><input id="new-ends" type="datetime-local" className="input" value={createDraft.endsAt} onChange={(e) => setCreateDraft({ ...createDraft, endsAt: e.target.value })} /></div>
            </div>
            <div className="mt-4">
              <label className="label" htmlFor="new-desc">Description</label>
              <input id="new-desc" className="input" value={createDraft.description} onChange={(e) => setCreateDraft({ ...createDraft, description: e.target.value })} />
            </div>
            <div className="mt-4 flex flex-wrap items-center gap-4">
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={createDraft.enabled} onChange={(e) => setCreateDraft({ ...createDraft, enabled: e.target.checked })} /> Enabled
              </label>
              <button type="button" className="btn-primary" onClick={create} disabled={busyId === 'create' || !createDraft.id.trim() || !createDraft.name.trim()}>
                {busyId === 'create' ? 'Creating…' : 'Create offer'}
              </button>
              <button type="button" className="btn-ghost" onClick={() => setShowCreate(false)}>Cancel</button>
            </div>
          </div>
        )}
      </div>
    </AdminShell>
  );
}
