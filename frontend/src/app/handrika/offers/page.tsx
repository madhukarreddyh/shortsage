'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import { adminFetchOffers, adminUpdateOffer, adminCreateOffer, type Offer } from '@/lib/api';

/** Admin offers page: enable/disable an offer and set its end date.
 *  Offers are server-side only — the client never sends an amount or
 *  a discount; order creation applies an active offer itself. The
 *  launch offer ("Buy one year, get the first month free") applies
 *  to a FIRST yearly purchase only; renewals stay at the standard
 *  yearly price. An offer is live only while enabled and before its
 *  end date (empty end date = no end). */
export default function AdminOffers() {
  const [offers, setOffers] = useState<Offer[] | null>(null);
  const [drafts, setDrafts] = useState<Record<string, { name: string; description: string; enabled: boolean; endsAt: string }>>({});
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busyId, setBusyId] = useState('');
  const [showCreate, setShowCreate] = useState(false);
  const [createDraft, setCreateDraft] = useState({ id: '', name: '', description: '', kind: 'first_yearly_month_free', enabled: true, endsAt: '' });

  // datetime-local wants "YYYY-MM-DDTHH:MM"; the server stores ISO with Z.
  const toLocalInput = (iso: string | null) => (iso ? iso.slice(0, 16) : '');
  const fromLocalInput = (v: string) => (v ? `${v}:00Z` : null);

  async function load() {
    try {
      const list = await adminFetchOffers();
      setOffers(list);
      setDrafts(Object.fromEntries(list.map((o) => [o.id, { name: o.name, description: o.description, enabled: o.enabled, endsAt: toLocalInput(o.ends_at) }])));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load offers.');
    }
  }

  useEffect(() => {
    load();
  }, []);

  function statusOf(o: Offer): { label: string; live: boolean } {
    if (!o.enabled) return { label: 'Disabled', live: false };
    if (o.ends_at && new Date(o.ends_at).getTime() <= Date.now()) return { label: 'Expired', live: false };
    return { label: 'Active', live: true };
  }

  function setDraft(id: string, patch: Partial<{ name: string; description: string; enabled: boolean; endsAt: string }>) {
    setDrafts((d) => ({ ...d, [id]: { ...d[id], ...patch } }));
  }

  async function save(id: string) {
    const d = drafts[id];
    if (!d) return;
    setBusyId(id);
    setError('');
    setMessage('');
    try {
      const updated = await adminUpdateOffer(id, { name: d.name, description: d.description, enabled: d.enabled, ends_at: fromLocalInput(d.endsAt) });
      setOffers((prev) => (prev ?? []).map((o) => (o.id === id ? updated : o)));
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
      const created = await adminCreateOffer({ id: createDraft.id.trim(), name: createDraft.name.trim(), description: createDraft.description.trim(), kind: createDraft.kind, enabled: createDraft.enabled, ends_at: fromLocalInput(createDraft.endsAt) });
      setOffers((prev) => [...(prev ?? []), created]);
      setDrafts((d) => ({ ...d, [created.id]: { name: created.name, description: created.description, enabled: created.enabled, endsAt: toLocalInput(created.ends_at) } }));
      setShowCreate(false);
      setCreateDraft({ id: '', name: '', description: '', kind: 'first_yearly_month_free', enabled: true, endsAt: '' });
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
                    <label className="label" htmlFor={`${o.id}-ends`}>End date (empty = no end)</label>
                    <input id={`${o.id}-ends`} type="datetime-local" className="input" value={d.endsAt} onChange={(e) => setDraft(o.id, { endsAt: e.target.value })} />
                  </div>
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
                    First yearly purchase only: the first year costs 9× monthly (yearly 10× minus 1 free month). Renewals stay at the standard yearly price.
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
                </select>
              </div>
              <div><label className="label" htmlFor="new-ends">End date (empty = no end)</label><input id="new-ends" type="datetime-local" className="input" value={createDraft.endsAt} onChange={(e) => setCreateDraft({ ...createDraft, endsAt: e.target.value })} /></div>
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
