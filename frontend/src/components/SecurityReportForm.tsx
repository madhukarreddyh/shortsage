'use client';
import { useState } from 'react';
import { submitSecurityReport, type SecuritySeverity } from '@/lib/api';

/** Public bug bounty report form. No login needed. The server
 *  validates and rate-limits it. The reporter never sees the report
 *  back — only a thank-you and the report id. */
export default function SecurityReportForm() {
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [steps, setSteps] = useState('');
  const [severity, setSeverity] = useState<SecuritySeverity>('medium');
  const [email, setEmail] = useState('');
  const [name, setName] = useState('');
  const [consent, setConsent] = useState(false);
  const [err, setErr] = useState('');
  const [sent, setSent] = useState('');
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (title.trim().length < 5 || description.trim().length < 10 || steps.trim().length < 10) {
      setErr('Please add a title (at least 5 characters), a description and steps to reproduce (at least 10 characters each).');
      return;
    }
    if (!/.+@.+\..+/.test(email.trim())) {
      setErr('Please enter a valid email address so we can reply to you.');
      return;
    }
    setErr('');
    setBusy(true);
    try {
      const res = await submitSecurityReport({
        title: title.trim(),
        description: description.trim(),
        steps: steps.trim(),
        severity,
        contact_email: email.trim(),
        reporter_name: name.trim() || undefined,
        hall_of_fame_consent: consent,
      });
      setSent(`Thank you. Your report is in (reference ${res.id}). We will look into it and reply to your email.`);
      setTitle('');
      setDescription('');
      setSteps('');
      setEmail('');
      setName('');
      setConsent(false);
    } catch (e2) {
      setErr(e2 instanceof Error ? e2.message : 'Could not send the report. Please try again later.');
    }
    setBusy(false);
  }

  if (sent) {
    return (
      <div role="status" className="rounded-2xl border border-green-500/40 bg-green-500/10 p-5">
        <p className="font-semibold text-green-300">Report sent</p>
        <p className="mt-1 text-sm leading-relaxed text-gray-300">{sent}</p>
        <button type="button" className="btn-ghost mt-4" onClick={() => setSent('')}>Send another report</button>
      </div>
    );
  }

  return (
    <form onSubmit={submit} className="space-y-4">
      <div>
        <label htmlFor="sec-title" className="mb-1 block text-sm font-medium text-gray-300">Title</label>
        <input id="sec-title" value={title} onChange={(e) => setTitle(e.target.value)} maxLength={200}
          placeholder="Short title, for example: anyone can change another user's plan"
          className="w-full rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-sm text-white placeholder:text-gray-500" />
      </div>
      <div>
        <label htmlFor="sec-desc" className="mb-1 block text-sm font-medium text-gray-300">What is the problem?</label>
        <textarea id="sec-desc" value={description} onChange={(e) => setDescription(e.target.value)} rows={4} maxLength={5000}
          placeholder="Describe the problem in plain words: what can go wrong, and who is affected?"
          className="w-full rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-sm text-white placeholder:text-gray-500" />
      </div>
      <div>
        <label htmlFor="sec-steps" className="mb-1 block text-sm font-medium text-gray-300">Steps to reproduce</label>
        <textarea id="sec-steps" value={steps} onChange={(e) => setSteps(e.target.value)} rows={4} maxLength={5000}
          placeholder="1. Go to… 2. Click… 3. See… — enough detail that we can repeat it."
          className="w-full rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-sm text-white placeholder:text-gray-500" />
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <div>
          <label htmlFor="sec-severity" className="mb-1 block text-sm font-medium text-gray-300">How serious do you think it is?</label>
          <select id="sec-severity" value={severity} onChange={(e) => setSeverity(e.target.value as SecuritySeverity)}
            className="w-full rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-sm text-white">
            <option value="critical">Critical — data or money at risk right now</option>
            <option value="high">High — a real account or payment problem</option>
            <option value="medium">Medium — a real problem, limited impact</option>
            <option value="low">Low — small issue or hardening idea</option>
          </select>
        </div>
        <div>
          <label htmlFor="sec-email" className="mb-1 block text-sm font-medium text-gray-300">Your email (so we can reply)</label>
          <input id="sec-email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} maxLength={254}
            placeholder="you@example.com"
            className="w-full rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-sm text-white placeholder:text-gray-500" />
        </div>
      </div>
      <div>
        <label htmlFor="sec-name" className="mb-1 block text-sm font-medium text-gray-300">Your name or handle (optional)</label>
        <input id="sec-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={100}
          placeholder="Only used for the hall of fame, and only if you agree below"
          className="w-full rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-sm text-white placeholder:text-gray-500" />
      </div>
      <label className="flex items-start gap-2 text-sm text-gray-300">
        <input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} className="mt-0.5" />
        <span>If this problem is fixed and you thank me publicly, you may list my name or handle in the hall of fame on this page.</span>
      </label>
      {err && <p role="alert" className="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{err}</p>}
      <button type="submit" disabled={busy} className="btn-primary">
        {busy ? 'Sending…' : 'Send report'}
      </button>
      <p className="text-xs text-gray-500">Your report is private. Nobody except the ShortSage team can see it, and you cannot see other people&apos;s reports.</p>
    </form>
  );
}
