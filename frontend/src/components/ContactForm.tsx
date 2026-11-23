'use client';
import { Suspense, useEffect, useState } from 'react';
import { useSearchParams } from 'next/navigation';
import { fetchPlans, submitContact, type Plan } from '@/lib/api';

/** Real contact form (replaces the old local-only fake). Sends to
 *  POST /api/contact — server-validated, rate-limited, stored for
 *  the admin panel. Success message is exactly:
 *  "Thanks, we will reply within 1 to 2 working days." */
function ContactFormInner() {
  const searchParams = useSearchParams();
  const planParam = (searchParams.get('plan') ?? '').trim();
  const [plans, setPlans] = useState<Plan[]>([]);
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [company, setCompany] = useState('');
  const [planInterest, setPlanInterest] = useState('General question');
  const [minutes, setMinutes] = useState('');
  const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState(false);

  // Plan interest: pre-filled from ?plan= (slug or name, e.g.
  // ?plan=business → "Business"). No param → "General question".
  useEffect(() => {
    (async () => {
      try {
        const p = await fetchPlans();
        setPlans(p);
        const match = planParam
          ? p.find((x) => x.slug.toLowerCase() === planParam.toLowerCase() || x.name.toLowerCase() === planParam.toLowerCase())
          : null;
        setPlanInterest(match ? match.name : 'General question');
      } catch {
        setPlanInterest(planParam.toLowerCase() === 'business' ? 'Business' : 'General question');
      }
    })();
  }, [planParam]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim() || !/.+@.+\..+/.test(email) || msg.trim().length < 10) {
      setErr('Please enter your name, a valid email, and a message of at least 10 characters.');
      return;
    }
    const mins = minutes.trim() === '' ? null : Number(minutes);
    if (mins !== null && (!Number.isFinite(mins) || mins < 0)) {
      setErr('Approx. video minutes per month must be a number (0 or more).');
      return;
    }
    setErr('');
    setBusy(true);
    try {
      await submitContact({
        name: name.trim(),
        email: email.trim(),
        company: company.trim() || undefined,
        plan_interest: planInterest || 'General question',
        minutes_per_month: mins,
        message: msg.trim(),
      });
      setSent(true);
    } catch (e2) {
      setErr(e2 instanceof Error ? e2.message : 'Could not send your message. Please try again.');
    }
    setBusy(false);
  }

  if (sent) {
    return (
      <div className="pricing-card mt-8 p-6" role="status">
        <p className="text-ok">Thanks, we will reply within 1 to 2 working days.</p>
      </div>
    );
  }

  const planOptions = ['General question', ...plans.map((p) => p.name)];

  return (
    <form onSubmit={submit} className="pricing-card mt-8 space-y-4 p-6">
      <div>
        <label className="field-label" htmlFor="c-name">Name</label>
        <input id="c-name" className="field" value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" />
      </div>
      <div>
        <label className="field-label" htmlFor="c-email">Email</label>
        <input id="c-email" type="email" className="field" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" />
      </div>
      <div>
        <label className="field-label" htmlFor="c-company">Company / channel name <span className="text-faint font-normal">(optional)</span></label>
        <input id="c-company" className="field" value={company} onChange={(e) => setCompany(e.target.value)} autoComplete="organization" />
      </div>
      <div>
        <label className="field-label" htmlFor="c-plan">Plan interest</label>
        <select id="c-plan" className="field" value={planInterest} onChange={(e) => setPlanInterest(e.target.value)}>
          {planOptions.map((opt) => (
            <option key={opt} value={opt}>{opt}</option>
          ))}
        </select>
      </div>
      <div>
        <label className="field-label" htmlFor="c-minutes">Approx. video minutes per month <span className="text-faint font-normal">(optional)</span></label>
        <input id="c-minutes" type="number" min={0} inputMode="numeric" className="field" value={minutes} onChange={(e) => setMinutes(e.target.value)} placeholder="e.g. 500" />
      </div>
      <div>
        <label className="field-label" htmlFor="c-msg">Message</label>
        <textarea id="c-msg" rows={5} className="field" value={msg} onChange={(e) => setMsg(e.target.value)} placeholder="Tell us about your videos, your team, and what you need." />
      </div>
      {err && <p role="alert" className="text-bad text-sm">{err}</p>}
      <button className="btn-brand" type="submit" disabled={busy}>
        {busy ? 'Sending…' : 'Send message'}
      </button>
    </form>
  );
}

export default function ContactForm() {
  return (
    <Suspense fallback={<div className="pricing-card mt-8 p-6 text-sm text-muted">Loading…</div>}>
      <ContactFormInner />
    </Suspense>
  );
}
