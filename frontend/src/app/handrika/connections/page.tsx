'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  adminMetaStatus,
  adminSetFillerWords,
  adminSetMetaClient,
  adminSetPublishSettings,
  fetchAdminConnections,
  fetchFillerWords,
  type AdminConnections,
  type PublishSettings,
} from '@/lib/api';

/** Admin — connected accounts (Phases 2 + 3). Who has connected which
 *  platform, publish jobs by status and by platform, failures with
 *  the error text (never tokens), today's per-platform quotas, the
 *  review/audit statuses, and the per-platform kill switches. Every
 *  change here is audit-logged by the server. */
export default function AdminConnectionsPage() {
  const [data, setData] = useState<AdminConnections | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [settings, setSettings] = useState<PublishSettings | null>(null);
  const [words, setWords] = useState<Record<string, string[]>>({});
  const [beta, setBeta] = useState<Record<string, boolean>>({});
  const [editLang, setEditLang] = useState('en');
  const [editWords, setEditWords] = useState('');
  // Meta app client (app ID + secret) — without it, nobody can
  // connect Instagram or Facebook. The secret is never shown back.
  const [metaConfigured, setMetaConfigured] = useState(false);
  const [metaAppId, setMetaAppId] = useState('');
  const [metaAppSecret, setMetaAppSecret] = useState('');

  async function load() {
    try {
      const [conn, fw, meta] = await Promise.all([fetchAdminConnections(), fetchFillerWords(), adminMetaStatus()]);
      setData(conn);
      setSettings(conn.settings);
      setWords(fw.words);
      setBeta(fw.beta);
      setMetaConfigured(meta.configured);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load connected accounts.');
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function saveSettings(patch: Partial<PublishSettings>) {
    if (!settings) return;
    setBusy(true); setError(''); setMessage('');
    try {
      const updated = await adminSetPublishSettings(patch);
      setSettings(updated);
      setData((d) => (d ? { ...d, settings: updated } : d));
      setMessage('Publish settings saved — they take effect immediately.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed.');
    }
    setBusy(false);
  }

  async function saveWords() {
    setBusy(true); setError(''); setMessage('');
    try {
      const list = editWords.split(',').map((w) => w.trim()).filter(Boolean);
      const updated = await adminSetFillerWords(editLang, list);
      setWords((w) => ({ ...w, [updated.language]: updated.words }));
      setBeta((b) => ({ ...b, [updated.language]: updated.words.length === 0 }));
      setMessage(`Filler words for ${updated.language} saved (${updated.words.length} words).`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed.');
    }
    setBusy(false);
  }

  async function saveMetaClient() {
    if (!metaAppId.trim() || !metaAppSecret.trim()) { setError('Paste both the Meta app ID and the app secret.'); return; }
    setBusy(true); setError(''); setMessage('');
    try {
      const r = await adminSetMetaClient(metaAppId.trim(), metaAppSecret.trim());
      setMetaConfigured(r.configured);
      setMetaAppSecret('');
      setMessage('Meta app saved — users can now connect Instagram and Facebook.');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed.');
    }
    setBusy(false);
  }

  const quotaPct = data && data.quota.budget > 0
    ? Math.min(100, Math.round((data.quota.units_used / data.quota.budget) * 100))
    : 0;

  return (
    <AdminShell active="connections" title="Connected accounts" description="Connections, publish jobs, quotas and the per-platform kill switches.">
      <p className="mt-2 text-[var(--ss-muted)]">
        Each user connects only their own YouTube, Instagram, Facebook or TikTok account, and ShortSage uploads only the clips they choose when they press Publish.
        Tokens are stored encrypted on the server and never appear here — or anywhere in the browser. Disconnecting (in Settings) revokes the token where the platform allows it and deletes it immediately.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <section className="card mt-6 p-5">
        <h2 className="section-title">Connected users</h2>
        {!data && <p className="mt-2 text-sm text-[var(--ss-muted)]">Loading…</p>}
        {data && (
          <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-5">
            <div><p className="text-2xl font-bold">{data.connections.total_users}</p><p className="text-xs text-[var(--ss-muted)]">Users with a connection</p></div>
            <div><p className="text-2xl font-bold">{data.connections.youtube}</p><p className="text-xs text-[var(--ss-muted)]">YouTube</p></div>
            <div><p className="text-2xl font-bold">{data.connections.instagram}</p><p className="text-xs text-[var(--ss-muted)]">Instagram</p></div>
            <div><p className="text-2xl font-bold">{data.connections.facebook}</p><p className="text-xs text-[var(--ss-muted)]">Facebook</p></div>
            <div><p className="text-2xl font-bold">{data.connections.tiktok}</p><p className="text-xs text-[var(--ss-muted)]">TikTok</p></div>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Publish jobs by status</h2>
        {!data && <p className="mt-2 text-sm text-[var(--ss-muted)]">Loading…</p>}
        {data && (
          <>
            <div className="mt-4 flex flex-wrap gap-4 text-sm">
              {(['queued', 'uploading', 'processing', 'scheduled', 'published', 'failed', 'cancelled'] as const).map((s) => (
                <span key={s}><strong>{data.jobs_by_status[s] ?? 0}</strong> {s}</span>
              ))}
            </div>
            {data.jobs_by_platform && Object.keys(data.jobs_by_platform).length > 0 && (
              <div className="mt-4">
                <h3 className="text-sm font-semibold">Jobs by platform</h3>
                <ul className="mt-2 space-y-1 text-sm">
                  {Object.entries(data.jobs_by_platform).map(([platform, byStatus]) => (
                    <li key={platform}>
                      <strong className="capitalize">{platform}</strong>: {Object.entries(byStatus).map(([s, n]) => `${n} ${s}`).join(', ')}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {data.failures.length > 0 && (
              <div className="mt-4">
                <h3 className="text-sm font-semibold">Failures (latest {data.failures.length})</h3>
                <ul className="mt-2 space-y-2">
                  {data.failures.map((f) => (
                    <li key={f.id} className="rounded-lg border border-[var(--ss-line)] p-3 text-sm">
                      <p className="font-medium"><span className="capitalize">{f.platform}</span> — {f.title || f.clip_id}</p>
                      <p className="text-xs text-[var(--ss-muted)]">{f.user_id} · {f.attempts} attempt{f.attempts === 1 ? '' : 's'} · {new Date(f.updated_at).toLocaleString()}</p>
                      <p className="mt-1 text-xs text-red-300">{f.error_code ? `${f.error_code}: ` : ''}{f.error_message || 'No error text.'}</p>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Daily quotas</h2>
        {!data && <p className="mt-2 text-sm text-[var(--ss-muted)]">Loading…</p>}
        {data && (
          <>
            <p className="mt-2 text-sm">
              <strong>YouTube:</strong> {data.quota.units_used.toLocaleString()} / {data.quota.budget.toLocaleString()} units used ({quotaPct}%) — one upload costs {data.quota.unit_cost.toLocaleString()} units. Resets {new Date(data.quota.reset_at).toLocaleString()}.
            </p>
            <div className="mt-3 h-2 overflow-hidden rounded-full bg-[var(--ss-raised)]">
              <div className="h-full bg-[var(--ss-accent)]" style={{ width: `${quotaPct}%` }} />
            </div>
            {data.quotas && (
              <ul className="mt-4 space-y-1 text-sm">
                {(['instagram', 'facebook', 'tiktok'] as const).map((p) => {
                  const q = data.quotas[p];
                  if (!q) return null;
                  return (
                    <li key={p}>
                      <strong className="capitalize">{p}:</strong> {q.posts_today ?? 0} / {q.budget} posts today (platform cap resets {new Date(q.reset_at).toLocaleString()}).
                    </li>
                  );
                })}
              </ul>
            )}
          </>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">YouTube auto-post settings</h2>
        {!settings && <p className="mt-2 text-sm text-[var(--ss-muted)]">Loading…</p>}
        {settings && (
          <div className="mt-4 space-y-4">
            <label className="flex items-start gap-3 text-sm">
              <input
                id="kill-switch"
                type="checkbox"
                className="mt-1"
                checked={settings.youtube_auto_post_enabled}
                onChange={(e) => saveSettings({ youtube_auto_post_enabled: e.target.checked })}
                disabled={busy}
              />
              <span>
                <strong>Auto-post enabled (kill switch)</strong> — when off, no new publish jobs can be created. Queued jobs wait.
                <span className="block text-xs text-[var(--ss-faint)]">{settings.youtube_auto_post_enabled ? 'On' : 'Off — publishing is paused'}</span>
              </span>
            </label>
            <div>
              <label className="field-label" htmlFor="audit-status">YouTube audit status</label>
              <select
                id="audit-status"
                className="field"
                value={settings.youtube_audit_status}
                onChange={(e) => saveSettings({ youtube_audit_status: e.target.value as 'pending' | 'approved' })}
                disabled={busy}
              >
                <option value="pending">Pending — uploads may be forced private</option>
                <option value="approved">Approved — public uploads allowed</option>
              </select>
              <p className="mt-2 text-xs text-[var(--ss-faint)]">While pending, the publish dialog warns the user: “Your video was uploaded as private because ShortSage is awaiting YouTube approval.”</p>
            </div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div>
                <label className="field-label" htmlFor="quota-budget">Daily quota budget (units)</label>
                <input id="quota-budget" type="number" min={0} className="field" value={settings.youtube_daily_quota_units} onChange={(e) => setSettings({ ...settings, youtube_daily_quota_units: Number(e.target.value) || 0 })} onBlur={() => saveSettings({ youtube_daily_quota_units: settings.youtube_daily_quota_units })} />
              </div>
              <div>
                <label className="field-label" htmlFor="max-uploads">Max uploads per user per day</label>
                <input id="max-uploads" type="number" min={0} className="field" value={settings.youtube_max_uploads_per_user_per_day} onChange={(e) => setSettings({ ...settings, youtube_max_uploads_per_user_per_day: Number(e.target.value) || 0 })} onBlur={() => saveSettings({ youtube_max_uploads_per_user_per_day: settings.youtube_max_uploads_per_user_per_day })} />
              </div>
            </div>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Meta app (Instagram + Facebook)</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">
          Instagram and Facebook connect through one Meta app (Facebook Login). Without the app ID and secret saved here, nobody can connect either platform.
          The secret is stored on the server and never shown back. Register the redirect URI in the Meta app&apos;s Valid OAuth Redirect URIs — it is your app URL plus <code>/dashboard/settings</code> (on the live site: <code>https://shortsage.vercel.app/dashboard/settings</code>).
        </p>
        <p className="mt-2 text-sm">
          Status: <strong>{metaConfigured ? 'Configured' : 'Not configured'}</strong>
          {data && !data.meta_configured && <span className="text-amber-300"> — users see “not set up yet” until this is saved.</span>}
        </p>
        <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div>
            <label className="field-label" htmlFor="meta-app-id">Meta app ID</label>
            <input id="meta-app-id" className="field" value={metaAppId} onChange={(e) => setMetaAppId(e.target.value)} placeholder="e.g. 123456789012345" autoComplete="off" />
          </div>
          <div>
            <label className="field-label" htmlFor="meta-app-secret">Meta app secret</label>
            <input id="meta-app-secret" type="password" className="field" value={metaAppSecret} onChange={(e) => setMetaAppSecret(e.target.value)} placeholder="Paste the app secret" autoComplete="off" />
          </div>
        </div>
        <button className="btn-primary mt-4" onClick={saveMetaClient} disabled={busy}>Save Meta app</button>
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Instagram, Facebook, TikTok publishing</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">
          Kill switch per platform — when off, no new publish jobs can be created for that platform. Queued jobs wait. The review/audit status decides what users are warned about in the publish form.
          TikTok: {data ? (data.tiktok_configured ? 'client key + secret saved.' : 'client NOT saved — save it on the TikTok publishing page first.') : 'loading…'}
        </p>
        {!settings && <p className="mt-2 text-sm text-[var(--ss-muted)]">Loading…</p>}
        {settings && (
          <div className="mt-4 space-y-6">
            {([
              { key: 'instagram', label: 'Instagram', enabledKey: 'instagram_auto_post_enabled', statusKey: 'instagram_review_status', budgetKey: 'instagram_daily_budget_posts', capKey: 'instagram_max_uploads_per_user_per_day', statusLabel: 'Review status', statusHint: 'While pending, only accounts of people with a role on the Meta app can connect. Reels post publicly to a professional account linked to a Facebook Page.' },
              { key: 'facebook', label: 'Facebook', enabledKey: 'facebook_auto_post_enabled', statusKey: 'facebook_review_status', budgetKey: 'facebook_daily_budget_posts', capKey: 'facebook_max_uploads_per_user_per_day', statusLabel: 'Review status', statusHint: 'While pending, only accounts of people with a role on the Meta app can connect. Reels post publicly to a Page, never to a personal profile.' },
              { key: 'tiktok', label: 'TikTok', enabledKey: 'tiktok_auto_post_enabled', statusKey: 'tiktok_audit_status', budgetKey: 'tiktok_daily_budget_posts', capKey: 'tiktok_max_uploads_per_user_per_day', statusLabel: 'Audit status', statusHint: 'While pending (unaudited), TikTok forces API posts to Only me — the publish form warns the user. After the Content Posting Audit passes, set this to Approved.' },
            ] as const).map((p) => (
              <div key={p.key} className="rounded-lg border border-[var(--ss-line)] p-4">
                <h3 className="font-semibold">{p.label}</h3>
                <label className="mt-3 flex items-start gap-3 text-sm">
                  <input
                    type="checkbox"
                    className="mt-1"
                    checked={settings[p.enabledKey]}
                    onChange={(e) => saveSettings({ [p.enabledKey]: e.target.checked } as Partial<PublishSettings>)}
                    disabled={busy}
                  />
                  <span>
                    <strong>Auto-post enabled (kill switch)</strong>
                    <span className="block text-xs text-[var(--ss-faint)]">{settings[p.enabledKey] ? 'On' : 'Off — publishing is paused'}</span>
                  </span>
                </label>
                <div className="mt-3">
                  <label className="field-label" htmlFor={`${p.key}-status`}>{p.statusLabel}</label>
                  <select
                    id={`${p.key}-status`}
                    className="field"
                    value={settings[p.statusKey]}
                    onChange={(e) => saveSettings({ [p.statusKey]: e.target.value as 'pending' | 'approved' } as Partial<PublishSettings>)}
                    disabled={busy}
                  >
                    <option value="pending">Pending — users are warned</option>
                    <option value="approved">Approved</option>
                  </select>
                  <p className="mt-2 text-xs text-[var(--ss-faint)]">{p.statusHint}</p>
                </div>
                <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div>
                    <label className="field-label" htmlFor={`${p.key}-budget`}>Daily budget (posts per day, all users)</label>
                    <input id={`${p.key}-budget`} type="number" min={0} className="field" value={settings[p.budgetKey]} onChange={(e) => setSettings({ ...settings, [p.budgetKey]: Number(e.target.value) || 0 })} onBlur={() => saveSettings({ [p.budgetKey]: settings[p.budgetKey] } as Partial<PublishSettings>)} />
                  </div>
                  <div>
                    <label className="field-label" htmlFor={`${p.key}-cap`}>Max posts per user per day</label>
                    <input id={`${p.key}-cap`} type="number" min={0} className="field" value={settings[p.capKey]} onChange={(e) => setSettings({ ...settings, [p.capKey]: Number(e.target.value) || 0 })} onBlur={() => saveSettings({ [p.capKey]: settings[p.capKey] } as Partial<PublishSettings>)} />
                  </div>
                </div>
              </div>
            ))}
            <div className="rounded-lg border border-[var(--ss-line)] p-4">
              <h3 className="font-semibold">Scheduler</h3>
              <label className="mt-3 flex items-start gap-3 text-sm">
                <input
                  type="checkbox"
                  className="mt-1"
                  checked={settings.scheduler_enabled}
                  onChange={(e) => saveSettings({ scheduler_enabled: e.target.checked })}
                  disabled={busy}
                />
                <span>
                  <strong>Scheduling enabled</strong>
                  <span className="block text-xs text-[var(--ss-faint)]">When off, no new posts can be scheduled and the “Scheduled posts” nav item disappears. Already-scheduled posts still go out.</span>
                </span>
              </label>
              <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label className="field-label" htmlFor="signed-ttl">Signed URL lifetime (minutes, 15–60)</label>
                  <input id="signed-ttl" type="number" min={15} max={60} className="field" value={settings.signed_url_ttl_minutes} onChange={(e) => setSettings({ ...settings, signed_url_ttl_minutes: Number(e.target.value) || 60 })} onBlur={() => saveSettings({ signed_url_ttl_minutes: settings.signed_url_ttl_minutes })} />
                  <p className="mt-2 text-xs text-[var(--ss-faint)]">Instagram fetches the video from this short-lived link. It expires right after the upload.</p>
                </div>
                <div>
                  <label className="field-label" htmlFor="max-sched">Default max scheduled posts (per user)</label>
                  <input id="max-sched" type="number" min={0} className="field" value={settings.max_scheduled_posts_default} onChange={(e) => setSettings({ ...settings, max_scheduled_posts_default: Number(e.target.value) || 0 })} onBlur={() => saveSettings({ max_scheduled_posts_default: settings.max_scheduled_posts_default })} />
                  <p className="mt-2 text-xs text-[var(--ss-faint)]">Plans override this (Free 0, Creator 10, Studio Pro 50, Business unlimited).</p>
                </div>
              </div>
            </div>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Filler words</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">The words the cleaner is allowed to cut, per language. English is seeded with um, uh, erm, hmm. Hindi and Telugu start empty and show “Beta” until words are added — nothing is removed for them until then.</p>
        {Object.keys(words).length > 0 && (
          <ul className="mt-4 space-y-2 text-sm">
            {Object.entries(words).map(([lang, list]) => (
              <li key={lang} className="rounded-lg border border-[var(--ss-line)] p-3">
                <strong>{lang}</strong>{beta[lang] ? ' — Beta (empty)' : ''}: {list.length > 0 ? list.join(', ') : '—'}
              </li>
            ))}
          </ul>
        )}
        <div className="mt-4 flex flex-col gap-3 sm:flex-row">
          <div className="w-32">
            <label className="field-label" htmlFor="fw-lang">Language</label>
            <input id="fw-lang" className="field" value={editLang} onChange={(e) => setEditLang(e.target.value.toLowerCase())} placeholder="en" />
          </div>
          <div className="flex-1">
            <label className="field-label" htmlFor="fw-words">Words (comma-separated, plain words only)</label>
            <input id="fw-words" className="field" value={editWords} onChange={(e) => setEditWords(e.target.value)} placeholder="um, uh, erm, hmm" />
          </div>
          <button className="btn-primary self-end" onClick={saveWords} disabled={busy}>Save filler words</button>
        </div>
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Cleaning safeguards</h2>
        {!settings && <p className="mt-2 text-sm text-[var(--ss-muted)]">Loading…</p>}
        {settings && (
          <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="field-label" htmlFor="sil-threshold">Silence threshold (dB)</label>
              <input id="sil-threshold" type="number" min={-80} max={0} step={1} className="field" value={settings.silence_threshold_db} onChange={(e) => setSettings({ ...settings, silence_threshold_db: Number(e.target.value) || -35 })} onBlur={() => saveSettings({ silence_threshold_db: settings.silence_threshold_db })} />
            </div>
            <div>
              <label className="field-label" htmlFor="sil-min">Minimum silence (seconds)</label>
              <input id="sil-min" type="number" min={0} max={10} step={0.1} className="field" value={settings.silence_min_seconds} onChange={(e) => setSettings({ ...settings, silence_min_seconds: Number(e.target.value) || 0 })} onBlur={() => saveSettings({ silence_min_seconds: settings.silence_min_seconds })} />
            </div>
            <div>
              <label className="field-label" htmlFor="sil-pad">Padding kept at each cut (seconds)</label>
              <input id="sil-pad" type="number" min={0} max={1} step={0.05} className="field" value={settings.silence_padding_seconds} onChange={(e) => setSettings({ ...settings, silence_padding_seconds: Number(e.target.value) || 0 })} onBlur={() => saveSettings({ silence_padding_seconds: settings.silence_padding_seconds })} />
            </div>
            <div>
              <label className="field-label" htmlFor="max-share">Max share of a clip removed (0–0.9)</label>
              <input id="max-share" type="number" min={0} max={0.9} step={0.05} className="field" value={settings.max_remove_share} onChange={(e) => setSettings({ ...settings, max_remove_share: Number(e.target.value) || 0 })} onBlur={() => saveSettings({ max_remove_share: settings.max_remove_share })} />
            </div>
            <div>
              <label className="field-label" htmlFor="min-clip">Minimum cleaned clip (seconds)</label>
              <input id="min-clip" type="number" min={0} step={0.5} className="field" value={settings.min_clip_seconds} onChange={(e) => setSettings({ ...settings, min_clip_seconds: Number(e.target.value) || 0 })} onBlur={() => saveSettings({ min_clip_seconds: settings.min_clip_seconds })} />
            </div>
          </div>
        )}
        <p className="mt-3 text-xs text-[var(--ss-faint)]">Cleaning never charges processing minutes — it only re-renders from the stored transcript.</p>
      </section>
    </AdminShell>
  );
}
