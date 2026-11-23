'use client';
import { useCallback, useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  adminCreateTopupPack, adminExpireTopupBuckets, adminFetchTopupPacks, adminFetchTopupReport,
  adminFetchTopupSettings, adminTopupRefund, adminUpdateTopupPack, adminUpdateTopupSettings,
  type AdminTopupPack, type TopupReport, type TopupSettings,
} from '@/lib/api';
import { formatMoney, minorToMajor, type Currency } from '@/components/pricing/pricing-utils';
import { bucketSourceLabel } from '@/lib/topup';

/** Admin — top-up packs, refunds and the top-up report. Every
 *  number comes from the server (GET /api/admin/topups/packs,
 *  /api/admin/topups/report, /api/admin/topups/settings). Prices are
 *  minor units (paise / cents) in both currencies — the admin types
 *  them in major units (₹ / $) and the page converts. All changes
 *  are audit-logged server-side. */
export default function AdminTopups() {
  const [packs, setPacks] = useState<AdminTopupPack[]>([]);
  const [report, setReport] = useState<TopupReport | null>(null);
  const [settings, setSettings] = useState<TopupSettings | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [loading, setLoading] = useState(true);

  // Edit form: which pack is being edited + its draft values.
  const [editId, setEditId] = useState('');
  const [edit, setEdit] = useState({ name: '', minutes: '', priceInr: '', priceUsd: '', validityDays: '', sortOrder: '', isActive: true });
  // Create form.
  const [create, setCreate] = useState({ id: '', name: '', minutes: '', priceInr: '', priceUsd: '', validityDays: '', sortOrder: '0', isActive: true });
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState('');
  // Refund form.
  const [refundId, setRefundId] = useState('');
  const [refundKind, setRefundKind] = useState<'order_id' | 'bucket_id'>('order_id');
  const [refundReason, setRefundReason] = useState('');
  // Settings form.
  const [refundWindow, setRefundWindow] = useState('');
  const [usdEnabled, setUsdEnabled] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [p, r, s] = await Promise.all([adminFetchTopupPacks(), adminFetchTopupReport(), adminFetchTopupSettings()]);
      setPacks(p);
      setReport(r);
      setSettings(s);
      setRefundWindow(String(s.refund_window_days));
      setUsdEnabled(s.usd_enabled);
      setError('');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load top-up data.');
    }
    setLoading(false);
  }, []);

  useEffect(() => { load(); }, [load]);

  function startEdit(pack: AdminTopupPack) {
    setEditId(pack.id);
    setEdit({
      name: pack.name,
      minutes: String(pack.minutes),
      priceInr: String(minorToMajor(pack.price_inr_paise)),
      priceUsd: String(minorToMajor(pack.price_usd_cents)),
      validityDays: String(pack.validity_days),
      sortOrder: String(pack.sort_order),
      isActive: pack.is_active,
    });
    setFormError('');
  }

  async function saveEdit() {
    if (!editId) return;
    const minutes = Math.max(0, Math.floor(Number(edit.minutes)));
    const validityDays = Math.max(1, Math.floor(Number(edit.validityDays)));
    if (!edit.name.trim() || minutes <= 0 || !Number.isFinite(validityDays)) {
      setFormError('A pack needs a name, minutes above 0 and a validity of at least 1 day.');
      return;
    }
    setBusy(true); setFormError(''); setMessage('');
    try {
      const updated = await adminUpdateTopupPack(editId, {
        name: edit.name.trim(),
        minutes,
        price_inr_paise: Math.round(Number(edit.priceInr || 0) * 100),
        price_usd_cents: Math.round(Number(edit.priceUsd || 0) * 100),
        validity_days: validityDays,
        is_active: edit.isActive,
        sort_order: Math.floor(Number(edit.sortOrder || 0)),
      });
      setPacks((prev) => prev.map((p) => (p.id === editId ? updated : p)));
      setEditId('');
      setMessage(`Pack ${updated.name} saved.`);
    } catch (e) {
      setFormError(e instanceof Error ? e.message : 'Could not save the pack.');
    }
    setBusy(false);
  }

  async function createPack() {
    const minutes = Math.max(0, Math.floor(Number(create.minutes)));
    // Blank validity = omit it, so the server's own default applies
    // — never a hardcoded number of days in this form.
    const validityDays = create.validityDays.trim() === '' ? undefined : Math.max(1, Math.floor(Number(create.validityDays)));
    if (!create.name.trim() || minutes <= 0 || (validityDays !== undefined && !Number.isFinite(validityDays))) {
      setFormError('A pack needs a name and minutes above 0.');
      return;
    }
    setBusy(true); setFormError(''); setMessage('');
    try {
      const created = await adminCreateTopupPack({
        id: create.id.trim() || undefined,
        name: create.name.trim(),
        minutes,
        price_inr_paise: Math.round(Number(create.priceInr || 0) * 100),
        price_usd_cents: Math.round(Number(create.priceUsd || 0) * 100),
        ...(validityDays !== undefined ? { validity_days: validityDays } : {}),
        is_active: create.isActive,
        sort_order: Math.floor(Number(create.sortOrder || 0)),
      });
      setPacks((prev) => [...prev, created].sort((a, b) => a.sort_order - b.sort_order));
      setCreate({ id: '', name: '', minutes: '', priceInr: '', priceUsd: '', validityDays: '', sortOrder: '0', isActive: true });
      setMessage(`Pack ${created.name} created.`);
    } catch (e) {
      setFormError(e instanceof Error ? e.message : 'Could not create the pack.');
    }
    setBusy(false);
  }

  async function doRefund() {
    if (!refundId.trim()) { setFormError('Enter an order id or a bucket id to refund.'); return; }
    if (!refundReason.trim()) { setFormError('A refund needs a reason.'); return; }
    setBusy(true); setFormError(''); setMessage('');
    try {
      await adminTopupRefund({
        ...(refundKind === 'order_id' ? { order_id: refundId.trim() } : { bucket_id: refundId.trim() }),
        reason: refundReason.trim(),
      });
      setMessage(`Refund requested for ${refundKind === 'order_id' ? 'order' : 'bucket'} ${refundId.trim()}. The pack's minutes are only refunded when none were used and the request is within the refund window.`);
      setRefundId(''); setRefundReason('');
      await load();
    } catch (e) {
      setFormError(e instanceof Error ? e.message : 'Refund failed.');
    }
    setBusy(false);
  }

  async function saveSettings() {
    const days = Math.max(0, Math.floor(Number(refundWindow)));
    if (!Number.isFinite(days)) { setFormError('The refund window must be a number of days.'); return; }
    setBusy(true); setFormError(''); setMessage('');
    try {
      const s = await adminUpdateTopupSettings({ refund_window_days: days, usd_enabled: usdEnabled });
      setSettings(s);
      setMessage('Top-up settings saved.');
    } catch (e) {
      setFormError(e instanceof Error ? e.message : 'Could not save settings.');
    }
    setBusy(false);
  }

  async function runExpiry() {
    setBusy(true); setFormError(''); setMessage('');
    try {
      const res = await adminExpireTopupBuckets();
      setMessage(res.detail ?? `Expiry job ran. ${res.expired ?? 0} bucket(s) expired.`);
      await load();
    } catch (e) {
      setFormError(e instanceof Error ? e.message : 'Expiry job failed.');
    }
    setBusy(false);
  }

  const money = (minor: number, currency: string) =>
    formatMoney(minorToMajor(minor), (currency === 'USD' ? 'USD' : 'INR') as Currency);

  return (
    <AdminShell active="topups" title="Top-up packs & report" description="Extra processing minutes: packs, sales, refunds and settings — all from the server.">
      <p className="mt-2 text-[var(--ss-muted)]">
        Top-up minutes are extra processing minutes paid-plan users buy. They expire 6 months after purchase, are used after plan minutes (oldest expiry first), and are refundable only when none of the pack&apos;s minutes were used and the request is within the refund window. Bonus minutes are never refundable.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
      {formError && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{formError}</p>}

      {loading && <p className="mt-6 text-sm text-[var(--ss-muted)]">Loading…</p>}

      {!loading && report && (
        <section className="mt-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <div className="card p-5">
            <p className="text-sm text-[var(--ss-muted)]">Revenue</p>
            {Object.keys(report.revenue).length === 0
              ? <p className="mt-1 stat-num tabular-nums">—</p>
              : Object.entries(report.revenue).map(([cur, minor]) => (
                <p key={cur} className="mt-1 stat-num tabular-nums">{money(minor, cur)} <span className="text-sm text-[var(--ss-muted)]">{cur}</span></p>
              ))}
          </div>
          <div className="card p-5">
            <p className="text-sm text-[var(--ss-muted)]">Minutes sold</p>
            <p className="mt-1 stat-num tabular-nums">{Math.floor(report.minutes_sold)}</p>
            <p className="mt-1 text-sm text-[var(--ss-muted)]">{Math.floor(report.minutes_used)} used · {Math.floor(report.minutes_expired)} expired</p>
          </div>
          <div className="card p-5">
            <p className="text-sm text-[var(--ss-muted)]">Minutes used</p>
            <p className="mt-1 stat-num tabular-nums">{Math.floor(report.minutes_used)}</p>
          </div>
          <div className="card p-5">
            <p className="text-sm text-[var(--ss-muted)]">Minutes expired</p>
            <p className="mt-1 stat-num tabular-nums">{Math.floor(report.minutes_expired)}</p>
            <p className="mt-1 text-sm text-[var(--ss-muted)]">
              Bonus granted: {Math.floor(report.bonus_granted.total ?? 0)} min
              {Object.entries(report.bonus_granted).filter(([k]) => k !== 'total').map(([source, mins]) => (
                <span key={source}> · {bucketSourceLabel(source)} {Math.floor(mins)}</span>
              ))}
            </p>
          </div>
        </section>
      )}

      {!loading && report && report.per_pack.length > 0 && (
        <section className="card mt-6 p-5">
          <h2 className="section-title">Sales per pack</h2>
          <table className="mt-4 w-full text-sm">
            <thead>
              <tr className="text-left text-xs uppercase tracking-wide text-[var(--ss-faint)]">
                <th className="py-2 pr-3">Pack</th>
                <th className="py-2 pr-3">Currency</th>
                <th className="py-2 pr-3">Orders</th>
                <th className="py-2 pr-3">Minutes sold</th>
                <th className="py-2">Revenue</th>
              </tr>
            </thead>
            <tbody>
              {report.per_pack.map((row) => (
                <tr key={`${row.pack_id}-${row.currency}`} className="border-t border-[var(--ss-line)]">
                  <td className="py-2 pr-3 font-semibold">{row.pack_id}</td>
                  <td className="py-2 pr-3">{row.currency}</td>
                  <td className="py-2 pr-3 tabular-nums">{row.orders}</td>
                  <td className="py-2 pr-3 tabular-nums">{Math.floor(row.minutes_sold)}</td>
                  <td className="py-2 tabular-nums">{money(row.revenue_minor, row.currency)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      {!loading && (
        <section className="card mt-6 p-5">
          <h2 className="section-title">Top-up packs ({packs.length})</h2>
          <p className="mt-1 text-sm text-[var(--ss-muted)]">Prices are typed in ₹ / $ and stored as paise / cents. Validity is the expiry clock from the purchase date. Inactive packs are hidden from buyers.</p>
          {packs.length === 0 && <p className="mt-4 text-sm text-[var(--ss-muted)]">No packs yet.</p>}
          {packs.length > 0 && (
            <div className="mt-4 space-y-3">
              {packs.map((pack) => (
                <div key={pack.id} className="rounded-lg border border-[var(--ss-line)] p-4">
                  {editId === pack.id ? (
                    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                      <div>
                        <label className="label" htmlFor={`edit-name-${pack.id}`}>Name</label>
                        <input id={`edit-name-${pack.id}`} className="input" value={edit.name} onChange={(e) => setEdit({ ...edit, name: e.target.value })} />
                      </div>
                      <div>
                        <label className="label" htmlFor={`edit-min-${pack.id}`}>Processing minutes</label>
                        <input id={`edit-min-${pack.id}`} type="number" min={1} className="input" value={edit.minutes} onChange={(e) => setEdit({ ...edit, minutes: e.target.value })} />
                      </div>
                      <div>
                        <label className="label" htmlFor={`edit-inr-${pack.id}`}>Price (₹)</label>
                        <input id={`edit-inr-${pack.id}`} type="number" min={0} step="0.01" className="input" value={edit.priceInr} onChange={(e) => setEdit({ ...edit, priceInr: e.target.value })} />
                      </div>
                      <div>
                        <label className="label" htmlFor={`edit-usd-${pack.id}`}>Price ($)</label>
                        <input id={`edit-usd-${pack.id}`} type="number" min={0} step="0.01" className="input" value={edit.priceUsd} onChange={(e) => setEdit({ ...edit, priceUsd: e.target.value })} />
                      </div>
                      <div>
                        <label className="label" htmlFor={`edit-valid-${pack.id}`}>Validity (days)</label>
                        <input id={`edit-valid-${pack.id}`} type="number" min={1} className="input" value={edit.validityDays} onChange={(e) => setEdit({ ...edit, validityDays: e.target.value })} />
                      </div>
                      <div>
                        <label className="label" htmlFor={`edit-sort-${pack.id}`}>Sort order</label>
                        <input id={`edit-sort-${pack.id}`} type="number" className="input" value={edit.sortOrder} onChange={(e) => setEdit({ ...edit, sortOrder: e.target.value })} />
                      </div>
                      <label className="flex items-center gap-2 text-sm">
                        <input type="checkbox" checked={edit.isActive} onChange={(e) => setEdit({ ...edit, isActive: e.target.checked })} /> Active (shown to buyers)
                      </label>
                      <div className="flex gap-2 sm:col-span-2 lg:col-span-3">
                        <button type="button" className="btn-primary" onClick={saveEdit} disabled={busy}>{busy ? 'Saving…' : 'Save pack'}</button>
                        <button type="button" className="btn-ghost" onClick={() => setEditId('')} disabled={busy}>Cancel</button>
                      </div>
                    </div>
                  ) : (
                    <div className="flex flex-wrap items-baseline justify-between gap-2">
                      <div>
                        <p className="font-semibold">{pack.name} <span className="text-[var(--ss-muted)]">({pack.id})</span></p>
                        <p className="mt-1 text-sm text-[var(--ss-muted)]">
                          {pack.minutes} processing minutes · {formatMoney(minorToMajor(pack.price_inr_paise), 'INR')} · {formatMoney(minorToMajor(pack.price_usd_cents), 'USD')} · valid {pack.validity_days} days
                          {' · '}{pack.is_active ? 'Active' : 'Disabled'}
                        </p>
                      </div>
                      <button type="button" className="btn-primary px-3 py-1 text-xs" onClick={() => startEdit(pack)}>Edit</button>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}

          <h3 className="mt-6 text-base font-semibold">Create a pack</h3>
          <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <div>
              <label className="label" htmlFor="new-pack-id">Pack id (optional)</label>
              <input id="new-pack-id" className="input" value={create.id} onChange={(e) => setCreate({ ...create, id: e.target.value })} placeholder="e.g. topup-120" />
            </div>
            <div>
              <label className="label" htmlFor="new-pack-name">Name</label>
              <input id="new-pack-name" className="input" value={create.name} onChange={(e) => setCreate({ ...create, name: e.target.value })} placeholder="e.g. 120 minutes" />
            </div>
            <div>
              <label className="label" htmlFor="new-pack-min">Processing minutes</label>
              <input id="new-pack-min" type="number" min={1} className="input" value={create.minutes} onChange={(e) => setCreate({ ...create, minutes: e.target.value })} />
            </div>
            <div>
              <label className="label" htmlFor="new-pack-inr">Price (₹)</label>
              <input id="new-pack-inr" type="number" min={0} step="0.01" className="input" value={create.priceInr} onChange={(e) => setCreate({ ...create, priceInr: e.target.value })} />
            </div>
            <div>
              <label className="label" htmlFor="new-pack-usd">Price ($)</label>
              <input id="new-pack-usd" type="number" min={0} step="0.01" className="input" value={create.priceUsd} onChange={(e) => setCreate({ ...create, priceUsd: e.target.value })} />
            </div>
            <div>
              <label className="label" htmlFor="new-pack-valid">Validity (days, blank = server default)</label>
              <input id="new-pack-valid" type="number" min={1} className="input" value={create.validityDays} onChange={(e) => setCreate({ ...create, validityDays: e.target.value })} />
            </div>
            <div>
              <label className="label" htmlFor="new-pack-sort">Sort order</label>
              <input id="new-pack-sort" type="number" className="input" value={create.sortOrder} onChange={(e) => setCreate({ ...create, sortOrder: e.target.value })} />
            </div>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={create.isActive} onChange={(e) => setCreate({ ...create, isActive: e.target.checked })} /> Active (shown to buyers)
            </label>
          </div>
          <button type="button" className="btn-primary mt-4" onClick={createPack} disabled={busy}>{busy ? 'Creating…' : 'Create pack'}</button>
        </section>
      )}

      {!loading && (
        <section className="card mt-6 p-5">
          <h2 className="section-title">Refund a top-up</h2>
          <p className="mt-1 text-sm text-[var(--ss-muted)]">
            Refundable only when none of the pack&apos;s minutes were used and the request is within the refund window
            ({settings ? `${settings.refund_window_days} days` : '—'}). Bonus minutes are never refundable. The server creates the Razorpay refund and zeroes the bucket.
          </p>
          <div className="mt-4 grid gap-3 sm:grid-cols-2">
            <div>
              <label className="label" htmlFor="refund-kind">Refund by</label>
              <select id="refund-kind" className="input" value={refundKind} onChange={(e) => setRefundKind(e.target.value as 'order_id' | 'bucket_id')}>
                <option value="order_id">Order id</option>
                <option value="bucket_id">Bucket id</option>
              </select>
            </div>
            <div>
              <label className="label" htmlFor="refund-id">{refundKind === 'order_id' ? 'Order id' : 'Bucket id'}</label>
              <input id="refund-id" className="input" value={refundId} onChange={(e) => setRefundId(e.target.value)} placeholder={refundKind === 'order_id' ? 'e.g. topup_…' : 'e.g. bucket_…'} />
            </div>
          </div>
          <div className="mt-3">
            <label className="label" htmlFor="refund-reason">Reason (required)</label>
            <input id="refund-reason" className="input" value={refundReason} onChange={(e) => setRefundReason(e.target.value)} placeholder="e.g. Charged twice, no minutes used" />
          </div>
          <button type="button" className="btn-primary mt-4" onClick={doRefund} disabled={busy}>{busy ? 'Refunding…' : 'Refund top-up'}</button>
        </section>
      )}

      {!loading && settings && (
        <section className="card mt-6 p-5">
          <h2 className="section-title">Top-up settings</h2>
          <div className="mt-4 grid gap-3 sm:grid-cols-2">
            <div>
              <label className="label" htmlFor="refund-window">Refund window (days)</label>
              <input id="refund-window" type="number" min={0} className="input" value={refundWindow} onChange={(e) => setRefundWindow(e.target.value)} />
              <p className="mt-1 text-xs text-[var(--ss-faint)]">A top-up is refundable only within this many days of purchase, and only when none of its minutes were used.</p>
            </div>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={usdEnabled} onChange={(e) => setUsdEnabled(e.target.checked)} /> USD top-ups live (buyers in USD see packs instead of “Coming soon”)
            </label>
          </div>
          <div className="mt-4 flex flex-wrap gap-2">
            <button type="button" className="btn-primary" onClick={saveSettings} disabled={busy}>{busy ? 'Saving…' : 'Save settings'}</button>
            <button type="button" className="btn-ghost" onClick={runExpiry} disabled={busy}>Run expiry job now</button>
          </div>
        </section>
      )}
    </AdminShell>
  );
}
