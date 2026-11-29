'use client';
import AdminShell from '@/components/AdminShell';
import { useEffect, useState } from 'react';
import { adminFetchPlans, adminUpdatePlan, adminCreatePlan, adminDeletePlan, adminListSubscriptions, adminGetSmtp, adminUpdateSmtp, adminGetAuthMethods, adminUpdateAuthMethods, adminMe, adminLogout, adminSyncRazorpayPlans, fetchBillingSettings, adminUpdateBillingSettings, qualityLabel, QUALITY_OPTIONS, retentionLabel, type AuthMethods, type Plan } from '@/lib/api';

type Smtp = { smtp_host: string; smtp_port: number; smtp_user: string; smtp_from: string; smtp_use_tls: boolean; smtp_configured: boolean };

/** Plain numeric fields, edited directly on the draft (server
 *  units). Prices are NOT here — they are minor units (paise /
 *  cents) on the server and are edited in major units (₹ / $) in
 *  the price inputs below, converted on change. */
const NUM_FIELDS: { key: keyof Plan; label: string }[] = [
  { key: 'max_video_minutes', label: 'Max video length (min)' },
  { key: 'max_upload_mb', label: 'Max file size (MB)' },
  { key: 'storage_gb', label: 'Storage (GB)' },
  { key: 'seats', label: 'Seats' },
  { key: 'sort_order', label: 'Sort order' },
];

/** Minor units (paise/cents) -> major units (₹/$) for an input. */
function majorOf(minor: number | null | undefined): string {
  if (minor === null || minor === undefined) return '';
  return String(minor / 100);
}

/** Major-unit input text -> minor units (null when empty). */
function minorOf(text: string): number | null {
  const t = text.trim();
  if (t === '') return null;
  const v = Number(t);
  if (!Number.isFinite(v) || v < 0) return null;
  return Math.round(v * 100);
}

/** The "Save X%" badge implied by a monthly + yearly total, in
 *  the same units: (monthly - total/12) / monthly, rounded. */
function badgePct(monthlyMinor: number | null, totalMinor: number | null): number | null {
  if (!monthlyMinor || !totalMinor || monthlyMinor <= 0) return null;
  return Math.round((monthlyMinor - totalMinor / 12) / monthlyMinor * 100);
}

export default function AdminPlans() {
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
  const [gstMode, setGstMode] = useState<'included' | 'extra'>('included');
  const [syncMsg, setSyncMsg] = useState('');
  const [createDraft, setCreateDraft] = useState({
    slug: '', name: '', priceMonthlyInr: '0', priceMonthlyUsd: '0',
    yearlyDiscountPct: '16.6667', yearlyTotalInr: '', yearlyTotalUsd: '',
    yearly_enabled: true, max_video_minutes: 15, max_upload_mb: 500, storage_gb: 0,
    weekly_minutes: 0, hidden_max_clips_per_project: 0,
    safety_max_clips_per_project: 0, safety_max_clips_per_day: 0, safety_max_concurrent_jobs: 1,
    safety_max_rerenders_per_clip_per_day: 0, safety_max_render_seconds_per_day: 0,
    max_export_height: 1080, quality: '1080x1920', watermark: true,
    translation_enabled: false, priority_queue: false, caption_editing: false,
    srt_download: false, live_watch: false, retention_days: 30 as number | null,
    seats: 1 as number | null, is_active: true, pricing_mode: 'fixed' as 'fixed' | 'contact',
    is_popular: false, sort_order: 99,
  });
  const [createFeatures, setCreateFeatures] = useState('');
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null);
  // Disabling a plan with subscribers only blocks NEW upgrades — it
  // never kicks existing subscribers off. Ask first, then apply.
  const [disableTarget, setDisableTarget] = useState<string | null>(null);

  // Signed in via /handrika/login? Load straight away — no token typing.
  useEffect(() => {
    adminMe().then((me) => {
      setAdminEmail(me.email ?? '');
      load();
    }).catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function logOut() {
    await adminLogout();
    setAdminEmail('');
    setPlans(null); setSmtp(null); setMethods(null);
    setMessage('Signed out. Sign in again at /handrika/login.');
  }

  async function load() {
    setBusy(true); setError(''); setMessage('');
    try {
      const [p, s, m, g] = await Promise.all([
        adminFetchPlans(), adminGetSmtp().catch(() => null), adminGetAuthMethods().catch(() => null),
        fetchBillingSettings().catch(() => null),
      ]);
      setPlans(p); setSmtp(s); setMethods(m);
      if (g) setGstMode(g.gst_mode);
      setDrafts(Object.fromEntries(p.map((x) => [x.slug, x])));
      // Subscriber counts per plan (display only — the server is the
      // authority: it refuses a delete while anyone is subscribed).
      const subs = await adminListSubscriptions().catch(() => null);
      if (subs) {
        const counts: Record<string, number> = {};
        for (const sub of subs) counts[sub.plan_slug] = (counts[sub.plan_slug] ?? 0) + 1;
        setSubCounts(counts);
      }
      setMessage('Loaded. Changes here update the public pricing page immediately.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not load admin plans.'); setPlans(null); }
    setBusy(false);
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);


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
    setDraft(plan.slug, { is_active: checked });
  }

  async function save(slug: string) {
    const draft = drafts[slug];
    if (!draft) return;
    // Weekly-only limit rule (server-side too, plans.py
    // validate_limit_hierarchy): the weekly minutes must cover a
    // full-length video, or the plan could never be used.
    if (draft.weekly_minutes != null && draft.weekly_minutes < draft.max_video_minutes) {
      setError('Weekly limit must be at least the maximum video length.');
      return;
    }
    setBusy(true); setError(''); setMessage('');
    try {
      const updated = await adminUpdatePlan(slug, {
        name: draft.name,
        price_monthly_inr_paise: draft.price_monthly_inr_paise,
        price_yearly_total_inr_paise: draft.price_yearly_total_inr_paise,
        price_monthly_usd_cents: draft.price_monthly_usd_cents,
        price_yearly_total_usd_cents: draft.price_yearly_total_usd_cents,
        yearly_discount_pct: draft.yearly_discount_pct,
        yearly_enabled: draft.yearly_enabled,
        max_video_minutes: draft.max_video_minutes,
        max_upload_mb: draft.max_upload_mb,
        max_export_height: draft.max_export_height,
        // Weekly minute limit + fair-use safety limits. The hidden
        // clip cap is admin-only and is never shown to users
        // anywhere (not on pricing, plan cards, the compare table
        // or the FAQ).
        weekly_minutes: draft.weekly_minutes ?? null,
        hidden_max_clips_per_project: draft.hidden_max_clips_per_project ?? null,
        safety_max_clips_per_project: draft.safety_max_clips_per_project ?? null,
        safety_max_clips_per_day: draft.safety_max_clips_per_day ?? null,
        safety_max_concurrent_jobs: draft.safety_max_concurrent_jobs ?? null,
        safety_max_rerenders_per_clip_per_day: draft.safety_max_rerenders_per_clip_per_day ?? null,
        safety_max_render_seconds_per_day: draft.safety_max_render_seconds_per_day ?? null,
        storage_gb: draft.storage_gb, retention_days: draft.retention_days,
        retention_options: draft.retention_options, quality: draft.quality,
        watermark: draft.watermark, translation_enabled: draft.translation_enabled,
        priority_queue: draft.priority_queue, caption_editing: draft.caption_editing,
        srt_download: draft.srt_download, live_watch: draft.live_watch,
        seats: draft.seats, is_active: draft.is_active, features: draft.features,
        pricing_mode: draft.pricing_mode, is_popular: draft.is_popular,
        sort_order: draft.sort_order,
      });
      // Most popular is exclusive server-side: marking this plan
      // most-popular clears the flag on every other plan.
      setPlans((ps) => (ps ?? []).map((p) => (p.slug === slug ? updated : updated.is_popular ? { ...p, is_popular: false } : p)));
      setDrafts((d) => ({ ...d, [slug]: updated }));
      setMessage(`${updated.name} saved — public pricing now shows the new values.`);
    } catch (e) { setError(e instanceof Error ? e.message : 'Save failed.'); }
    setBusy(false);
  }

  function retentionValue(draft: Plan): string {
    return draft.retention_days === null ? 'null' : String(draft.retention_days);
  }

  async function createPlan() {
    // Same weekly limit rule as save() (server enforces it too).
    if (createDraft.weekly_minutes < createDraft.max_video_minutes) {
      setError('Weekly limit must be at least the maximum video length.');
      return;
    }
    setBusy(true); setError(''); setMessage('');
    try {
      const created = await adminCreatePlan({
        slug: createDraft.slug.trim().toLowerCase(),
        name: createDraft.name.trim(),
        price_monthly_inr_paise: minorOf(createDraft.priceMonthlyInr) ?? 0,
        price_monthly_usd_cents: minorOf(createDraft.priceMonthlyUsd) ?? 0,
        price_yearly_total_inr_paise: minorOf(createDraft.yearlyTotalInr),
        price_yearly_total_usd_cents: minorOf(createDraft.yearlyTotalUsd),
        yearly_discount_pct: Number(createDraft.yearlyDiscountPct) || 16.6667,
        yearly_enabled: createDraft.yearly_enabled,
        weekly_minutes: createDraft.weekly_minutes,
        hidden_max_clips_per_project: createDraft.hidden_max_clips_per_project,
        safety_max_clips_per_project: createDraft.safety_max_clips_per_project,
        safety_max_clips_per_day: createDraft.safety_max_clips_per_day,
        safety_max_concurrent_jobs: createDraft.safety_max_concurrent_jobs,
        safety_max_rerenders_per_clip_per_day: createDraft.safety_max_rerenders_per_clip_per_day,
        safety_max_render_seconds_per_day: createDraft.safety_max_render_seconds_per_day,
        max_video_minutes: createDraft.max_video_minutes,
        max_upload_mb: createDraft.max_upload_mb,
        max_export_height: createDraft.max_export_height,
        quality: createDraft.quality, watermark: createDraft.watermark,
        translation_enabled: createDraft.translation_enabled,
        priority_queue: createDraft.priority_queue,
        caption_editing: createDraft.caption_editing,
        srt_download: createDraft.srt_download,
        live_watch: createDraft.live_watch,
        storage_gb: createDraft.storage_gb,
        retention_days: createDraft.retention_days,
        retention_options: createDraft.retention_days === null ? [null] : [createDraft.retention_days],
        seats: createDraft.seats, is_active: createDraft.is_active,
        pricing_mode: createDraft.pricing_mode, is_popular: createDraft.is_popular,
        sort_order: createDraft.sort_order,
        features: createFeatures.split('\n').map((f) => f.trim()).filter(Boolean),
      });
      setPlans((ps) => [...(ps ?? []), created]);
      setDrafts((d) => ({ ...d, [created.slug]: created }));
      setShowCreate(false);
      setCreateDraft({ slug: '', name: '', priceMonthlyInr: '0', priceMonthlyUsd: '0', yearlyDiscountPct: '16.6667', yearlyTotalInr: '', yearlyTotalUsd: '', yearly_enabled: true, max_video_minutes: 15, max_upload_mb: 500, storage_gb: 0, weekly_minutes: 0, hidden_max_clips_per_project: 0, safety_max_clips_per_project: 0, safety_max_clips_per_day: 0, safety_max_concurrent_jobs: 1, safety_max_rerenders_per_clip_per_day: 0, safety_max_render_seconds_per_day: 0, max_export_height: 1080, quality: '1080x1920', watermark: true, translation_enabled: false, priority_queue: false, caption_editing: false, srt_download: false, live_watch: false, retention_days: 30, seats: 1 as number | null, is_active: true, pricing_mode: 'fixed', is_popular: false, sort_order: 99 });
      setCreateFeatures('');
      setMessage(`${created.name} created — it now shows on the public pricing page.`);
    } catch (e) { setError(e instanceof Error ? e.message : 'Create failed.'); }
    setBusy(false);
  }

  async function deletePlan(slug: string) {
    setBusy(true); setError(''); setMessage('');
    try {
      const deleted = await adminDeletePlan(slug);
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

  async function saveGst() {
    setBusy(true); setError(''); setMessage('');
    try {
      const updated = await adminUpdateBillingSettings(gstMode);
      setGstMode(updated.gst_mode);
      setMessage(`GST display saved — pricing pages now show "${updated.gst_text}".`);
    } catch (e) { setError(e instanceof Error ? e.message : 'GST save failed.'); }
    setBusy(false);
  }

  async function syncRazorpay() {
    setBusy(true); setError(''); setSyncMsg('');
    try {
      const res = await adminSyncRazorpayPlans();
      const created = res.synced.filter((s) => s.created).length;
      const kept = res.synced.filter((s) => !s.created).length;
      setSyncMsg(`Razorpay sync done: ${created} new plan(s) created, ${kept} already in sync${res.skipped.length ? `, skipped: ${res.skipped.join(', ')}` : ''}.`);
      await load();
    } catch (e) { setError(e instanceof Error ? e.message : 'Razorpay sync failed.'); }
    setBusy(false);
  }

  async function saveMethods() {
    if (!methods) return;
    setBusy(true); setError(''); setMessage('');
    try {
      const updated = await adminUpdateAuthMethods(methods);
      setMethods(updated);
      setMessage('Verification methods saved. Turning both off disables password recovery — at least one method must stay on for users to reset a password.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Verification methods save failed.'); }
    setBusy(false);
  }

  async function saveSmtp() {
    if (!smtp) return;
    setBusy(true); setError(''); setMessage('');
    try {
      const updated = await adminUpdateSmtp({ smtp_host: smtp.smtp_host, smtp_port: smtp.smtp_port, smtp_user: smtp.smtp_user, ...(smtpPassword ? { smtp_password: smtpPassword } : {}), smtp_from: smtp.smtp_from, smtp_use_tls: smtp.smtp_use_tls }) as Smtp;
      setSmtp(updated); setSmtpPassword('');
      setMessage('SMTP settings saved. The password is stored in a protected file on the server and is never shown again — leave the password box empty on later saves to keep it.');
    } catch (e) { setError(e instanceof Error ? e.message : 'SMTP save failed.'); }
    setBusy(false);
  }

  return (
    <AdminShell active="plans" title="Plans & Email">
      <p className="mt-2 text-gray-400">Pricing and features are admin-configurable — nothing here is hardcoded. Saving a plan updates the public pricing page. Limits are weekly-only: one weekly processing-minutes limit per plan. Prices are entered in ₹ / $ and stored in paise / cents.</p>

      <div className="card mt-6 p-5">
        {adminEmail && (
          <p className="text-sm text-gray-300">Signed in as <strong>{adminEmail}</strong>. <button className="text-brand underline" onClick={logOut}>Log out</button></p>
        )}
        {error && <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
        {message && <p role="status" className="mt-3 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
        <p className="mt-3 text-sm">
          <a className="text-brand underline" href="/pricing" target="_blank" rel="noreferrer">Preview the public pricing page</a>
          {' · '}
          <button type="button" className="text-brand underline" onClick={syncRazorpay} disabled={busy}>Sync plans to Razorpay</button>
          {syncMsg && <span className="ml-2 text-gray-300">{syncMsg}</span>}
        </p>
      </div>

      <section className="card mt-6 p-5">
        <h2 className="text-xl font-bold">Billing display — GST</h2>
        <p className="mt-1 text-sm text-gray-400">The pricing pages and the order summary show this GST line. It comes from this setting — never hardcoded.</p>
        <div className="mt-3 flex flex-wrap items-end gap-3">
          <div>
            <label className="label" htmlFor="gst-mode">GST on prices</label>
            <select id="gst-mode" className="input" value={gstMode} onChange={(e) => setGstMode(e.target.value as 'included' | 'extra')}>
              <option value="included">GST included</option>
              <option value="extra">GST extra</option>
            </select>
          </div>
          <button className="btn-primary" onClick={saveGst} disabled={busy}>Save GST setting</button>
        </div>
      </section>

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
                <div><label className="label" htmlFor="new-price-inr">Price ₹ / month</label><input id="new-price-inr" type="number" min={0} className="input" value={createDraft.priceMonthlyInr} onChange={(e) => setCreateDraft({ ...createDraft, priceMonthlyInr: e.target.value })} /></div>
                <div><label className="label" htmlFor="new-price-usd">Price $ / month</label><input id="new-price-usd" type="number" min={0} step="0.01" className="input" value={createDraft.priceMonthlyUsd} onChange={(e) => setCreateDraft({ ...createDraft, priceMonthlyUsd: e.target.value })} /></div>
                <div><label className="label" htmlFor="new-ydisc">Yearly discount % (0–50, auto only)</label><input id="new-ydisc" type="number" min={0} max={50} step="0.01" className="input" value={createDraft.yearlyDiscountPct} onChange={(e) => setCreateDraft({ ...createDraft, yearlyDiscountPct: e.target.value })} /></div>
                <div><label className="label" htmlFor="new-yprice-inr">Yearly total ₹ (empty = auto)</label><input id="new-yprice-inr" type="number" min={0} className="input" value={createDraft.yearlyTotalInr} placeholder="Auto" onChange={(e) => setCreateDraft({ ...createDraft, yearlyTotalInr: e.target.value })} /></div>
                <div><label className="label" htmlFor="new-yprice-usd">Yearly total $ (empty = auto)</label><input id="new-yprice-usd" type="number" min={0} step="0.01" className="input" value={createDraft.yearlyTotalUsd} placeholder="Auto" onChange={(e) => setCreateDraft({ ...createDraft, yearlyTotalUsd: e.target.value })} /></div>
                <div><label className="label" htmlFor="new-weekly">Processing minutes / week</label><input id="new-weekly" type="number" min={0} className="input" value={createDraft.weekly_minutes} onChange={(e) => setCreateDraft({ ...createDraft, weekly_minutes: Math.max(0, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-hidden-cap">Hidden max clips per project (admin-only)</label><input id="new-hidden-cap" type="number" min={0} className="input" value={createDraft.hidden_max_clips_per_project} onChange={(e) => setCreateDraft({ ...createDraft, hidden_max_clips_per_project: Math.max(0, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-safety-proj">Safety: max clips per project</label><input id="new-safety-proj" type="number" min={0} className="input" value={createDraft.safety_max_clips_per_project} onChange={(e) => setCreateDraft({ ...createDraft, safety_max_clips_per_project: Math.max(0, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-safety-day">Safety: max clips per day</label><input id="new-safety-day" type="number" min={0} className="input" value={createDraft.safety_max_clips_per_day} onChange={(e) => setCreateDraft({ ...createDraft, safety_max_clips_per_day: Math.max(0, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-safety-conc">Safety: max jobs at the same time</label><input id="new-safety-conc" type="number" min={0} className="input" value={createDraft.safety_max_concurrent_jobs} onChange={(e) => setCreateDraft({ ...createDraft, safety_max_concurrent_jobs: Math.max(0, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-safety-rerender">Safety: max re-renders per clip per day</label><input id="new-safety-rerender" type="number" min={0} className="input" value={createDraft.safety_max_rerenders_per_clip_per_day} onChange={(e) => setCreateDraft({ ...createDraft, safety_max_rerenders_per_clip_per_day: Math.max(0, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-safety-secs">Safety: max render seconds per day</label><input id="new-safety-secs" type="number" min={0} className="input" value={createDraft.safety_max_render_seconds_per_day} onChange={(e) => setCreateDraft({ ...createDraft, safety_max_render_seconds_per_day: Math.max(0, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-duration">Max video length (min)</label><input id="new-duration" type="number" min={1} className="input" value={createDraft.max_video_minutes} onChange={(e) => setCreateDraft({ ...createDraft, max_video_minutes: Math.max(1, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-file-mb">Max file size (MB)</label><input id="new-file-mb" type="number" min={1} className="input" value={createDraft.max_upload_mb} onChange={(e) => setCreateDraft({ ...createDraft, max_upload_mb: Math.max(1, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-storage">Storage (GB)</label><input id="new-storage" type="number" min={0} className="input" value={createDraft.storage_gb} onChange={(e) => setCreateDraft({ ...createDraft, storage_gb: Math.max(0, Number(e.target.value)) })} /></div>
                <div><label className="label" htmlFor="new-seats">Seats (blank = unlimited)</label><input id="new-seats" type="number" min={1} className="input" value={createDraft.seats === null ? '' : createDraft.seats} onChange={(e) => setCreateDraft({ ...createDraft, seats: e.target.value.trim() === '' ? null : Math.max(1, Number(e.target.value)) })} /></div>
                <div>
                  <label className="label" htmlFor="new-quality">Render quality cap (max)</label>
                  <select id="new-quality" className="input" value={createDraft.quality} onChange={(e) => setCreateDraft({ ...createDraft, quality: e.target.value })}>
                    {QUALITY_OPTIONS.map((o) => (<option key={o.value} value={o.value}>{o.label}</option>))}
                  </select>
                </div>
                <div>
                  <label className="label" htmlFor="new-display-h">Display quality (what plans show)</label>
                  <select id="new-display-h" className="input" value={String(createDraft.max_export_height)} onChange={(e) => setCreateDraft({ ...createDraft, max_export_height: Number(e.target.value) })}>
                    <option value="720">720p</option>
                    <option value="1080">1080p</option>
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
                <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={createDraft.translation_enabled} onChange={(e) => setCreateDraft({ ...createDraft, translation_enabled: e.target.checked })} /> Translation included</label>
                <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={createDraft.priority_queue} onChange={(e) => setCreateDraft({ ...createDraft, priority_queue: e.target.checked })} /> Priority queue</label>
                <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={createDraft.caption_editing} onChange={(e) => setCreateDraft({ ...createDraft, caption_editing: e.target.checked })} /> Caption editing</label>
                <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={createDraft.srt_download} onChange={(e) => setCreateDraft({ ...createDraft, srt_download: e.target.checked })} /> SRT download</label>
                <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={createDraft.live_watch} onChange={(e) => setCreateDraft({ ...createDraft, live_watch: e.target.checked })} /> Live Watch included</label>
                <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={createDraft.yearly_enabled} onChange={(e) => setCreateDraft({ ...createDraft, yearly_enabled: e.target.checked })} /> Yearly billing on</label>
                <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={createDraft.is_active} onChange={(e) => setCreateDraft({ ...createDraft, is_active: e.target.checked })} /> Active (new plan can take upgrades)</label>
                <div>
                  <label className="label" htmlFor="new-pricing-mode">Pricing mode</label>
                  <select id="new-pricing-mode" className="input" value={createDraft.pricing_mode} onChange={(e) => setCreateDraft({ ...createDraft, pricing_mode: e.target.value as 'fixed' | 'contact' })}>
                    <option value="fixed">Fixed price (checkout)</option>
                    <option value="contact">Contact us (custom pricing, no checkout)</option>
                  </select>
                </div>
                <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={createDraft.is_popular} onChange={(e) => setCreateDraft({ ...createDraft, is_popular: e.target.checked })} /> Most popular (shows the badge on pricing)</label>
              </div>
              <div className="mt-4">
                <label className="label" htmlFor="new-features">Features (one per line, shown on pricing page)</label>
                <textarea id="new-features" className="input" rows={3} value={createFeatures} onChange={(e) => setCreateFeatures(e.target.value)} placeholder={'90 processing minutes / week\nVideos up to 30 min long'} />
              </div>
              <button className="btn-primary mt-4" onClick={createPlan} disabled={busy || !createDraft.slug.trim() || !createDraft.name.trim()}>Create plan</button>
              <p className="mt-2 text-xs text-gray-500">The slug must be unique — creating a plan with an existing slug is refused by the server. A plan with subscribers cannot be deleted; move them first from /handrika/users.</p>
            </div>
          )}
        </section>
        <div className="mt-6 space-y-6">
          {plans.map((plan) => {
            const d = drafts[plan.slug] ?? plan;
            const saveInr = badgePct(d.price_monthly_inr_paise, d.price_yearly_total_inr_paise);
            const saveUsd = badgePct(d.price_monthly_usd_cents, d.price_yearly_total_usd_cents);
            return (
              <section key={plan.slug} className="card p-5">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <h2 className="text-xl font-bold">{d.name} <span className="text-sm font-normal text-gray-400">({d.slug})</span></h2>
                  <div className="flex flex-wrap items-center gap-4">
                    <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={d.is_popular} onChange={(e) => setDraft(plan.slug, { is_popular: e.target.checked })} /> Most popular</label>
                    <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={d.is_active} onChange={(e) => onEnabledToggle(plan, e.target.checked)} /> Active</label>
                  </div>
                </div>
                {disableTarget === plan.slug && (
                  <div role="alert" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
                    <p>Disable <strong>{d.name}</strong>? {(subCounts[plan.slug] ?? 0) > 0
                      ? `${subCounts[plan.slug]} subscriber(s) are still on this plan — disabling only blocks NEW upgrades; existing subscribers keep their plan.`
                      : 'Nobody is subscribed to this plan.'}</p>
                    <div className="mt-3 flex gap-2">
                      <button className="btn-primary" onClick={() => { setDraft(plan.slug, { is_active: false }); setDisableTarget(null); }}>Yes, disable {d.name}</button>
                      <button type="button" className="btn-ghost" onClick={() => setDisableTarget(null)}>Cancel</button>
                    </div>
                  </div>
                )}
                <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                  <div>
                    <label className="label" htmlFor={`${plan.slug}-price-inr`}>Price ₹ / month</label>
                    <input id={`${plan.slug}-price-inr`} type="number" min={0} className="input" value={majorOf(d.price_monthly_inr_paise)} onChange={(e) => setDraft(plan.slug, { price_monthly_inr_paise: minorOf(e.target.value) })} />
                  </div>
                  <div>
                    <label className="label" htmlFor={`${plan.slug}-price-usd`}>Price $ / month</label>
                    <input id={`${plan.slug}-price-usd`} type="number" min={0} step="0.01" className="input" value={majorOf(d.price_monthly_usd_cents)} onChange={(e) => setDraft(plan.slug, { price_monthly_usd_cents: minorOf(e.target.value) })} />
                  </div>
                  {NUM_FIELDS.map((f) => (
                    <div key={f.key}>
                      <label className="label" htmlFor={`${plan.slug}-${f.key}`}>{f.label}{f.key === 'seats' ? ' (blank = unlimited)' : ''}</label>
                      {/* Seats is nullable: null means unlimited — an
                          empty box, never 0 (Number(null) is 0, which
                          the server refuses). Every other field here
                          is a plain number. */}
                      <input id={`${plan.slug}-${f.key}`} type="number" className="input" value={f.key === 'seats' ? (d.seats === null ? '' : d.seats) : Number(d[f.key])} onChange={(e) => setDraft(plan.slug, f.key === 'seats' ? { seats: e.target.value.trim() === '' ? null : Math.max(1, Number(e.target.value)) } : { [f.key]: Number(e.target.value) } as Partial<Plan>)} />
                    </div>
                  ))}
                  <div>
                    <label className="label" htmlFor={`${plan.slug}-quality`}>Render quality cap (max)</label>
                    <select id={`${plan.slug}-quality`} className="input" value={d.quality} onChange={(e) => setDraft(plan.slug, { quality: e.target.value })}>
                      {QUALITY_OPTIONS.map((o) => (<option key={o.value} value={o.value}>{o.label}</option>))}
                    </select>
                    <p className="mt-1 text-xs text-gray-500">2160p is a max, not a promise — a low-resolution source is never upscaled beyond its own resolution. Minutes are charged once per video at analysis, whatever the export quality.</p>
                  </div>
                  <div>
                    <label className="label" htmlFor={`${plan.slug}-display-h`}>Display quality (what plans show)</label>
                    <select id={`${plan.slug}-display-h`} className="input" value={String(d.max_export_height)} onChange={(e) => setDraft(plan.slug, { max_export_height: Number(e.target.value) })}>
                      <option value="720">720p</option>
                      <option value="1080">1080p</option>
                    </select>
                    <p className="mt-1 text-xs text-gray-500">The display label is capped at 1080p — the literal “4K” never appears on plan displays. This does NOT cap rendering (see render cap above).</p>
                  </div>
                  <div>
                    <label className="label" htmlFor={`${plan.slug}-pricing-mode`}>Pricing mode</label>
                    <select id={`${plan.slug}-pricing-mode`} className="input" value={d.pricing_mode} onChange={(e) => setDraft(plan.slug, { pricing_mode: e.target.value as 'fixed' | 'contact' })}>
                      <option value="fixed">Fixed price (checkout)</option>
                      <option value="contact">Contact us (custom pricing, no checkout)</option>
                    </select>
                    <p className="mt-1 text-xs text-gray-500">“Contact us” hides the price, shows “Custom pricing” on the card, and refuses checkout orders server-side.</p>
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
                  <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={d.translation_enabled} onChange={(e) => setDraft(plan.slug, { translation_enabled: e.target.checked })} /> Translation included</label>
                  <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={d.priority_queue} onChange={(e) => setDraft(plan.slug, { priority_queue: e.target.checked })} /> Priority queue</label>
                  <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={d.caption_editing} onChange={(e) => setDraft(plan.slug, { caption_editing: e.target.checked })} /> Caption editing</label>
                  <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={d.srt_download} onChange={(e) => setDraft(plan.slug, { srt_download: e.target.checked })} /> SRT download</label>
                  <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={d.live_watch} onChange={(e) => setDraft(plan.slug, { live_watch: e.target.checked })} /> Live Watch included</label>
                </div>
                <div className="mt-4 rounded-lg border border-[var(--ss-line)] p-4">
                  <p className="label">Weekly limit — shown to users on plan cards</p>
                  <p className="mt-1 text-xs text-gray-500">This is the limit the pricing page, plan cards and compare table show (“X min/week”). The week is 7 days from the user&apos;s billing/renewal date. Unused minutes do not roll over. Weekly minutes must be at least the max video length, or the server refuses the save.</p>
                  <div className="mt-3 grid gap-4 sm:grid-cols-2">
                    <div>
                      <label className="label" htmlFor={`${plan.slug}-weekly`}>Processing minutes / week</label>
                      <input id={`${plan.slug}-weekly`} type="number" min={0} className="input" value={d.weekly_minutes ?? ''} onChange={(e) => setDraft(plan.slug, { weekly_minutes: e.target.value === '' ? null : Math.max(0, Number(e.target.value)) })} />
                    </div>
                  </div>
                </div>
                <div className="mt-4 rounded-lg border border-amber-500/40 bg-amber-500/5 p-4">
                  <p className="label">Fair-use safety limits — admin-only, never shown to users</p>
                  <p className="mt-1 text-xs text-gray-500">These limits are invisible on the pricing page, plan cards, compare table and FAQ. A user only learns about one when it blocks them — then the app shows the server&apos;s plain-language message and a link to the Acceptable Use page.</p>
                  <div className="mt-3 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                    <div>
                      <label className="label" htmlFor={`${plan.slug}-hidden-cap`}>Hidden max clips per project (admin-only)</label>
                      <input id={`${plan.slug}-hidden-cap`} type="number" min={0} className="input" value={d.hidden_max_clips_per_project ?? ''} onChange={(e) => setDraft(plan.slug, { hidden_max_clips_per_project: e.target.value === '' ? null : Math.max(0, Number(e.target.value)) })} />
                      <p className="mt-1 text-xs text-gray-500">Never shown to users — this is the real per-project clip cap.</p>
                    </div>
                    <div>
                      <label className="label" htmlFor={`${plan.slug}-safety-proj`}>Safety: max clips per project</label>
                      <input id={`${plan.slug}-safety-proj`} type="number" min={0} className="input" value={d.safety_max_clips_per_project ?? ''} onChange={(e) => setDraft(plan.slug, { safety_max_clips_per_project: e.target.value === '' ? null : Math.max(0, Number(e.target.value)) })} />
                    </div>
                    <div>
                      <label className="label" htmlFor={`${plan.slug}-safety-day`}>Safety: max clips per day</label>
                      <input id={`${plan.slug}-safety-day`} type="number" min={0} className="input" value={d.safety_max_clips_per_day ?? ''} onChange={(e) => setDraft(plan.slug, { safety_max_clips_per_day: e.target.value === '' ? null : Math.max(0, Number(e.target.value)) })} />
                    </div>
                    <div>
                      <label className="label" htmlFor={`${plan.slug}-safety-conc`}>Safety: max jobs at the same time</label>
                      <input id={`${plan.slug}-safety-conc`} type="number" min={0} className="input" value={d.safety_max_concurrent_jobs ?? ''} onChange={(e) => setDraft(plan.slug, { safety_max_concurrent_jobs: e.target.value === '' ? null : Math.max(0, Number(e.target.value)) })} />
                    </div>
                    <div>
                      <label className="label" htmlFor={`${plan.slug}-safety-rerender`}>Safety: max re-renders per clip per day</label>
                      <input id={`${plan.slug}-safety-rerender`} type="number" min={0} className="input" value={d.safety_max_rerenders_per_clip_per_day ?? ''} onChange={(e) => setDraft(plan.slug, { safety_max_rerenders_per_clip_per_day: e.target.value === '' ? null : Math.max(0, Number(e.target.value)) })} />
                    </div>
                    <div>
                      <label className="label" htmlFor={`${plan.slug}-safety-secs`}>Safety: max render seconds per day</label>
                      <input id={`${plan.slug}-safety-secs`} type="number" min={0} className="input" value={d.safety_max_render_seconds_per_day ?? ''} onChange={(e) => setDraft(plan.slug, { safety_max_render_seconds_per_day: e.target.value === '' ? null : Math.max(0, Number(e.target.value)) })} />
                    </div>
                  </div>
                </div>
                <div className="mt-4">
                  <p className="label">Yearly billing</p>
                  <div className="mt-1 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
                    <div>
                      <label className="label" htmlFor={`${plan.slug}-ydisc`}>Yearly discount % (0–50, auto only)</label>
                      <input id={`${plan.slug}-ydisc`} type="number" min={0} max={50} step="0.01" className="input" value={d.yearly_discount_pct} onChange={(e) => setDraft(plan.slug, { yearly_discount_pct: Math.max(0, Math.min(50, Number(e.target.value))) })} />
                    </div>
                    <div>
                      <label className="label" htmlFor={`${plan.slug}-yprice-inr`}>Yearly total ₹ (empty = auto)</label>
                      <input id={`${plan.slug}-yprice-inr`} type="number" className="input" value={majorOf(d.price_yearly_total_inr_paise)} placeholder="Auto" onChange={(e) => setDraft(plan.slug, { price_yearly_total_inr_paise: minorOf(e.target.value) })} />
                    </div>
                    <div>
                      <label className="label" htmlFor={`${plan.slug}-yprice-usd`}>Yearly total $ (empty = auto)</label>
                      <input id={`${plan.slug}-yprice-usd`} type="number" step="0.01" className="input" value={majorOf(d.price_yearly_total_usd_cents)} placeholder="Auto" onChange={(e) => setDraft(plan.slug, { price_yearly_total_usd_cents: minorOf(e.target.value) })} />
                    </div>
                    <label className="flex items-end gap-2 pb-2 text-sm"><input type="checkbox" checked={d.yearly_enabled} onChange={(e) => setDraft(plan.slug, { yearly_enabled: e.target.checked })} /> Yearly billing on</label>
                  </div>
                  <p className="mt-1 text-xs text-gray-500">
                    Badge from the stored totals: {saveInr !== null ? `Save ${saveInr}% (INR)` : 'no INR badge'} · {saveUsd !== null ? `Save ${saveUsd}% (USD)` : 'no USD badge'}.
                    {' '}Auto yearly (from monthly × 12 with {d.yearly_discount_pct}% off): ₹{Math.round(((d.price_monthly_inr_paise ?? 0) / 100) * 12 * (1 - d.yearly_discount_pct / 100))}/yr · ${Math.round(((d.price_monthly_usd_cents ?? 0) / 100) * 12 * (1 - d.yearly_discount_pct / 100) * 100) / 100}/yr.
                    {' '}Leave a yearly total empty to use the auto price; enter a value to override it directly. A stored yearly total must be positive and below 12× monthly, or the server refuses it.
                  </p>
                </div>
                <div className="mt-4">
                  <p className="label">Razorpay plan ids (set by “Sync plans to Razorpay”)</p>
                  <p className="mt-1 text-sm text-gray-300">
                    Monthly: <code>{d.razorpay_plan_id_monthly ?? '— not synced —'}</code><br />
                    Yearly: <code>{d.razorpay_plan_id_yearly ?? '— not synced —'}</code>
                  </p>
                  <p className="mt-1 text-xs text-gray-500">Razorpay plan amounts cannot be edited — a price change creates a NEW Razorpay plan on the next sync, and existing subscribers keep their current price until they change plans.</p>
                </div>
                <div className="mt-4">
                  <p className="label">Features (shown on pricing page)</p>
                  <ul className="mt-1 space-y-1 text-sm text-gray-300">
                    {d.features.map((f, i) => (
                      <li key={i} className="flex items-center justify-between gap-2 rounded-lg bg-[var(--ss-raised)] px-3 py-1.5">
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
                <p className="mt-3 text-xs text-gray-500">Now: {qualityLabel(d.quality)} render cap · display {d.max_export_height === 720 ? '720p' : '1080p'} · {d.weekly_minutes ?? '—'} processing minutes / week · retention {retentionLabel(d.retention_days)}</p>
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
