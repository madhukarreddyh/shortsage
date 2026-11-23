'use client';
import AdminShell from '@/components/AdminShell';
import { useEffect, useState } from 'react';
import {
  adminListBetaFeatures, adminCreateBetaFeature, adminUpdateBetaFeature,
  adminDeleteBetaFeature, adminReleaseBetaFeature, getAdminSession, type BetaFeature,
} from '@/lib/api';

/** Admin — beta features (early access, percentage rollout). Each
 *  feature carries TWO rollout percents the admin sets here: free %
 *  (0-100, default 0 — never all free users) and paid % (0-100,
 *  default 100 — all paid users). Assignment is deterministic per
 *  (user, feature), so the same user always gets the same answer.
 *
 *  Graduation: "Release to all users" sets both percents to 100,
 *  marks the feature "released" (the Beta badge comes off for
 *  everyone) and notifies all users. One-way — disable the feature
 *  instead if it must be pulled.
 *
 *  The registry starts EMPTY — the admin adds features as they
 *  ship. No feature here is fake; every row is a real registry
 *  entry. */
export default function AdminBetaFeaturesPage() {
  const [features, setFeatures] = useState<BetaFeature[] | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [freePct, setFreePct] = useState(0);
  const [paidPct, setPaidPct] = useState(100);
  const [enabled, setEnabled] = useState(false);
  const [busy, setBusy] = useState(false);
  const [percents, setPercents] = useState<Record<string, { free: number; paid: number }>>({});
  const [confirmRelease, setConfirmRelease] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);

  function token(): string {
    const session = getAdminSession();
    if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
    return session.token;
  }

  async function load() {
    try {
      setFeatures(await adminListBetaFeatures(token()));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load beta features.');
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  function pctValue(feature: BetaFeature, which: 'free' | 'paid'): number {
    const draft = percents[feature.id];
    if (draft) return which === 'free' ? draft.free : draft.paid;
    return which === 'free' ? feature.free_rollout_percent : feature.paid_rollout_percent;
  }

  function setPctValue(feature: BetaFeature, which: 'free' | 'paid', value: number) {
    const clamped = Math.max(0, Math.min(100, Math.floor(Number.isNaN(value) ? 0 : value)));
    setPercents((prev) => ({
      ...prev,
      [feature.id]: {
        free: which === 'free' ? clamped : pctValue(feature, 'free'),
        paid: which === 'paid' ? clamped : pctValue(feature, 'paid'),
      },
    }));
  }

  async function handleCreate() {
    setError(''); setMessage('');
    if (!name.trim()) {
      setError('A feature name is required.');
      return;
    }
    setBusy(true);
    try {
      await adminCreateBetaFeature(token(), {
        name: name.trim(), description: description.trim(),
        enabled, free_rollout_percent: freePct, paid_rollout_percent: paidPct,
      });
      setName(''); setDescription(''); setFreePct(0); setPaidPct(100); setEnabled(false);
      setMessage('Beta feature created.');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not create the beta feature.');
    } finally {
      setBusy(false);
    }
  }

  async function handleSavePercents(feature: BetaFeature) {
    setError(''); setMessage('');
    try {
      await adminUpdateBetaFeature(token(), feature.id, {
        free_rollout_percent: pctValue(feature, 'free'),
        paid_rollout_percent: pctValue(feature, 'paid'),
      });
      setMessage(`Rollout saved for “${feature.name}”.`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save the rollout.');
    }
  }

  async function handleToggle(feature: BetaFeature) {
    setError(''); setMessage('');
    try {
      await adminUpdateBetaFeature(token(), feature.id, { enabled: !feature.enabled });
      setMessage(feature.enabled ? `“${feature.name}” disabled.` : `“${feature.name}” enabled — users who get it were notified.`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not change the feature.');
    }
  }

  async function handleRelease(feature: BetaFeature) {
    if (confirmRelease !== feature.id) {
      setConfirmRelease(feature.id);
      return;
    }
    setConfirmRelease(null);
    setError(''); setMessage('');
    try {
      await adminReleaseBetaFeature(token(), feature.id);
      setMessage(`“${feature.name}” released to all users — the Beta badge is off and every user was notified.`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not release the feature.');
    }
  }

  async function handleDelete(feature: BetaFeature) {
    if (confirmDelete !== feature.id) {
      setConfirmDelete(feature.id);
      return;
    }
    setConfirmDelete(null);
    setError(''); setMessage('');
    try {
      await adminDeleteBetaFeature(token(), feature.id);
      setMessage(`“${feature.name}” deleted.`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not delete the feature.');
    }
  }

  return (
    <AdminShell active="beta" title="Beta features (early access)" description="Percentage rollout per feature — staged, then released to everyone.">
      {error && <p className="mb-4 rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-2 text-sm text-rose-300">{error}</p>}
      {message && <p className="mb-4 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-4 py-2 text-sm text-emerald-300">{message}</p>}

      <section className="card">
        <h2 className="text-lg font-semibold text-[#F8FAFC]">Add a beta feature</h2>
        <p className="mt-1 text-sm text-[#94A3B8]">
          Free rollout defaults to 0% (never all free users); paid rollout defaults to 100% (all paid users).
          Assignment is deterministic — the same user always gets the same answer. Users who don’t get a feature simply don’t see it.
        </p>
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          <div>
            <label className="label" htmlFor="beta-name">Feature name</label>
            <input id="beta-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={80} placeholder="e.g. Smart captions v2" className="input" />
          </div>
          <div>
            <label className="label" htmlFor="beta-description">Description</label>
            <input id="beta-description" value={description} onChange={(e) => setDescription(e.target.value)} maxLength={500} placeholder="What does it do?" className="input" />
          </div>
          <div>
            <label className="label" htmlFor="beta-free">Free users — rollout % (0–100)</label>
            <input id="beta-free" type="number" min={0} max={100} value={freePct} onChange={(e) => setFreePct(Math.max(0, Math.min(100, Number(e.target.value) || 0)))} className="input" />
          </div>
          <div>
            <label className="label" htmlFor="beta-paid">Paid users — rollout % (0–100)</label>
            <input id="beta-paid" type="number" min={0} max={100} value={paidPct} onChange={(e) => setPaidPct(Math.max(0, Math.min(100, Number(e.target.value) || 0)))} className="input" />
          </div>
        </div>
        <label className="mt-4 flex items-center gap-2 text-sm text-[#E3E1E9]">
          <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
          Enabled now (users who get it are notified when it is created enabled)
        </label>
        <button type="button" onClick={handleCreate} disabled={busy} className="btn-primary mt-4">
          {busy ? 'Creating…' : 'Create beta feature'}
        </button>
      </section>

      <section className="mt-6">
        {features === null ? (
          <p className="text-sm text-[#94A3B8]">Loading…</p>
        ) : features.length === 0 ? (
          <div className="card">
            <p className="text-sm text-[#94A3B8]">No beta features yet. The registry starts empty — add the first feature above when one ships.</p>
          </div>
        ) : (
          <ul className="space-y-4">
            {features.map((feature) => (
              <li key={feature.id} className="card">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="text-base font-semibold text-[#F8FAFC]">{feature.name}</h3>
                      {feature.status === 'released' ? (
                        <span className="rounded-full bg-emerald-500/20 px-2 py-0.5 text-[11px] font-semibold text-emerald-300">Released to all</span>
                      ) : (
                        <span className="rounded-full bg-violet-500/20 px-2 py-0.5 text-[11px] font-semibold text-violet-300">Beta</span>
                      )}
                      <span className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${feature.enabled ? 'bg-emerald-500/20 text-emerald-300' : 'bg-white/10 text-[#94A3B8]'}`}>
                        {feature.enabled ? 'Enabled' : 'Disabled'}
                      </span>
                    </div>
                    {feature.description && <p className="mt-1 text-sm text-[#94A3B8]">{feature.description}</p>}
                    {feature.recipients && (
                      <p className="mt-1 text-xs text-[#64748B]">
                        Reaches about {feature.recipients.recipients} of {feature.recipients.known_users} known users
                        {' '}({feature.recipients.paid_recipients} paid, {feature.recipients.free_recipients} free)
                      </p>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <button type="button" onClick={() => handleToggle(feature)} className="btn-ghost text-sm">
                      {feature.enabled ? 'Disable' : 'Enable'}
                    </button>
                    {feature.status !== 'released' && (
                      <button
                        type="button"
                        onClick={() => handleRelease(feature)}
                        className={`rounded-lg px-3 py-1.5 text-sm font-semibold ${
                          confirmRelease === feature.id
                            ? 'bg-emerald-600 text-white'
                            : 'bg-emerald-500/15 text-emerald-300 hover:bg-emerald-500/25'
                        }`}
                      >
                        {confirmRelease === feature.id ? 'Click again to release to all users' : 'Release to all users'}
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => handleDelete(feature)}
                      className={`rounded-lg px-3 py-1.5 text-sm font-semibold ${
                        confirmDelete === feature.id
                          ? 'bg-rose-600 text-white'
                          : 'bg-rose-500/15 text-rose-300 hover:bg-rose-500/25'
                      }`}
                    >
                      {confirmDelete === feature.id ? 'Click again to confirm delete' : 'Delete'}
                    </button>
                  </div>
                </div>
                {feature.status !== 'released' && (
                  <div className="mt-4 grid gap-4 sm:grid-cols-[1fr_1fr_auto] sm:items-end">
                    <div>
                      <label className="label" htmlFor={`beta-free-${feature.id}`}>Free users — rollout %</label>
                      <input
                        id={`beta-free-${feature.id}`} type="number" min={0} max={100}
                        value={pctValue(feature, 'free')}
                        onChange={(e) => setPctValue(feature, 'free', Number(e.target.value))}
                        className="input"
                      />
                    </div>
                    <div>
                      <label className="label" htmlFor={`beta-paid-${feature.id}`}>Paid users — rollout %</label>
                      <input
                        id={`beta-paid-${feature.id}`} type="number" min={0} max={100}
                        value={pctValue(feature, 'paid')}
                        onChange={(e) => setPctValue(feature, 'paid', Number(e.target.value))}
                        className="input"
                      />
                    </div>
                    <button type="button" onClick={() => handleSavePercents(feature)} className="btn-primary text-sm">
                      Save rollout
                    </button>
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>
    </AdminShell>
  );
}
