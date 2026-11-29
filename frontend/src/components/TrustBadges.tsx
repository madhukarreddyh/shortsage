'use client';
import { useEffect, useState } from 'react';
import { ShieldCheck } from 'lucide-react';
import { fetchPaymentGateways } from '@/lib/api';

/** Payment gateway trust badges — the gateways ShortSage accepts
 *  payments through, as plain text chips in each gateway's brand
 *  colour (the new studio design). The names come from the server
 *  (GET /api/payments/gateways) so the badges never drift from the
 *  backend; the static list is only a fallback when that request
 *  fails. These are TRUST SIGNALS, not a list of payment methods
 *  you can use: only gateways that are configured AND enabled AND
 *  accept your currency are ever offered at checkout. The badges
 *  never imply an unconfigured gateway is available to pay with. */
type Theme = 'dark' | 'light';

function readTheme(): Theme {
  if (typeof window === 'undefined') return 'dark';
  try {
    return window.localStorage.getItem('shortsage-theme') === 'light' ? 'light' : 'dark';
  } catch {
    return 'dark';
  }
}

const FALLBACK_NAMES = ['Razorpay', 'PayU', 'Easybuzz', 'Cashfree', 'PhonePe', 'Paytm', 'Stripe', 'PayPal'];

// Server name -> display name (the design spells it "Easebuzz").
const DISPLAY_NAMES: Record<string, string> = { Easybuzz: 'Easebuzz' };

// Gateway brand colours for the chips. Light-theme values are the
// deeper shades so the pale blues stay readable on white.
const CHIP_COLORS: Record<string, { dark: string; light: string }> = {
  Razorpay: { dark: '#4285F4', light: '#1a73e8' },
  PayU: { dark: '#93c5fd', light: '#2563eb' },
  Easybuzz: { dark: '#38bdf8', light: '#0284c7' },
  Cashfree: { dark: '#34d399', light: '#059669' },
  PhonePe: { dark: '#a855f7', light: '#7e22ce' },
  Paytm: { dark: '#00b9f5', light: '#0284c7' },
  Stripe: { dark: '#6366f1', light: '#4f46e5' },
  PayPal: { dark: '#0079c1', light: '#005ea6' },
};

export default function TrustBadges() {
  const [names, setNames] = useState<string[] | null>(null);
  const [theme, setTheme] = useState<Theme>('dark');
  useEffect(() => {
    setTheme(readTheme());
    const sync = () => setTheme(readTheme());
    window.addEventListener('shortsage-theme-change', sync);
    window.addEventListener('storage', sync);
    return () => {
      window.removeEventListener('shortsage-theme-change', sync);
      window.removeEventListener('storage', sync);
    };
  }, []);
  useEffect(() => {
    let alive = true;
    fetchPaymentGateways()
      .then((g) => { if (alive && g.length > 0) setNames(g.map((x) => x.name)); })
      .catch(() => {});
    return () => { alive = false; };
  }, []);
  const list = names ?? FALLBACK_NAMES;
  return (
    <div aria-label="Payment trust badges" className="flex flex-col gap-6 md:flex-row md:items-center md:justify-between">
      <div className="space-y-2">
        <p className="flex items-center gap-2 text-xs font-medium text-[var(--ss-muted)]">
          <ShieldCheck size={16} className="text-emerald-500" aria-hidden />
          Secure payments
        </p>
        <p className="text-[11px] text-[var(--ss-faint)]">
          Payments are processed securely. Available payment methods depend on your plan and region.
        </p>
      </div>
      <ul className="flex flex-wrap items-center gap-4 text-xs font-bold">
        {list.map((n) => {
          const colors = CHIP_COLORS[n];
          return (
            <li
              key={n}
              className="rounded border border-[var(--ss-line-strong)] bg-[var(--ss-raised)] px-2.5 py-1"
              style={{ color: colors ? colors[theme] : undefined }}
            >
              {DISPLAY_NAMES[n] ?? n}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
