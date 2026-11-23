'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  adminListGateways, adminSetGatewayKeys, adminListOrders, adminRefundOrder, adminListAudit,
  adminGetGatewayPriority, adminSetGatewayPriority, adminFetchGatewayBalances,
  type PaymentGatewayInfo, type PaymentOrderResult, type PaymentAuditEvent,
  type GatewayBalance,
} from '@/lib/api';

/** Key fields per gateway — matches backend/app/payments.py
 *  GATEWAY_KEY_FIELDS + GATEWAY_OPTIONAL_FIELDS. Secrets are
 *  write-only: they are stored 0600 server-side and never shown back
 *  by any endpoint, so the fields here always start empty. */
const GATEWAY_FIELDS: { gateway: string; fields: { name: string; label: string; secret: boolean; optional?: boolean }[] }[] = [
  { gateway: 'razorpay', fields: [
    { name: 'key_id', label: 'Key ID', secret: false },
    { name: 'key_secret', label: 'Key secret', secret: true },
    { name: 'webhook_secret', label: 'Webhook secret (optional)', secret: true, optional: true },
  ] },
  { gateway: 'cashfree', fields: [
    { name: 'app_id', label: 'App ID', secret: false },
    { name: 'secret_key', label: 'Secret key', secret: true },
  ] },
  { gateway: 'paytm', fields: [
    { name: 'mid', label: 'Merchant ID (MID)', secret: false },
    { name: 'merchant_key', label: 'Merchant key', secret: true },
    { name: 'website_name', label: 'Website name (optional)', secret: false, optional: true },
  ] },
  { gateway: 'payu', fields: [
    { name: 'key', label: 'Key', secret: false },
    { name: 'salt', label: 'Salt', secret: true },
  ] },
  { gateway: 'stripe', fields: [
    { name: 'publishable_key', label: 'Publishable key', secret: false },
    { name: 'secret_key', label: 'Secret key', secret: true },
    { name: 'webhook_secret', label: 'Webhook secret (optional)', secret: true, optional: true },
  ] },
  { gateway: 'easybuzz', fields: [
    { name: 'key', label: 'Key', secret: false },
    { name: 'salt', label: 'Salt', secret: true },
  ] },
  { gateway: 'paypal', fields: [
    { name: 'client_id', label: 'Client ID', secret: false },
    { name: 'client_secret', label: 'Client secret', secret: true },
    { name: 'webhook_id', label: 'Webhook ID (optional — needed for webhook verification)', secret: false, optional: true },
  ] },
  { gateway: 'phonepe', fields: [
    { name: 'merchant_id', label: 'Merchant ID', secret: false },
    { name: 'salt_key', label: 'Salt key', secret: true },
    { name: 'salt_index', label: 'Salt index', secret: false },
  ] },
];

type OrderRow = PaymentOrderResult['order'] & { email?: string };

/** Admin — payments. Gateway keys (test/sandbox mode only — no real
 *  payments are taken until real keys are saved here), all orders
 *  with admin-only refunds, and the full server-side audit log. */
export default function AdminPayments() {
  const [gateways, setGateways] = useState<PaymentGatewayInfo[]>([]);
  const [balances, setBalances] = useState<GatewayBalance[]>([]);
  const [balancesLoaded, setBalancesLoaded] = useState(false);
  const [orders, setOrders] = useState<OrderRow[]>([]);
  const [audit, setAudit] = useState<PaymentAuditEvent[]>([]);
  const [priority, setPriority] = useState<string[]>([]);
  const [defaultPriority, setDefaultPriority] = useState<string[]>([]);
  const [values, setValues] = useState<Record<string, Record<string, string>>>({});
  const [refundFor, setRefundFor] = useState('');
  const [refundReason, setRefundReason] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      const [g, o, a, p, b] = await Promise.all([
        adminListGateways(),
        adminListOrders(),
        adminListAudit(100),
        adminGetGatewayPriority(),
        adminFetchGatewayBalances(),
      ]);
      setGateways(g);
      setOrders(o as OrderRow[]);
      setAudit(a);
      setPriority(p.order);
      setDefaultPriority(p.default);
      setBalances(b);
      setBalancesLoaded(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load payments.');
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  function setValue(gateway: string, field: string, value: string) {
    setValues((v) => ({ ...v, [gateway]: { ...(v[gateway] ?? {}), [field]: value } }));
  }

  async function saveKeys(gateway: string) {
    setBusy(true); setError(''); setMessage('');
    try {
      const body: Record<string, string> = {};
      for (const [field, value] of Object.entries(values[gateway] ?? {})) {
        if (value.trim()) body[field] = value.trim();
      }
      if (Object.keys(body).length === 0) throw new Error('Paste at least one key field first.');
      const res = await adminSetGatewayKeys(gateway, body);
      setMessage(`${gateway} keys saved — ${res.configured ? 'gateway configured.' : 'still missing required fields.'}`);
      setValues((v) => ({ ...v, [gateway]: {} }));
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed.');
    }
    setBusy(false);
  }

  /** Enable / disable a gateway without touching its keys.
   *  The server stores the switch separately (gateway_settings.json)
   *  and the checkout skips disabled gateways. */
  async function toggleGateway(gateway: string, currentlyEnabled: boolean) {
    setBusy(true); setError(''); setMessage('');
    try {
      const res = await adminSetGatewayKeys(gateway, { enabled: !currentlyEnabled });
      setMessage(`${gateway} ${res.enabled === false ? 'disabled' : 'enabled'}.`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed.');
    }
    setBusy(false);
  }

  function movePriority(gateway: string, direction: -1 | 1) {
    setPriority((cur) => {
      const i = cur.indexOf(gateway);
      const j = i + direction;
      if (i < 0 || j < 0 || j >= cur.length) return cur;
      const next = [...cur];
      [next[i], next[j]] = [next[j], next[i]];
      return next;
    });
  }

  async function savePriority() {
    setBusy(true); setError(''); setMessage('');
    try {
      const res = await adminSetGatewayPriority(priority);
      setPriority(res.order);
      setMessage('Gateway fallback order saved.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed.');
    }
    setBusy(false);
  }

  async function resetPriority() {
    setBusy(true); setError(''); setMessage('');
    try {
      const res = await adminSetGatewayPriority(defaultPriority);
      setPriority(res.order);
      setMessage('Gateway fallback order reset to the default.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Reset failed.');
    }
    setBusy(false);
  }

  async function refund(orderId: string) {
    setBusy(true); setError(''); setMessage('');
    try {
      const res = await adminRefundOrder(orderId, refundReason.trim() || undefined);
      setMessage(res.refunded
        ? `Order ${orderId} refunded through the gateway; the buyer's plan was reversed.`
        : `Order ${orderId} was already refunded.`);
      setRefundFor('');
      setRefundReason('');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Refund failed.');
    }
    setBusy(false);
  }

  return (
    <AdminShell active="payments" title="Payments" description="Gateway keys, orders, refunds and the payment audit log.">
      <p className="mt-2 text-[var(--ss-muted)]">
        Test / sandbox mode only — no real payment is taken until real gateway keys are saved here. Keys are stored 0600 on the server and never shown back: these fields always start empty, and saving a field replaces it. Every payment event is written to the audit log below.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <section className="card mt-6 p-5">
        <h2 className="section-title">Gateway keys</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">One form per gateway. Only the fields for that gateway are accepted. Refunds use these same keys — no separate refund key is needed for any gateway. The Refund button appears on each paid order below. If the gateway a user picks fails at checkout, the server automatically tries the next configured gateway in the fallback order below — and tells the user which gateway actually took the payment. Refunds never fall back: a refund always goes through the gateway that took the payment.</p>
        <div className="mt-4 grid gap-4 lg:grid-cols-2">
          {GATEWAY_FIELDS.map((gw) => {
            const info = gateways.find((g) => g.gateway === gw.gateway);
            return (
              <div key={gw.gateway} className={`rounded-lg border border-[var(--ss-line)] p-4 ${info?.enabled === false ? 'opacity-60' : ''}`}>
                <div className="flex flex-wrap items-center gap-2">
                  <h3 className="font-semibold capitalize">{gw.gateway}</h3>
                  <span aria-hidden="true" className={`h-2.5 w-2.5 rounded-full ${info?.configured ? 'bg-green-400' : 'bg-amber-400'}`} />
                  <span className="text-sm text-[var(--ss-muted)]">{info?.configured ? 'Configured' : 'Not configured'}</span>
                  {info?.enabled === false && (
                    <span className="chip">Disabled</span>
                  )}
                  <span className="text-xs text-[var(--ss-faint)]">{info?.currencies.join(', ')}</span>
                  {info && (
                    <button
                      id={`gateway-${gw.gateway}-toggle`}
                      type="button"
                      className="btn-ghost ml-auto px-3 py-1 text-xs"
                      onClick={() => toggleGateway(gw.gateway, info.enabled !== false)}
                      disabled={busy}
                    >
                      {info.enabled === false ? 'Enable' : 'Disable'}
                    </button>
                  )}
                </div>
                {gw.fields.map((f) => (
                  <div key={f.name}>
                    <label className="label mt-3" htmlFor={`gateway-${gw.gateway}-${f.name}`}>{f.label}</label>
                    <input
                      id={`gateway-${gw.gateway}-${f.name}`}
                      className="input"
                      type={f.secret ? 'password' : 'text'}
                      value={values[gw.gateway]?.[f.name] ?? ''}
                      onChange={(e) => setValue(gw.gateway, f.name, e.target.value)}
                      placeholder={f.optional ? 'Leave empty to keep the current value' : `Paste the ${f.label.toLowerCase()}`}
                      autoComplete="off"
                    />
                  </div>
                ))}
                <button id={`gateway-${gw.gateway}-save`} className="btn-primary mt-4" onClick={() => saveKeys(gw.gateway)} disabled={busy}>Save {gw.gateway} keys</button>
              </div>
            );
          })}
        </div>
      </section>

      <section className="card mt-6 p-5">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="section-title">Gateway balances</h2>
          <button id="balances-refresh" type="button" className="btn-ghost ml-auto px-3 py-1 text-xs" onClick={() => load()} disabled={busy}>Refresh balances</button>
        </div>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">Real balances fetched server-side from each gateway with the keys saved above — the browser never sees a key. Only Stripe and PayPal expose a balance API; the other gateways have none, so they show that honestly instead of a number. A failed call shows the gateway&apos;s own error, never a made-up balance.</p>
        {balancesLoaded && balances.length === 0 && <p className="mt-4 text-sm text-[var(--ss-muted)]">No balance data yet.</p>}
        {balances.length > 0 && (
          <div className="mt-4 grid gap-4 lg:grid-cols-2">
            {balances.map((b) => (
              <div key={b.gateway} className="rounded-lg border border-[var(--ss-line)] p-4">
                <div className="flex flex-wrap items-center gap-2">
                  <h3 className="font-semibold capitalize">{b.name}</h3>
                  <span aria-hidden="true" className={`h-2.5 w-2.5 rounded-full ${b.status === 'ok' ? 'bg-green-400' : b.status === 'error' ? 'bg-red-400' : 'bg-amber-400'}`} />
                  <span className="text-sm text-[var(--ss-muted)]">
                    {b.status === 'ok' ? 'Balance available' : b.status === 'not_supported' ? 'No balance API' : b.status === 'not_configured' ? 'Not configured' : 'Error'}
                  </span>
                </div>
                {b.status === 'ok' && b.balance !== null && b.currency && (
                  <p className="mt-3 stat-num tabular-nums">{b.balance.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} {b.currency}</p>
                )}
                {b.note && <p className="mt-3 text-sm text-[var(--ss-muted)]">{b.note}</p>}
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Gateway fallback order</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">When the gateway a user picks fails (not configured, network error, gateway rejects the order), the server tries the next configured gateway in this order. Unconfigured gateways are skipped. The user is always told which gateway actually took the payment — never silently switched.</p>
        {priority.length > 0 && (
          <ol className="mt-4 space-y-2">
            {priority.map((gw, i) => {
              const info = gateways.find((g) => g.gateway === gw);
              return (
                <li key={gw} className="flex flex-wrap items-center gap-2 rounded-lg border border-[var(--ss-line)] px-3 py-2">
                  <span className="w-6 text-sm text-[var(--ss-faint)]">{i + 1}.</span>
                  <span className="font-semibold capitalize">{gw}</span>
                  <span aria-hidden="true" className={`h-2.5 w-2.5 rounded-full ${info?.configured ? 'bg-green-400' : 'bg-amber-400'}`} />
                  <span className="text-sm text-[var(--ss-muted)]">{info?.configured ? 'Configured' : 'Not configured'}</span>
                  <span className="ml-auto flex gap-2">
                    <button id={`priority-${gw}-up`} type="button" className="btn-ghost px-3 py-1 text-xs" onClick={() => movePriority(gw, -1)} disabled={busy || i === 0}>↑ Move up</button>
                    <button id={`priority-${gw}-down`} type="button" className="btn-ghost px-3 py-1 text-xs" onClick={() => movePriority(gw, 1)} disabled={busy || i === priority.length - 1}>↓ Move down</button>
                  </span>
                </li>
              );
            })}
          </ol>
        )}
        <div className="mt-4 flex flex-wrap gap-2">
          <button id="priority-save" type="button" className="btn-primary" onClick={savePriority} disabled={busy}>Save fallback order</button>
          <button id="priority-reset" type="button" className="btn-ghost" onClick={resetPriority} disabled={busy}>Reset to default</button>
        </div>
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Orders ({orders.length})</h2>
        {orders.length === 0 && <p className="mt-4 text-sm text-[var(--ss-muted)]">No orders yet. When a user pays, the order appears here with a Refund button — the refund goes through the same gateway with the same keys, for the full stored amount.</p>}
        {orders.length > 0 && (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full min-w-[640px] text-sm">
              <thead>
                <tr className="text-left text-xs uppercase tracking-wide text-[var(--ss-faint)]">
                  <th className="py-2 pr-3">Order</th>
                  <th className="py-2 pr-3">User</th>
                  <th className="py-2 pr-3">Plan</th>
                  <th className="py-2 pr-3">Amount</th>
                  <th className="py-2 pr-3">Status</th>
                  <th className="py-2">Refund</th>
                </tr>
              </thead>
              <tbody>
                {orders.map((o) => (
                  <tr key={o.order_id} className="border-t border-[var(--ss-line)] align-top">
                    <td className="py-2 pr-3">
                      <span className="font-mono text-xs">{o.order_id}</span>
                      <span className="block text-xs text-[var(--ss-faint)]">{o.gateway} · {new Date(o.created_at).toLocaleString()}</span>
                    </td>
                    <td className="py-2 pr-3">{o.email ?? '—'}</td>
                    <td className="py-2 pr-3">{o.plan_slug} ({o.billing})</td>
                    <td className="py-2 pr-3 tabular-nums">{o.amount_major} {o.currency}</td>
                    <td className="py-2 pr-3">{o.status}</td>
                    <td className="py-2">
                      {o.status === 'paid' && refundFor !== o.order_id && (
                        <button type="button" className="btn-ghost px-3 py-1 text-xs" onClick={() => setRefundFor(o.order_id)} disabled={busy}>Refund</button>
                      )}
                      {o.status === 'paid' && refundFor === o.order_id && (
                        <span className="block">
                          <input
                            id={`refund-reason-${o.order_id}`}
                            className="input !py-1.5 text-xs"
                            type="text"
                            value={refundReason}
                            onChange={(e) => setRefundReason(e.target.value)}
                            placeholder="Refund reason"
                          />
                          <span className="mt-2 flex gap-2">
                            <button type="button" className="btn-primary px-3 py-1.5 text-xs" onClick={() => refund(o.order_id)} disabled={busy}>Confirm refund</button>
                            <button type="button" className="btn-ghost px-3 py-1.5 text-xs" onClick={() => { setRefundFor(''); setRefundReason(''); }}>Cancel</button>
                          </span>
                          <span className="mt-1 block text-xs text-[var(--ss-faint)]">Refunds the stored amount through the gateway and reverses the plan.</span>
                        </span>
                      )}
                      {o.status !== 'paid' && <span className="text-xs text-[var(--ss-faint)]">—</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Audit log ({audit.length})</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">Every payment event, newest first: order created, webhook received / verified / rejected, signature results, amount checks, activations, duplicates, expiry refusals, refunds.</p>
        {audit.length === 0 && <p className="mt-4 text-sm text-[var(--ss-muted)]">No payment events yet.</p>}
        {audit.length > 0 && (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full min-w-[640px] text-sm">
              <thead>
                <tr className="text-left text-xs uppercase tracking-wide text-[var(--ss-faint)]">
                  <th className="py-2 pr-3">When</th>
                  <th className="py-2 pr-3">Event</th>
                  <th className="py-2 pr-3">Order</th>
                  <th className="py-2 pr-3">User</th>
                  <th className="py-2">Detail</th>
                </tr>
              </thead>
              <tbody>
                {audit.map((e, i) => (
                  <tr key={i} className="border-t border-[var(--ss-line)] align-top">
                    <td className="py-2 pr-3 whitespace-nowrap">{e.at ? new Date(e.at).toLocaleString() : new Date(e.ts * 1000).toLocaleString()}</td>
                    <td className="py-2 pr-3">{e.event}</td>
                    <td className="py-2 pr-3 font-mono text-xs">{e.order_id ?? '—'}</td>
                    <td className="py-2 pr-3">{e.email ?? '—'}</td>
                    <td className="py-2">{e.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </AdminShell>
  );
}
