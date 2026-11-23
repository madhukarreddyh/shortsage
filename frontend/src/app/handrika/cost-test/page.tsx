'use client';
import AdminShell from '@/components/AdminShell';
import { useEffect, useState } from 'react';
import {
  fetchCostTest, adminSetCostTestSettings,
  type CostTestSummary, type CostTestSettings,
} from '@/lib/api';

/** Admin — Cost test. Every number here is measured from real jobs:
 *  the processing worker times each stage (upload, ffprobe, audio,
 *  transcription, highlights, each clip render, validation, upload)
 *  and stores the seconds per job. The average server seconds per
 *  video minute drives the monthly capacity and the cost per
 *  processing minute. Until at least one job has been measured the
 *  page says so instead of inventing numbers. CPU and RAM are
 *  process-wide samples taken while jobs ran — concurrent jobs
 *  share the process, so they are an attribution, not an isolation. */
export default function AdminCostTest() {
  const [summary, setSummary] = useState<CostTestSummary | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState<CostTestSettings>({
    monthly_server_cost: 0, monthly_ai_cost: 0, cost_currency: 'INR',
    server_cores: 0, usable_percent: 50,
  });

  async function load() {
    try {
      const data = await fetchCostTest();
      setSummary(data);
      setForm(data.settings);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load the cost test.');
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function saveSettings() {
    setBusy(true); setError(''); setMessage('');
    try {
      const saved = await adminSetCostTestSettings(form);
      setForm(saved);
      setMessage('Cost test settings saved.');
      await load();
    } catch (e) { setError(e instanceof Error ? e.message : 'Save failed.'); }
    setBusy(false);
  }

  const avg = summary?.avg_server_seconds_per_video_minute ?? null;
  const cost = summary?.cost_per_processing_minute ?? null;
  const currency = summary?.cost_currency ?? form.cost_currency ?? 'INR';
  const money = (n: number | null | undefined, digits = 2) =>
    n === null || n === undefined ? '—' : `${currency === 'INR' ? '₹' : '$'}${Number(n).toFixed(digits)}`;

  return (
    <AdminShell active="cost-test" title="Cost test">
      <p className="mt-2 text-[var(--ss-muted)]">
        Measured from real processing jobs — the worker times every stage of every job.
        The average server seconds per video minute sets the monthly capacity and the
        cost per processing minute. No jobs measured yet means no average, no capacity
        and no cost — the page says so instead of guessing.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <section className="card mt-6 p-5">
        <h2 className="section-title">Measured averages</h2>
        {!summary && <p className="mt-2 text-sm text-[var(--ss-muted)]">Loading…</p>}
        {summary && (
          <div className="mt-4 space-y-3 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[var(--ss-muted)]">Average server seconds per video minute:</span>
              <strong className="text-[var(--ss-text)]">{avg === null ? 'Not measured yet — run a job first.' : `${avg.toFixed(2)} s/min`}</strong>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[var(--ss-muted)]">Jobs measured:</span>
              <strong className="text-[var(--ss-text)]">{summary.jobs_measured} jobs across {summary.projects_measured} videos ({summary.video_minutes_measured} video minutes)</strong>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[var(--ss-muted)]">CPU during jobs (average):</span>
              <strong className="text-[var(--ss-text)]">{summary.avg_cpu_percent === null ? '—' : `${summary.avg_cpu_percent}%`}</strong>
              <span className="text-[var(--ss-muted)]">Peak RAM (average):</span>
              <strong className="text-[var(--ss-text)]">{summary.avg_peak_rss_mb === null ? '—' : `${summary.avg_peak_rss_mb} MB`}</strong>
            </div>
            <p className="text-xs text-[var(--ss-muted)]">CPU and RAM are process-wide samples taken while jobs ran. Concurrent jobs share the worker process, so the numbers are an attribution, not a per-job isolation.</p>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">By transcription model</h2>
        {!summary && <p className="mt-2 text-sm text-[var(--ss-muted)]">Loading…</p>}
        {summary && summary.by_model.length === 0 && (
          <p className="mt-2 text-sm text-[var(--ss-muted)]">No jobs measured yet.</p>
        )}
        {summary && summary.by_model.length > 0 && (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full min-w-[420px] text-left text-sm">
              <thead>
                <tr className="text-[var(--ss-muted)]">
                  <th className="py-2 pr-3 font-medium">Model</th>
                  <th className="py-2 pr-3 font-medium">Jobs</th>
                  <th className="py-2 pr-3 font-medium">Video minutes</th>
                  <th className="py-2 font-medium">Server seconds / video minute</th>
                </tr>
              </thead>
              <tbody>
                {summary.by_model.map((row) => (
                  <tr key={row.model} className="border-t border-[var(--ss-border)]">
                    <td className="py-2 pr-3 font-mono text-xs">{row.model}</td>
                    <td className="py-2 pr-3">{row.jobs}</td>
                    <td className="py-2 pr-3">{row.video_minutes}</td>
                    <td className="py-2">{row.avg_server_seconds_per_video_minute === null ? '—' : `${row.avg_server_seconds_per_video_minute.toFixed(2)} s/min`}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Monthly capacity and costs</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">
          Capacity = server cores × 30 days × usable percent of server-seconds, divided by the
          average server seconds per video minute. Cost per processing minute = (server cost + AI cost) ÷ capacity.
        </p>
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          <div>
            <label className="label" htmlFor="ct-cores">Server cores (0 = auto-detect)</label>
            <input id="ct-cores" className="input" type="number" min={0} max={1024} step={1}
              value={form.server_cores}
              onChange={(e) => setForm({ ...form, server_cores: Number(e.target.value) || 0 })} />
          </div>
          <div>
            <label className="label" htmlFor="ct-usable">Usable percent (default 50)</label>
            <input id="ct-usable" className="input" type="number" min={1} max={100} step={1}
              value={form.usable_percent}
              onChange={(e) => setForm({ ...form, usable_percent: Number(e.target.value) || 50 })} />
          </div>
          <div>
            <label className="label" htmlFor="ct-server-cost">Monthly server cost</label>
            <input id="ct-server-cost" className="input" type="number" min={0} step={1}
              value={form.monthly_server_cost}
              onChange={(e) => setForm({ ...form, monthly_server_cost: Number(e.target.value) || 0 })} />
          </div>
          <div>
            <label className="label" htmlFor="ct-ai-cost">Monthly AI cost</label>
            <input id="ct-ai-cost" className="input" type="number" min={0} step={1}
              value={form.monthly_ai_cost}
              onChange={(e) => setForm({ ...form, monthly_ai_cost: Number(e.target.value) || 0 })} />
          </div>
          <div>
            <label className="label" htmlFor="ct-currency">Currency</label>
            <select id="ct-currency" className="input" value={form.cost_currency}
              onChange={(e) => setForm({ ...form, cost_currency: e.target.value })}>
              <option value="INR">INR (₹)</option>
              <option value="USD">USD ($)</option>
            </select>
          </div>
        </div>
        <button className="btn-primary mt-4" onClick={saveSettings} disabled={busy}>{busy ? 'Saving…' : 'Save settings'}</button>
        {summary && (
          <div className="mt-4 space-y-3 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[var(--ss-muted)]">Server cores used:</span>
              <strong className="text-[var(--ss-text)]">{summary.server_cores}</strong>
              <span className="text-[var(--ss-muted)]">Monthly server-seconds available:</span>
              <strong className="text-[var(--ss-text)]">{summary.monthly_server_seconds.toLocaleString('en-IN')}</strong>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[var(--ss-muted)]">Estimated monthly capacity:</span>
              <strong className="text-[var(--ss-text)]">{summary.monthly_capacity_video_minutes === null ? 'Not measured yet.' : `${summary.monthly_capacity_video_minutes.toLocaleString('en-IN')} video minutes`}</strong>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[var(--ss-muted)]">Monthly total cost:</span>
              <strong className="text-[var(--ss-text)]">{money(summary.monthly_total_cost)}</strong>
              <span className="text-[var(--ss-muted)]">Cost per processing minute:</span>
              <strong className="text-[var(--ss-text)]">{cost === null ? 'Not measured yet.' : money(cost, 4)}</strong>
            </div>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Cost vs plan price per minute</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">
          A plan&apos;s price per minute is its monthly price divided by its monthly minutes
          (weekly minutes × 52 ÷ 12). Green means the cost is under one third of the plan&apos;s
          price per minute; red means it is at or over one third.
        </p>
        {!summary && <p className="mt-2 text-sm text-[var(--ss-muted)]">Loading…</p>}
        {summary && (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full min-w-[520px] text-left text-sm">
              <thead>
                <tr className="text-[var(--ss-muted)]">
                  <th className="py-2 pr-3 font-medium">Plan</th>
                  <th className="py-2 pr-3 font-medium">Price / minute</th>
                  <th className="py-2 pr-3 font-medium">One third</th>
                  <th className="py-2 pr-3 font-medium">Cost / minute</th>
                  <th className="py-2 font-medium">Result</th>
                </tr>
              </thead>
              <tbody>
                {summary.plans.map((plan) => (
                  <tr key={plan.slug} className="border-t border-[var(--ss-border)]">
                    <td className="py-2 pr-3">{plan.name}</td>
                    <td className="py-2 pr-3">{plan.price_per_minute === null ? '—' : money(plan.price_per_minute, 4)}</td>
                    <td className="py-2 pr-3">{plan.threshold === null ? '—' : money(plan.threshold, 4)}</td>
                    <td className="py-2 pr-3">{cost === null ? '—' : money(cost, 4)}</td>
                    <td className="py-2">
                      {plan.status === 'green' && <span className="rounded-full bg-green-500/15 px-2.5 py-1 text-xs font-medium text-green-400">Under one third</span>}
                      {plan.status === 'red' && <span className="rounded-full bg-red-500/15 px-2.5 py-1 text-xs font-medium text-red-400">Over one third</span>}
                      {plan.status === 'free' && <span className="rounded-full bg-[var(--ss-raised)] px-2.5 py-1 text-xs font-medium text-[var(--ss-muted)]">Free plan</span>}
                      {plan.status === 'no_price' && <span className="rounded-full bg-[var(--ss-raised)] px-2.5 py-1 text-xs font-medium text-[var(--ss-muted)]">No price</span>}
                      {plan.status === 'unknown' && <span className="rounded-full bg-[var(--ss-raised)] px-2.5 py-1 text-xs font-medium text-[var(--ss-muted)]">Not measured yet</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Recent jobs</h2>
        {!summary && <p className="mt-2 text-sm text-[var(--ss-muted)]">Loading…</p>}
        {summary && summary.recent_jobs.length === 0 && (
          <p className="mt-2 text-sm text-[var(--ss-muted)]">No jobs timed yet — upload and process a video and the stages appear here.</p>
        )}
        {summary && summary.recent_jobs.length > 0 && (
          <div className="mt-4 space-y-3">
            {summary.recent_jobs.map((job) => (
              <details key={job.job_id} className="rounded-lg border border-[var(--ss-border)] p-3 text-sm">
                <summary className="cursor-pointer">
                  <span className="font-medium">{job.video_name || job.job_id}</span>
                  <span className="text-[var(--ss-muted)]"> · {job.kind || 'job'} · {job.video_minutes === null || job.video_minutes === undefined ? '—' : `${job.video_minutes} min`} · </span>
                  <span>{job.total_server_seconds === null || job.total_server_seconds === undefined ? '—' : `${job.total_server_seconds}s total`}</span>
                  <span className="text-[var(--ss-muted)]"> · {job.server_seconds_per_video_minute === null || job.server_seconds_per_video_minute === undefined ? '—' : `${job.server_seconds_per_video_minute} s/min`}</span>
                  <span className={`ml-2 rounded-full px-2 py-0.5 text-xs ${job.status === 'done' ? 'bg-green-500/15 text-green-400' : job.status === 'failed' ? 'bg-red-500/15 text-red-400' : 'bg-[var(--ss-raised)] text-[var(--ss-muted)]'}`}>{job.status}</span>
                </summary>
                <div className="mt-3 space-y-1">
                  {job.stages.map((stage, i) => (
                    <div key={i} className="flex flex-wrap gap-x-3 text-xs">
                      <span className="font-mono">{stage.stage}</span>
                      <span>{stage.seconds}s</span>
                      {stage.model && <span>model {stage.model}</span>}
                      {stage.language && <span>language {stage.language}</span>}
                      {stage.resolution && <span>{stage.resolution}</span>}
                      {stage.clip_length_sec !== undefined && <span>clip {stage.clip_length_sec}s</span>}
                      {stage.cpu_seconds !== undefined && <span>cpu {stage.cpu_seconds}s</span>}
                      {stage.rss_mb !== undefined && stage.rss_mb !== null && <span>ram {stage.rss_mb} MB</span>}
                    </div>
                  ))}
                  <p className="pt-1 text-xs text-[var(--ss-muted)]">
                    CPU {job.cpu_seconds === null || job.cpu_seconds === undefined ? '—' : `${job.cpu_seconds}s`}
                    {job.avg_cpu_percent !== null && job.avg_cpu_percent !== undefined ? ` (${job.avg_cpu_percent}%)` : ''} ·
                    peak RAM {job.peak_rss_mb === null || job.peak_rss_mb === undefined ? '—' : `${job.peak_rss_mb} MB`}
                    {job.transcription_model ? ` · transcription model ${job.transcription_model}` : ''}
                  </p>
                </div>
              </details>
            ))}
          </div>
        )}
      </section>
    </AdminShell>
  );
}
