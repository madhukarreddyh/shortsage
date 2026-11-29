'use client';
import { useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import { ApiError, downloadMyInvoice, fetchMyInvoices, type Invoice } from '@/lib/api';
import { isSignedIn } from '@/lib/auth';

/** My invoices — signed-in only. One invoice per verified payment
 *  (plan purchase, top-up, renewal). List + view + download a
 *  printable invoice. There is no delete: invoices are permanent
 *  records. A 401 (dead session) sends the user back to /login. */
export default function InvoicesPage() {
  const router = useRouter();
  const [invoices, setInvoices] = useState<Invoice[] | null>(null);
  const [selected, setSelected] = useState<Invoice | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [downloading, setDownloading] = useState('');
  const [ready, setReady] = useState(false);

  function toLogin() {
    router.push('/login?next=/dashboard/invoices');
  }

  function formatDate(value: string | null): string {
    if (!value) return '—';
    const d = new Date(value);
    if (Number.isNaN(d.getTime())) return value;
    return `${String(d.getUTCDate()).padStart(2, '0')}/${String(d.getUTCMonth() + 1).padStart(2, '0')}/${d.getUTCFullYear()}`;
  }

  function formatAmount(inv: Invoice): string {
    const symbol = inv.currency === 'INR' ? '₹' : inv.currency === 'USD' ? '$' : '';
    return `${symbol}${inv.amount.toFixed(2)} ${inv.currency}`;
  }

  async function load() {
    setBusy(true); setError('');
    try {
      setInvoices(await fetchMyInvoices());
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) { toLogin(); return; }
      setError(err instanceof Error ? err.message : 'Could not load invoices.');
      setInvoices([]);
    }
    setBusy(false);
  }

  useEffect(() => {
    setReady(true);
    if (!isSignedIn()) { toLogin(); return; }
    load();
    /* eslint-disable-next-line react-hooks/exhaustive-deps */
  }, []);

  async function onDownload(inv: Invoice) {
    setDownloading(inv.invoice_number); setError('');
    try { await downloadMyInvoice(inv.invoice_number); }
    catch (err) { setError(err instanceof Error ? err.message : 'Download failed.'); }
    setDownloading('');
  }

  if (!ready) return null;

  return (
    <main className="mx-auto max-w-3xl px-4 py-6">
      <h1 className="text-2xl font-bold">My invoices</h1>
      <p className="mt-1 text-sm text-[var(--ss-muted)]">
        One invoice for every payment — plan purchase, top-up, and renewal.
        Invoices are permanent records and cannot be deleted.
      </p>
      {error && <p className="mt-4 rounded border border-red-400 bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p>}
      {busy && <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading invoices…</p>}
      {!busy && invoices !== null && invoices.length === 0 && (
        <p className="mt-4 text-sm text-[var(--ss-muted)]">
          No invoices yet. Your first invoice appears here after your first verified payment.
        </p>
      )}
      {!busy && invoices !== null && invoices.length > 0 && (
        <ul className="mt-4 space-y-2">
          {invoices.map((inv) => (
            <li key={inv.invoice_number} className="rounded border border-[var(--ss-line)] bg-[var(--ss-surface)] p-3">
              <button type="button" onClick={() => setSelected(selected?.invoice_number === inv.invoice_number ? null : inv)}
                className="flex w-full items-center justify-between gap-2 text-left">
                <span>
                  <span className="font-semibold">{inv.invoice_number}</span>
                  <span className="ml-2 text-sm text-[var(--ss-muted)]">{formatDate(inv.created_at)}</span>
                  <span className="block text-sm text-[var(--ss-muted)]">
                    {inv.plan_name ?? inv.plan_slug ?? '—'} · {formatAmount(inv)}
                  </span>
                </span>
                <span className="shrink-0 rounded bg-green-100 px-2 py-0.5 text-xs font-semibold text-green-800">
                  {inv.status.toUpperCase()}
                </span>
              </button>
              {selected?.invoice_number === inv.invoice_number && (
                <div className="mt-3 border-t border-[var(--ss-line)] pt-3 text-sm">
                  <dl className="grid grid-cols-2 gap-x-4 gap-y-1">
                    <dt className="text-[var(--ss-muted)]">Billed to</dt><dd>{inv.user_name ?? inv.user_email}</dd>
                    <dt className="text-[var(--ss-muted)]">Email</dt><dd>{inv.user_email}</dd>
                    <dt className="text-[var(--ss-muted)]">Transaction ID</dt><dd className="break-all">{inv.transaction_id ?? '—'}</dd>
                    <dt className="text-[var(--ss-muted)]">Billing period</dt><dd>{inv.billing_period ?? '—'}</dd>
                    <dt className="text-[var(--ss-muted)]">Start date</dt><dd>{formatDate(inv.start_date)}</dd>
                    <dt className="text-[var(--ss-muted)]">Expiry date</dt><dd>{formatDate(inv.expiry_date)}</dd>
                    <dt className="text-[var(--ss-muted)]">Amount</dt><dd className="font-semibold">{formatAmount(inv)}</dd>
                  </dl>
                  <button type="button" onClick={() => onDownload(inv)} disabled={downloading === inv.invoice_number}
                    className="mt-3 rounded bg-[var(--ss-accent)] px-3 py-1.5 text-sm font-semibold text-black disabled:opacity-50">
                    {downloading === inv.invoice_number ? 'Downloading…' : 'Download invoice'}
                  </button>
                  <p className="mt-2 text-xs text-[var(--ss-muted)]">
                    The download is a printable invoice — print it or save it as PDF from your browser.
                  </p>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </main>
  );
}
