'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  adminFetchSecurityReports, adminUpdateSecurityReport,
  type SecurityReport, type SecurityStatus,
} from '@/lib/api';

/** Admin triage for security reports. Newest first, filter by status
 *  and severity. Status moves follow the chain new → triaging →
 *  confirmed → fixed → rewarded, or declined from any open state.
 *  The reward is the admin's choice per report — money (rupees),
 *  processing minutes, or a public thanks. No reward is promised
 *  anywhere; only a thanks-marked report can appear in the public
 *  hall of fame (and only with the reporter's consent). */
const NEXT: Record<SecurityStatus, SecurityStatus[]> = {
  new: ['triaging', 'declined'],
  triaging: ['confirmed', 'declined'],
  confirmed: ['fixed', 'declined'],
  fixed: ['rewarded', 'declined'],
  rewarded: [],
  declined: [],
};

const STATUS_LABEL: Record<SecurityStatus, string> = {
  new: 'New', triaging: 'Triaging', confirmed: 'Confirmed',
  fixed: 'Fixed', rewarded: 'Rewarded', declined: 'Declined',
};

export default function AdminSecurityReports() {
  const [rows, setRows] = useState<SecurityReport[] | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [severityFilter, setSeverityFilter] = useState('');
  const [selected, setSelected] = useState<SecurityReport | null>(null);
  const [notes, setNotes] = useState('');
  const [rewardType, setRewardType] = useState('');
  const [rewardAmount, setRewardAmount] = useState('');
  const [rewardMinutes, setRewardMinutes] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      const data = await adminFetchSecurityReports(
        statusFilter || undefined, severityFilter || undefined);
      setRows(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load security reports.');
    }
  }

  useEffect(() => { load(); }, [statusFilter, severityFilter]); // eslint-disable-line react-hooks/exhaustive-deps

  function openReport(r: SecurityReport) {
    setSelected(r);
    setNotes(r.admin_notes || '');
    setRewardType(r.reward_type ?? '');
    setRewardAmount(r.reward_amount === null || r.reward_amount === undefined ? '' : String(r.reward_amount));
    setRewardMinutes(r.reward_minutes === null || r.reward_minutes === undefined ? '' : String(r.reward_minutes));
    setError('');
    setMessage('');
  }

  async function save(patch: Partial<Pick<SecurityReport, 'status' | 'admin_notes' | 'reward_type' | 'reward_amount' | 'reward_minutes'>>) {
    if (!selected) return;
    setBusy(true);
    setError('');
    setMessage('');
    try {
      const updated = await adminUpdateSecurityReport(selected.id, patch);
      setRows((prev) => (prev ?? []).map((r) => (r.id === updated.id ? updated : r)));
      setSelected(updated);
      setMessage(`Saved: report ${updated.id} is now ${STATUS_LABEL[updated.status]}.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save the report.');
    }
    setBusy(false);
  }

  async function saveDetails() {
    const amount = rewardAmount.trim() === '' ? null : Number(rewardAmount);
    const minutes = rewardMinutes.trim() === '' ? null : Number(rewardMinutes);
    if (amount !== null && (!Number.isFinite(amount) || amount < 0)) {
      setError('Reward amount must be a number (0 or more).');
      return;
    }
    if (minutes !== null && (!Number.isInteger(minutes) || minutes < 0)) {
      setError('Reward minutes must be a whole number (0 or more).');
      return;
    }
    await save({ admin_notes: notes, reward_type: (rewardType || null) as SecurityReport['reward_type'], reward_amount: amount, reward_minutes: minutes });
  }

  const newCount = (rows ?? []).filter((r) => r.status === 'new').length;

  return (
    <AdminShell active="security-reports" title="Security reports" description="Bug bounty reports from the public /security page — newest first. Reporters never see each other's reports.">
      {error && <p role="alert" className="mb-4 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mb-4 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
      <div className="mb-4 flex flex-wrap gap-3">
        <label className="flex items-center gap-2 text-sm text-gray-300">
          Status
          <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)} className="rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-sm text-white">
            <option value="">All</option>
            {(['new', 'triaging', 'confirmed', 'fixed', 'rewarded', 'declined'] as SecurityStatus[]).map((s) => (
              <option key={s} value={s}>{STATUS_LABEL[s]}</option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-2 text-sm text-gray-300">
          Severity
          <select value={severityFilter} onChange={(e) => setSeverityFilter(e.target.value)} className="rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-sm text-white">
            <option value="">All</option>
            <option value="critical">Critical</option>
            <option value="high">High</option>
            <option value="medium">Medium</option>
            <option value="low">Low</option>
          </select>
        </label>
      </div>
      {rows === null ? (
        <p className="text-sm text-gray-400">Loading…</p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-gray-400">No security reports yet.</p>
      ) : (
        <>
          <p className="mb-4 text-sm text-gray-400">{newCount} new · {rows.length} total</p>
          <ul className="space-y-4">
            {rows.map((r) => (
              <li key={r.id} className={`rounded-2xl border p-5 ${r.status === 'new' ? 'border-white/10 bg-[var(--ss-surface)]' : 'border-white/5 bg-white/[0.02]'}`}>
                <button type="button" className="w-full text-left" onClick={() => openReport(r)}>
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                      <p className="font-semibold text-white">{r.title}</p>
                      <p className="mt-1 text-sm text-gray-400">
                        {r.reporter_name ?? 'Anonymous researcher'} · {r.contact_email} · {new Date(r.created_at * 1000).toLocaleString('en-IN')}
                      </p>
                    </div>
                    <span className="flex gap-2">
                      <span className="rounded-full bg-white/10 px-2.5 py-0.5 text-[11px] font-semibold text-gray-200">{r.severity}</span>
                      <span className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${r.status === 'new' ? 'bg-[var(--ss-accent)] text-black' : 'bg-gray-600 text-white'}`}>{STATUS_LABEL[r.status]}</span>
                    </span>
                  </div>
                </button>
                {selected?.id === r.id && (
                  <div className="mt-4 border-t border-white/10 pt-4">
                    <p className="text-sm font-medium text-gray-200">What is the problem?</p>
                    <p className="mt-1 whitespace-pre-wrap text-sm leading-relaxed text-gray-300">{r.description}</p>
                    <p className="mt-3 text-sm font-medium text-gray-200">Steps to reproduce</p>
                    <p className="mt-1 whitespace-pre-wrap text-sm leading-relaxed text-gray-300">{r.steps}</p>
                    <p className="mt-3 text-xs text-gray-500">
                      Hall of fame consent: {r.hall_of_fame_consent ? 'yes' : 'no'}
                      {r.reward_type ? ` · Reward: ${r.reward_type}` : ''}
                      {r.reward_amount !== null && r.reward_amount !== undefined ? ` · Reward amount: ${r.reward_amount}` : ''}
                      {r.reward_minutes !== null && r.reward_minutes !== undefined ? ` · Reward minutes: ${r.reward_minutes}` : ''}
                    </p>
                    <div className="mt-4 grid gap-4 sm:grid-cols-2">
                      <div>
                        <label htmlFor="sec-notes" className="mb-1 block text-sm font-medium text-gray-300">Admin notes</label>
                        <textarea id="sec-notes" value={notes} onChange={(e) => setNotes(e.target.value)} rows={3} maxLength={5000}
                          placeholder="What did you find? What is the fix?"
                          className="w-full rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-sm text-white placeholder:text-gray-500" />
                      </div>
                      <div className="space-y-3">
                        <div>
                          <label htmlFor="sec-reward-type" className="mb-1 block text-sm font-medium text-gray-300">Reward (your choice — nothing is promised)</label>
                          <select id="sec-reward-type" value={rewardType} onChange={(e) => setRewardType(e.target.value)}
                            className="w-full rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-sm text-white">
                            <option value="">No reward</option>
                            <option value="money">Money (rupees)</option>
                            <option value="minutes">Processing minutes</option>
                            <option value="thanks">Public thanks (hall of fame)</option>
                          </select>
                        </div>
                        <div>
                          <label htmlFor="sec-reward-amount" className="mb-1 block text-sm font-medium text-gray-300">Reward amount (rupees, for money only)</label>
                          <input id="sec-reward-amount" value={rewardAmount} onChange={(e) => setRewardAmount(e.target.value)} inputMode="decimal"
                            placeholder="Leave empty unless the reward is money"
                            className="w-full rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-sm text-white placeholder:text-gray-500" />
                        </div>
                        <div>
                          <label htmlFor="sec-reward-minutes" className="mb-1 block text-sm font-medium text-gray-300">Reward minutes (for minutes only)</label>
                          <input id="sec-reward-minutes" value={rewardMinutes} onChange={(e) => setRewardMinutes(e.target.value)} inputMode="numeric"
                            placeholder="Processing minutes as a thank-you"
                            className="w-full rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-sm text-white placeholder:text-gray-500" />
                        </div>
                      </div>
                    </div>
                    <div className="mt-4 flex flex-wrap items-center gap-2">
                      <button type="button" className="btn-primary" onClick={saveDetails} disabled={busy}>{busy ? 'Saving…' : 'Save notes & reward'}</button>
                      {NEXT[r.status].map((s) => (
                        <button key={s} type="button" className="btn-ghost" disabled={busy}
                          onClick={() => save({ status: s })}>
                          Mark {STATUS_LABEL[s].toLowerCase()}
                        </button>
                      ))}
                      <a href={`mailto:${r.contact_email}`} className="text-sm text-brand underline underline-offset-2">Reply by email</a>
                    </div>
                  </div>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
    </AdminShell>
  );
}
