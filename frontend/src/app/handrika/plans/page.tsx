'use client';
import AdminShell from '@/components/AdminShell';
import { useEffect, useState } from 'react';
import { adminFetchPlans, adminUpdatePlan, adminCreatePlan, adminDeletePlan, adminListSubscriptions, adminGetSmtp, adminUpdateSmtp, adminGetAuthMethods, adminUpdateAuthMethods, getAdminSession, clearAdminSession, qualityLabel, QUALITY_OPTIONS, retentionLabel, type AuthMethods, type Plan } from '@/lib/api';

type Smtp = { smtp_host: string; smtp_port: number; smtp_user: string; smtp_from: string; smtp_use_tls: boolean; smtp_configured: boolean };

const NUM_FIELDS: { key: keyof Plan; label: string }[] = [
  { key: 'price_inr', label: 'Price ₹ / month' },
  { key: 'price_usd', label: 'Price $ / month' },
  { key: 'minutes_monthly', label: 'Minutes / month' },
  { key: 'clips_per_month', label: 'Clips / month' },
  { key: 'clips_per_video', label: 'Max clips per video (max 20)' },
  { key: 'max_duration_min', label: 'Max video length (min)' },
  { key: 'max_file_mb', label: 'Max file size (MB)' },
  { key: 'storage_gb', label: 'Storage (GB)' },
  { key: 'seats', label: 'Seats' },
];

export default function AdminPlans() {
  const [token, setToken] = useState('');
  const [plans, setPlans] = useState<Plan[] | null>(null);
  const [smtp, setSmtp] = useState<Smtp | null>(null);
  const [smtpPassword, setSmtpPassword] = useState('');
  const [methods, setMethods] = useState<AuthMethods | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [drafts, setDrafts] = useState<Record<string, Plan>>({});
  const [newFeature, setNewFeature] = useState<Record<string, string>>({});
  const [adminEmail, setAdminEmail] = useState('');
  const [subCounts, setSubCounts] = useState<Record<string, number>>({});
  const [showCreate, setShowCreate] = useState(false);
  const [createDraft, setCreateDraft] = useState({
    slug: '', name: '', price_inr: 0, price_usd: 0,
    yearly_discount_pct: 20, yearly_price_inr: null as number | null,
    yearly_price_usd: null as number | null, yearly_enabled: true,
    minutes_monthly: 0, clips_per_month: 0, clips_per_video: 3,
    max_duration_min: 15, max_file_mb: 500, storage_gb: 0,
    quality: '1080x1920', watermark: true, translation: false,
    retention_days: 30 as number | null, seats: 1, enabled: true,
  });
  const [createFeatures, setCreateFeatures] = useState('');
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null);
  // Disabling a plan with subscribers only blocks NEW upgrades — it
  // never kicks existing subscribers off. Ask first, then apply.
  const [disableTarget, setDisableTarget] = useState<string | null>(null);

  // Signed in via /handrika/login? Load straight away — no token typing.
  useEffect(() => {
    const session = getAdminSession();
    if (session) {
      setAdminEmail(session.email);
      load();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function logOut() {
    clearAdminSession();
    setAdminEmail('');
    setPlans(null); setSmtp(null); setMethods(null);
    setMessage('Signed out. Sign in again at /handrika/login, or type the ADMIN_TOKEN below.');
  }

  async function load() {
    // No typed token needed when signed in: the API layer falls back
    // to the admin session token from /handrika/login.
    setBusy(true); setError(''); setMessage('');
    try {
      const [p, s, m] = await Promise.all([adminFetchPlans(token.trim()), adminGetSmtp(token.trim()).catch(() => null), adminGetAuthMethods(token.trim()).catch(() => null)]);
      setPlans(p); setSmtp(s); setMethods(m);
      setDrafts(Object.fromEntries(p.map((x) => [x.slug, x])));
      // Subscriber counts per plan (display only — the server is the
      // authority: it refuses a delete while anyone is subscribed).
      const subs = await adminListSubscriptions(token.trim()).catch(() => null);
      if (subs) {
        const counts: Record<string, number> = {};
        for (const sub of subs) counts[sub.plan_slug] = (counts[sub.plan_slug] ?? 0) + 1;
        setSubCounts(counts);
      }
      setMessage('Loaded. Changes here update the public pricing page immediately.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not load admin plans.'); setPlans(null); }
    setBusy(false);
  }

  function setDraft(slug: string, patch: Partial<Plan>) {
    setDrafts((d) => ({ ...d, [slug]: { ...d[slug], ...patch } }));
  }

  function onEnabledToggle(plan: Plan, checked: boolean) {
    // Turning a plan OFF with subscribers asks first — disabling only
    // blocks NEW upgrades; existing subscribers keep their plan.
    // Turning it back ON, or off with nobody on it, applies at once.
    if (!checked && (subCounts[plan.slug] ?? 0) > 0) {
      setDisableTarget(plan.slug);
      return;
    }
    setDraft(plan.slug, { enabled: checked });
  }

  async function save(slug: string) {
    const draft = drafts[slug];
    if (!draft) return;
    setBusy(true); setError(''); setMessage('');
    try {
      const updated = await adminUpdatePlan(token.trim(), slug, {
        name: draft.name, price_inr: draft.price_inr, price_usd: draft.price_usd,
        yearly_discount_pct: draft.yearly_discount_pct,
        yearly_price_inr: draft.yearly_price_inr,
        yearly_price_usd: draft.yearly_price_usd,
        yearly_enabled: draft.yearly_enabled,
        minutes_monthly: draft.minutes_monthly, clips_per_month: draft.clips_per_month,
        clips_per_video: Math.min(20, draft.clips_per_video),
        max_duration_min: draft.max_duration_min, max_file_mb: draft.max_file_mb,
        storage_gb: draft.storage_gb, retention_days: draft.retention_days,
        retention_options: draft.retention_options, quality: draft.quality,
        watermark: draft.watermark, translation: draft.translation,
        seats: draft.seats, enabled: draft.enabled, features: draft.features,
      });
      setPlans((ps) => (ps ?? []).map((p) => (p.slug === slug ? updated : p)));
      setDrafts((d) => ({ ...d, [slug]: updated }));
      setMessage(`${updated.name} saved — public pricing now shows the new values.`);
    } catch (e) { setError(e instanceof Error ? e.message : 'Save failed.'); }
    setBusy(false);
  }

  function retentionValue(draft: Plan): string {
    return draft.retention_days === null ? 'null' : String(draft.retention_days);
  }

  async function createPlan() {
    setBusy(true); setError(''); setMessage('');
    try {
      const created = await adminCreatePlan(token.trim(), {
        ...createDraft,
        slug: createDraft.slug.trim().toLowerCase(),
        name: createDraft.name.trim(),
        features: createFeatures.split('\n').map((f) => f.trim()).filter(Boolean),
        retention_options: createDraft.retention_days === null ? [null] : [createDraft.retention_days],
      });
      setPlans((ps) => [...(ps ?? []), created]);
      setDrafts((d) => ({ ...d, [created.slug]: created }));
      setShowCreate(false);
      setCreateDraft({ slug: '', name: '', price_inr: 0, price_usd: 0, yearly_discount_pct: 20, yearly_price_inr: null, yearly_price_usd: null, yearly_enabled: true, minutes_monthly: 0, clips_per_month: 0, clips_per_video: 3, max_duration_min: 15, max_file_mb: 500, storage_gb: 0, quality: '1080x1920', watermark: true, translation: false, retention_days: 30, seats: 1, enabled: true });
      setCreateFeatures('');
      setMessage(`${created.name} created — it now shows on the public pricing page.`);
    } catch (e) { setError(e instanceof Error ? e.message : 'Create failed.'); }
    setBusy(false);
  }

  async function deletePlan(slug: string) {
    setBusy(true); setError(''); setMessage('');
    try {
      const deleted = await adminDeletePlan(token.trim(), slug);
      setPlans((ps) => (ps ?? []).filter((p) => p.slug !== slug));
      setDrafts((d) => { const next = { ...d }; delete next[slug]; return next; });
      setSubCounts((c) => { const next = { ...c }; delete next[slug]; return next; });
      setDeleteTarget(null);
      setMessage(`${deleted.name} deleted.`);
    } catch (e) { setError(e instanceof Error ? e.message : 'Delete failed.'); }
    setBusy(false);
  }

  function onRetentionChange(slug: string, value: string) {
    const days = value === 'null' ? null : Number(value);
    const draft = drafts[slug];
    const options = draft.retention_options.includes(days as never) ? draft.retention_options : [...draft.retention_options, days as never];
    setDraft(slug, { retention_days: days, retention_options: options as (number | null)[] });
  }

  async function saveMethods() {
    if (!methods) return;
    setBusy(true); setError(''); setMessage('');
    try {
      const updated = await adminUpdateAuthMethods(token.trim(), methods);
      setMethods(updated);
      setMessage('Verification methods saved. Turning both off disables password recovery — at least one method must stay on for users to reset a password.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Verification methods save failed.'); }
    setBusy(false);
  }

  async function saveSmtp() {
    if (!smtp) return;
    setBusy(true); setError(''); setMessage('');
    try {
      const updated = await adminUpdateSmtp(token.trim(), { smtp_host: smtp.smtp_host, smtp_port: smtp.smtp_port, smtp_user: smtp.smtp_user, ...(smtpPassword ? { smtp_password: smtpPassword } : {}), smtp_from: smtp.smtp_from, smtp_use_tls: smtp.smtp_use_tls }) as Smtp;
      setSmtp(updated); setSmtpPassword('');
      setMessage('SMTP settings saved. The password is stored in a protected file on the server and is never shown again — leave the password box empty on later saves to keep it.');
    } catch (e) { setError(e instanceof Error ? e.message : 'SMTP save failed.'); }
    setBusy(false);
  }

  return (
    <AdminShell active="plans" title="Plans & Email">
      <p className="mt-2 text-gray-400">Pricing and features are admin-configurable — nothing here is hardcoded. Saving a plan updates the public pricing page. Clips per video can never exceed 20.</p>

      <div className="card mt-6 p-5">
        {adminEmail ? (
          <p className="text-sm text-gray-300">Signed in as <strong>{adminEmail}</strong>. <button className="text-violet-300 underline" onClick={logOut}>Log out</button> <a href="/handrika/login" className="ml-2 text-violet-300 underline">Admin sign-in</a></p>
        ) : (
          <p className="text-sm text-gray-300">Not signed in. <a href="/handrika/login" className="text-violet-300 underline">Sign in as admin</a> — or type the ADMIN_TOKEN below.</p>
        )}
        <label className="label mt-4" htmlFor="admin-token">Admin token (only needed if not signed in)</label>
        <div className="flex flex-col gap-3 sm:flex-row">
          <input id="admin-token" type="password" className="input flex-1" value={token} onChange={(e) => setToken(e.target.value)} placeholder="ADMIN_TOKEN from backend .env" autoComplete="off" />
          <button className="btn-primary justify-center" onClick={load} disabled={busy}>{busy ? 'Loading…' : 'Load plans'}</button>
        </div>
        <p className="mt-2 text-xs text-gray-500">Without a sign-in or a token the server returns 401; if ADMIN_TOKEN is not set on the server it returns 501. The token is kept only in this browser tab.</p>
        {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
        {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
      </div>

      {plans && (
        <>
        <section className="card mt-6 p-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 className="text-xl font-bold">Create a new plan</h2>
            <button type="button" className="btn-ghost" onClick={() => setShowCreate((v) => !v)}>{showCreate ? 'Hide form' : 'New plan'}</button>
          </div>
          {showCreate && (
            <div className="mt-4">
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                <div><label className="label" htmlFor="new-slug">Slug (unique, lowercase, a-z 0-9 - _)</label><input id="new-slug" className="input" value={createDraft.slug} onChange={(e) => setCreateDraft({ ...createDraft, slug: e.target.value })} placeholder="e.g. pro-plus" /></div>
                <div><label className="label" htmlFor="new-name">Name</label><input id="new-name" className="input" value={createDraft.name} onChange={(e) => setCreateDraft({ ...createDraft, name: e.target.value })} placeholder="e.g. Pro Plus" /></div>
                <div><label className="label" htmlFor="new-price-inr">Price ₹ / month</label><input id="new-price-inr" type="number" min={0} className="input" value={createDraft.price_inr} onChange={(e) => setCreateDraft({ ...createDraft, price_inr: Math.max(0, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-price-usd">Price $ / month</label><input id="new-price-usd" type="number" min={0} step="0.01" className="input" value={createDraft.price_usd} onChange={(e) => setCreateDraft({ ...createDraft, price_usd: Math.max(0, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-ydisc">Yearly discount % (0–50)</label><input id="new-ydisc" type="number" min={0} max={50} className="input" value={createDraft.yearly_discount_pct} onChange={(e) => setCreateDraft({ ...createDraft, yearly_discount_pct: Math.max(0, Math.min(50, Number(e.target.value))) })} /></div>
                <div><label className="label" htmlFor="new-yprice-inr">Yearly price ₹ (empty = auto)</label><input id="new-yprice-inr" type="number" min={0} className="input" value={createDraft.yearly_price_inr === null ? '' : createDraft.yearly_price_inr} placeholder="Auto" onChange={(e) => setCreateDraft({ ...createDraft, yearly_price_inr: e.target.value === '' ? null : Math.max(0, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-yprice-usd">Yearly price $ (empty = auto)</label><input id="new-yprice-usd" type="number" min={0} step="0.01" className="input" value={createDraft.yearly_price_usd === null ? '' : createDraft.yearly_price_usd} placeholder="Auto" onChange={(e) => setCreateDraft({ ...createDraft, yearly_price_usd: e.target.value === '' ? null : Math.max(0, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-minutes">Minutes / month</label><input id="new-minutes" type="number" min={0} className="input" value={createDraft.minutes_monthly} onChange={(e) => setCreateDraft({ ...createDraft, minutes_monthly: Math.max(0, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-clips">Clips / month</label><input id="new-clips" type="number" min={0} className="input" value={createDraft.clips_per_month} onChange={(e) => setCreateDraft({ ...createDraft, clips_per_month: Math.max(0, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-clips-video">Max clips per video (max 20)</label><input id="new-clips-video" type="number" min={1} max={20} className="input" value={createDraft.clips_per_video} onChange={(e) => setCreateDraft({ ...createDraft, clips_per_video: Math.max(1, Math.min(20, Number(e.target.value))) })} /></div>
                <div><label className="label" htmlFor="new-duration">Max video length (min)</label><input id="new-duration" type="number" min={1} className="input" value={createDraft.max_duration_min} onChange={(e) => setCreateDraft({ ...createDraft, max_duration_min: Math.max(1, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-file-mb">Max file size (MB)</label><input id="new-file-mb" type="number" min={1} className="input" value={createDraft.max_file_mb} onChange={(e) => setCreateDraft({ ...createDraft, max_file_mb: Math.max(1, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-storage">Storage (GB)</label><input id="new-storage" type="number" min={0} className="input" value={createDraft.storage_gb} onChange={(e) => setCreateDraft({ ...createDraft, storage_gb: Math.max(0, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-seats">Seats</label><input id="new-seats" type="number" min={1} className="input" value={createDraft.seats} onChange={(e) => setCreateDraft({ ...createDraft, seats: Math.max(1, Number(e.target.value)) })} /></div>
                <div>
                  <label className="label" htmlFor="new-quality">Export quality (max)</label>
                  <select id="new-quality" className="input" value={createDraft.quality} onChange={(e) => setCreateDraft({ ...createDraft, quality: e.target.value })}>
                    {QUALITY_OPTIONS.map((o) => (<option key={o.value} value={o.value}>{o.label}</option>))}
                  </select>
                </div>
                <div>
                  <label className="label" htmlFor="new-retention">Default retention</label>
                  <select id="new-retention" className="input" value={createDraft.retention_days === null ? 'null' : String(createDraft.retention_days)} onChange={(e) => setCreateDraft({ ...createDraft, retention_days: e.target.value === 'null' ? null : Number(e.target.value) })}>
                    {[7, 14, 30, 60, 90, 180].map((n) => (<option key={n} value={String(n)}>{n} days</option>))}
                    <option value="null">Permanent (no auto-delete)</option>
                  </select>
                </div>
                <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={createDraft.watermark} onChange={(e) => setCreateDraft({ ...createDraft, watermark: e.target.checked })} /> Watermark on</label>
                <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={createDraft.translation} onChange={(e) => setCreateDraft({ ...createDraft, translation: e.target.checked })} /> Translation included</label>
                <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={createDraft.yearly_enabled} onChange={(e) => setCreateDraft({ ...createDraft, yearly_enabled: e.target.checked })} /> Yearly billing on</label>
                <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={createDraft.enabled} onChange={(e) => setCreateDraft({ ...createDraft, enabled: e.target.checked })} /> Enabled (new plan can take upgrades)</label>
              </div>
              <div className="mt-4">
                <label className="label" htmlFor="new-features">Features (one per line, shown on pricing page)</label>
                <textarea id="new-features" className="input" rows={3} value={createFeatures} onChange={(e) => setCreateFeatures(e.target.value)} placeholder={'300 processing minutes / month\n100 clips / month'} />
              </div>
              <button className="btn-primary mt-4" onClick={createPlan} disabled={busy || !createDraft.slug.trim() || !createDraft.name.trim()}>Create plan</button>
              <p className="mt-2 text-xs text-gray-500">The slug must be unique — creating a plan with an existing slug is refused by the server. A plan with subscribers cannot be deleted; move them first from /handrika/users.</p>
            </div>
          )}
        </section>
        <div className="mt-6 space-y-6">
          {plans.map((plan) => {
            const d = drafts[plan.slug] ?? plan;
            return (
              <section key={plan.slug} className="card p-5">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <h2 className="text-xl font-bold">{d.name} <span className="text-sm font-normal text-gray-400">({d.slug})</span></h2>
                  <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={d.enabled} onChange={(e) => onEnabledToggle(plan, e.target.checked)} /> Enabled</label>
                </div>
                {disableTarget === plan.slug && (
                  <div role="alert" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
                    <p>Disable <strong>{d.name}</strong>? {(subCounts[plan.slug] ?? 0) > 0
                      ? `${subCounts[plan.slug]} subscriber(s) are still on this plan — disabling only blocks NEW upgrades; existing subscribers keep their plan.`
                      : 'Nobody is subscribed to this plan.'}</p>
                    <div className="mt-3 flex gap-2">
                      <button className="btn-primary" onClick={() => { setDraft(plan.slug, { enabled: false }); setDisableTarget(null); }}>Yes, disable {d.name}</button>
                      <button type="button" className="btn-ghost" onClick={() => setDisableTarget(null)}>Cancel</button>
                    </div>
                  </div>
                )}
                <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                  {NUM_FIELDS.map((f) => (
                    <div key={f.key}>
                      <label className="label" htmlFor={`${plan.slug}-${f.key}`}>{f.label}</label>
                      <input id={`${plan.slug}-${f.key}`} type="number" className="input" value={Number(d[f.key])} onChange={(e) => setDraft(plan.slug, { [f.key]: Number(e.target.value) } as Partial<Plan>)} />
                    </div>
                  ))}
                  <div>
                    <label className="label" htmlFor={`${plan.slug}-quality`}>Export quality (max)</label>
                    <select id={`${plan.slug}-quality`} className="input" value={d.quality} onChange={(e) => setDraft(plan.slug, { quality: e.target.value })}>
                      {QUALITY_OPTIONS.map((o) => (<option key={o.value} value={o.value}>{o.label}</option>))}
                    </select>
                    <p className="mt-1 text-xs text-gray-500">Up to 4K is a max, not a promise — a low-resolution source upscaled to 2160x3840 is not true 4K. 4K renders cost 2x minutes.</p>
                  </div>
                  <div>
                    <label className="label" htmlFor={`${plan.slug}-retention`}>Default retention</label>
                    <select id={`${plan.slug}-retention`} className="input" value={retentionValue(d)} onChange={(e) => onRetentionChange(plan.slug, e.target.value)}>
                      {[7, 14, 30, 60, 90, 180].map((n) => (<option key={n} value={String(n)}>{n} days</option>))}
                      <option value="null">Permanent (no auto-delete)</option>
                    </select>
                    <p className="mt-1 text-xs text-gray-500">User-pickable: {d.retention_options.map((o) => retentionLabel(o)).join(', ')}</p>
                  </div>
                  <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={d.watermark} onChange={(e) => setDraft(plan.slug, { watermark: e.target.checked })} /> Watermark on</label>
                  <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={d.translation} onChange={(e) => setDraft(plan.slug, { translation: e.target.checked })} /> Translation included</label>
                </div>
                <div className="mt-4">
                  <p className="label">Yearly billing</p>
                  <div className="mt-1 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
                    <div>
                      <label className="label" htmlFor={`${plan.slug}-ydisc`}>Yearly discount % (0–50)</label>
                      <input id={`${plan.slug}-ydisc`} type="number" min={0} max={50} className="input" value={d.yearly_discount_pct} onChange={(e) => setDraft(plan.slug, { yearly_discount_pct: Math.max(0, Math.min(50, Number(e.target.value))) })} />
                    </div>
                    <div>
                      <label className="label" htmlFor={`${plan.slug}-yprice-inr`}>Yearly price ₹ (empty = auto)</label>
                      <input id={`${plan.slug}-yprice-inr`} type="number" className="input" value={d.yearly_price_inr === null ? '' : d.yearly_price_inr} placeholder="Auto" onChange={(e) => setDraft(plan.slug, { yearly_price_inr: e.target.value === '' ? null : Number(e.target.value) })} />
                    </div>
                    <div>
                      <label className="label" htmlFor={`${plan.slug}-yprice-usd`}>Yearly price $ (empty = auto)</label>
                      <input id={`${plan.slug}-yprice-usd`} type="number" step="0.01" className="input" value={d.yearly_price_usd === null ? '' : d.yearly_price_usd} placeholder="Auto" onChange={(e) => setDraft(plan.slug, { yearly_price_usd: e.target.value === '' ? null : Number(e.target.value) })} />
                    </div>
                    <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={d.yearly_enabled} onChange={(e) => setDraft(plan.slug, { yearly_enabled: e.target.checked })} /> Yearly billing on</label>
                  </div>
                  <p className="mt-1 text-xs text-gray-500">Auto yearly (from monthly × 12 with {d.yearly_discount_pct}% off): ₹{Math.round(d.price_inr * 12 * (1 - d.yearly_discount_pct / 100))}/yr · ${Math.round(d.price_usd * 12 * (1 - d.yearly_discount_pct / 100) * 100) / 100}/yr. Leave the yearly price empty to use the auto price; enter a value to override it directly.</p>
                </div>
                <div className="mt-4">
                  <p className="label">Features (shown on pricing page)</p>
                  <ul className="mt-1 space-y-1 text-sm text-gray-300">
                    {d.features.map((f, i) => (
                      <li key={i} className="flex items-center justify-between gap-2 rounded-lg bg-[#1c1c2e] px-3 py-1.5">
                        <span>{f}</span>
                        <button type="button" className="text-red-300" onClick={() => setDraft(plan.slug, { features: d.features.filter((_, j) => j !== i) })}>Remove</button>
                      </li>
                    ))}
                  </ul>
                  <div className="mt-2 flex gap-2">
                    <input className="input flex-1" value={newFeature[plan.slug] ?? ''} onChange={(e) => setNewFeature((n) => ({ ...n, [plan.slug]: e.target.value }))} placeholder="Add a feature…" />
                    <button type="button" className="btn-ghost" onClick={() => { const v = (newFeature[plan.slug] ?? '').trim(); if (v) { setDraft(plan.slug, { features: [...d.features, v] }); setNewFeature((n) => ({ ...n, [plan.slug]: '' })); } }}>Add</button>
                  </div>
                </div>
                <p className="mt-3 text-xs text-gray-500">Now: {qualityLabel(d.quality)} · max {d.clips_per_video} clips per video · retention {retentionLabel(d.retention_days)}</p>
                <div className="mt-4 flex flex-wrap items-center gap-3">
                  <button className="btn-primary" onClick={() => save(plan.slug)} disabled={busy}>Save {d.name}</button>
                  <button type="button" className="btn-ghost text-red-300" onClick={() => setDeleteTarget(plan.slug)} disabled={busy}>Delete plan</button>
                  <span className="text-xs text-gray-500">{subCounts[plan.slug] ?? 0} subscriber(s) on this plan.</span>
                </div>
                {deleteTarget === plan.slug && (
                  <div role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-200">
                    <p>Delete <strong>{d.name}</strong> ({d.slug})? {(subCounts[plan.slug] ?? 0) > 0
                      ? `${subCounts[plan.slug]} subscriber(s) are still on this plan — the server will refuse the delete until they are moved (set their plan from /handrika/users).`
                      : 'Nobody is subscribed to this plan.'} This cannot be undone.</p>
                    <div className="mt-3 flex gap-2">
                      <button className="btn-primary" onClick={() => deletePlan(plan.slug)} disabled={busy}>Yes, delete {d.name}</button>
                      <button type="button" className="btn-ghost" onClick={() => setDeleteTarget(null)}>Cancel</button>
                    </div>
                  </div>
                )}
              </section>
            );
          })}
        </div>
        </>
      )}

      {smtp && (
        <section className="card mt-6 p-5">
          <h2 className="text-xl font-bold">Email (SMTP) — verification emails</h2>
          <p className="mt-1 text-sm text-gray-400">Status: {smtp.smtp_configured ? 'configured — verification emails will be sent' : 'NOT configured — verification requests return an honest error until SMTP is set up'}. The password is never shown here — leave it empty on later saves to keep the saved one.</p>
          <div className="mt-4 grid gap-4 sm:grid-cols-2">
            <div><label className="label" htmlFor="smtp-host">SMTP host</label><input id="smtp-host" className="input" value={smtp.smtp_host} onChange={(e) => setSmtp({ ...smtp, smtp_host: e.target.value })} placeholder="smtp.gmail.com" /></div>
            <div><label className="label" htmlFor="smtp-port">SMTP port</label><input id="smtp-port" type="number" className="input" value={smtp.smtp_port} onChange={(e) => setSmtp({ ...smtp, smtp_port: Number(e.target.value) })} /></div>
            <div><label className="label" htmlFor="smtp-user">SMTP username</label><input id="smtp-user" className="input" value={smtp.smtp_user} onChange={(e) => setSmtp({ ...smtp, smtp_user: e.target.value })} placeholder="shortsage.app@gmail.com" autoComplete="off" /></div>
            <div><label className="label" htmlFor="smtp-password">SMTP password (app password)</label><input id="smtp-password" type="password" className="input" value={smtpPassword} onChange={(e) => setSmtpPassword(e.target.value)} placeholder="16-character app password" autoComplete="off" /></div>
            <div><label className="label" htmlFor="smtp-from">From address</label><input id="smtp-from" className="input" value={smtp.smtp_from} onChange={(e) => setSmtp({ ...smtp, smtp_from: e.target.value })} placeholder="hello@shortsage.example.com" /></div>
            <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={smtp.smtp_use_tls} onChange={(e) => setSmtp({ ...smtp, smtp_use_tls: e.target.checked })} /> Use TLS (STARTTLS)</label>
          </div>
          <button className="btn-primary mt-4" onClick={saveSmtp} disabled={busy}>Save SMTP settings</button>
        </section>
      )}
      {methods && (
        <section className="card mt-6 p-5">
          <h2 className="text-xl font-bold">Verification methods — how users reset a password</h2>
          <p className="mt-1 text-sm text-gray-400">Both switches are live immediately. At least one method must stay on — with both off, nobody can reset a password.</p>
          <div className="mt-4 space-y-3">
            <label className="flex items-start gap-3 text-sm">
              <input type="checkbox" className="mt-1" checked={methods.email_verification_enabled} onChange={(e) => setMethods({ ...methods, email_verification_enabled: e.target.checked })} />
              <span><strong>Email verification (6-digit code)</strong> — forgot password emails a code that expires in 10 minutes. Needs SMTP configured above; when off, no verification email is sent or required.</span>
            </label>
            <label className="flex items-start gap-3 text-sm">
              <input type="checkbox" className="mt-1" checked={methods.pin_enabled} onChange={(e) => setMethods({ ...methods, pin_enabled: e.target.checked })} />
              <span><strong>4-digit recovery PIN (MPIN)</strong> — users create a PIN at signup and reset their password with it. Works with no email at all. 5 wrong tries lock the PIN for 10 minutes.</span>
            </label>
          </div>
          <button className="btn-primary mt-4" onClick={saveMethods} disabled={busy}>Save verification methods</button>
        </section>
      )}
      {methods && (
        <section className="card mt-6 p-5">
          <h2 className="text-xl font-bold">Sign-in methods</h2>
          <p className="mt-1 text-sm text-gray-400">Switches are live immediately.</p>
          <div className="mt-4 space-y-3">
            <label className="flex items-start gap-3 text-sm">
              <input type="checkbox" className="mt-1" checked={methods.google_login_enabled} onChange={(e) => setMethods({ ...methods, google_login_enabled: e.target.checked })} />
              <span><strong>Google sign-in (“Continue with Google”)</strong> — shows the Google button on the login and signup pages. Turning this on alone does not make Google sign-in work: the Google provider still needs its OAuth client enabled in Supabase, and until then Google sign-in fails honestly with “Provider is not enabled”.</span>
            </label>
          </div>
          <button className="btn-primary mt-4" onClick={saveMethods} disabled={busy}>Save sign-in methods</button>
        </section>
      )}
    </AdminShell>
  );
}
