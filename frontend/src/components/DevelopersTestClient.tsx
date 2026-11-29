'use client';
import { useRef, useState } from 'react';
import { fetchPublicApiStatus } from '@/lib/api';

/** API test client (testing only, not a customer feature). Exercises
 *  every /v1 endpoint against the REAL API — create key, upload,
 *  analyze, list clips, render, download, wallet, analytics,
 *  webhook delivery — without bypassing auth, rate limits or the
 *  minutes system. Each endpoint's pass/fail is recorded below.
 *  The key is pasted by the tester (or created from the API access
 *  page); it is never stored anywhere except this page's state. */
const API = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';

type Row = { endpoint: string; status: 'pass' | 'fail' | 'running' | 'pending'; detail: string };

const EMPTY: Row[] = [
  { endpoint: 'GET /v1/health', status: 'pending', detail: '' },
  { endpoint: 'POST /v1/videos (upload)', status: 'pending', detail: '' },
  { endpoint: 'POST /v1/videos/{id}/analyze', status: 'pending', detail: '' },
  { endpoint: 'GET /v1/videos/{id}/clips', status: 'pending', detail: '' },
  { endpoint: 'POST /v1/videos/{id}/render', status: 'pending', detail: '' },
  { endpoint: 'GET /v1/clips/{clip_id}/download', status: 'pending', detail: '' },
  { endpoint: 'GET /v1/wallet', status: 'pending', detail: '' },
  { endpoint: 'GET /v1/analytics', status: 'pending', detail: '' },
  { endpoint: 'POST /v1/webhooks + test delivery', status: 'pending', detail: '' },
];

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export default function DevelopersTestClient() {
  const [apiKey, setApiKey] = useState('');
  const [webhookUrl, setWebhookUrl] = useState('');
  const [rows, setRows] = useState<Row[]>(EMPTY);
  const [running, setRunning] = useState(false);
  const [note, setNote] = useState('');
  const fileRef = useRef<HTMLInputElement>(null);

  const setRow = (endpoint: string, patch: Partial<Row>) =>
    setRows((prev) => prev.map((r) => (r.endpoint === endpoint ? { ...r, ...patch } : r)));

  async function call(method: string, path: string, body?: unknown, extraHeaders: Record<string, string> = {}) {
    const headers: Record<string, string> = { 'X-API-Key': apiKey, ...extraHeaders };
    let payload: BodyInit | undefined;
    if (body !== undefined) {
      payload = JSON.stringify(body);
      headers['Content-Type'] = 'application/json';
    }
    const r = await fetch(`${API}${path}`, { method, headers, body: payload });
    const text = await r.text();
    let data: Record<string, unknown> = {};
    try { data = JSON.parse(text); } catch { /* non-JSON body (download) */ }
    return { status: r.status, data, text };
  }

  async function waitJob(videoId: string, jobId: string, what: string) {
    for (let i = 0; i < 300; i++) {
      const { status, data } = await call('GET', `/v1/videos/${videoId}/jobs/${jobId}`);
      const job = (data.job ?? {}) as { status?: string };
      if (status === 200 && job.status === 'done') return true;
      if (job.status === 'failed' || job.status === 'cancelled') throw new Error(`${what} failed`);
      await sleep(2000);
    }
    throw new Error(`${what} timed out`);
  }

  async function run() {
    if (!apiKey.trim()) { setNote('Paste an API key first (create one from your API access page).'); return; }
    const file = fileRef.current?.files?.[0];
    if (!file) { setNote('Choose a video file first (mp4/mov/webm).'); return; }
    setRunning(true); setNote(''); setRows(EMPTY);
    try {
      const st = await fetchPublicApiStatus();
      if (!st.enabled) throw new Error('Public API is disabled — the test client cannot run while it is off.');

      setRow('GET /v1/health', { status: 'running', detail: '' });
      let res = await call('GET', '/v1/health');
      if (res.status !== 200) throw new Error(`health -> ${res.status}`);
      setRow('GET /v1/health', { status: 'pass', detail: `key ${String(res.data.key_prefix ?? '')}` });

      setRow('POST /v1/videos (upload)', { status: 'running', detail: '' });
      const form = new FormData();
      form.append('name', 'test client upload');
      form.append('file', file, file.name);
      const upRes = await fetch(`${API}/v1/videos`, { method: 'POST', headers: { 'X-API-Key': apiKey }, body: form });
      const up = await upRes.json().catch(() => ({}));
      if (upRes.status !== 202 || !up.video_id) throw new Error(`upload -> ${upRes.status}`);
      const videoId = String(up.video_id);
      for (let i = 0; i < 90; i++) {
        const v = await call('GET', `/v1/videos/${videoId}`);
        if (v.data.status === 'ready') break;
        if (v.data.status === 'failed') throw new Error('upload validation failed');
        await sleep(2000);
      }
      setRow('POST /v1/videos (upload)', { status: 'pass', detail: `video ${videoId}` });

      setRow('POST /v1/videos/{id}/analyze', { status: 'running', detail: '' });
      res = await call('POST', `/v1/videos/${videoId}/analyze`, { language: 'en' }, { 'Idempotency-Key': `test-client-${Date.now()}` });
      if (res.status !== 202 || !(res.data.job as { id?: string } | undefined)?.id) throw new Error(`analyze -> ${res.status}`);
      await waitJob(videoId, String((res.data.job as { id: string }).id), 'analyze');
      setRow('POST /v1/videos/{id}/analyze', { status: 'pass', detail: `charged ${String(res.data.minutes_charged ?? '?')} min` });

      setRow('GET /v1/videos/{id}/clips', { status: 'running', detail: '' });
      res = await call('GET', `/v1/videos/${videoId}/clips`);
      if (res.status !== 200) throw new Error(`list clips -> ${res.status}`);
      setRow('GET /v1/videos/{id}/clips', { status: 'pass', detail: `${((res.data.clips ?? []) as unknown[]).length} clips before render` });

      setRow('POST /v1/videos/{id}/render', { status: 'running', detail: '' });
      res = await call('POST', `/v1/videos/${videoId}/render`, {}, { 'Idempotency-Key': `test-client-render-${Date.now()}` });
      if (res.status !== 202 || !(res.data.job as { id?: string } | undefined)?.id) throw new Error(`render -> ${res.status}`);
      await waitJob(videoId, String((res.data.job as { id: string }).id), 'render');
      setRow('POST /v1/videos/{id}/render', { status: 'pass', detail: `watermark ${String(res.data.watermark_mode ?? '')}` });

      res = await call('GET', `/v1/videos/${videoId}/clips`);
      const clips = (res.data.clips ?? []) as { clip_id?: string; watermark_on?: boolean; watermark_kind?: string }[];
      if (!clips.length || !clips[0].clip_id) throw new Error('no clips after render');
      setRow('GET /v1/videos/{id}/clips', { status: 'pass', detail: `${clips.length} clip(s), watermark ${String(clips[0].watermark_kind ?? '')}` });

      setRow('GET /v1/clips/{clip_id}/download', { status: 'running', detail: '' });
      const dl = await fetch(`${API}/v1/clips/${clips[0].clip_id}/download`, { headers: { 'X-API-Key': apiKey } });
      if (!dl.ok) throw new Error(`download -> ${dl.status}`);
      const blob = await dl.blob();
      setRow('GET /v1/clips/{clip_id}/download', { status: 'pass', detail: `${blob.size} bytes` });

      setRow('GET /v1/wallet', { status: 'running', detail: '' });
      res = await call('GET', '/v1/wallet');
      if (res.status !== 200) throw new Error(`wallet -> ${res.status}`);
      setRow('GET /v1/wallet', { status: 'pass', detail: `API minutes this week: ${String(res.data.api_minutes_used_this_week ?? '?')}` });

      setRow('GET /v1/analytics', { status: 'running', detail: '' });
      res = await call('GET', '/v1/analytics');
      if (res.status !== 200) throw new Error(`analytics -> ${res.status}`);
      setRow('GET /v1/analytics', { status: 'pass', detail: `${String(res.data.total_requests ?? '?')} requests` });

      setRow('POST /v1/webhooks + test delivery', { status: 'running', detail: '' });
      if (!webhookUrl.trim()) {
        setRow('POST /v1/webhooks + test delivery', { status: 'fail', detail: 'no webhook URL entered — skipped' });
      } else {
        res = await call('POST', '/v1/webhooks', { url: webhookUrl.trim(), events: ['webhook.test'] });
        if (res.status !== 201 || !(res.data.id as string | undefined)) throw new Error(`webhook create -> ${res.status}`);
        const hookId = String(res.data.id);
        res = await call('POST', `/v1/webhooks/${hookId}/test`);
        if (res.status !== 200) throw new Error(`webhook test -> ${res.status}`);
        setRow('POST /v1/webhooks + test delivery', { status: 'pass', detail: 'test event sent — check your receiver and analytics for the delivery' });
      }
      setNote('Run finished. Check your receiver for the webhook delivery, and the analytics page for the recorded requests.');
    } catch (e) {
      setNote(e instanceof Error ? e.message : 'Run failed.');
      setRows((prev) => prev.map((r) => (r.status === 'running' ? { ...r, status: 'fail', detail: e instanceof Error ? e.message : 'failed' } : r)));
    }
    setRunning(false);
  }

  return (
    <main className="mx-auto max-w-3xl px-4 py-16">
      <h1 className="text-3xl font-bold">API test client</h1>
      <p className="mt-4 leading-relaxed text-[var(--ss-muted)]">
        Testing only. This page calls the real Public API with a real key — auth, rate limits and the minutes
        system all apply, exactly as for any other API client. Nothing here bypasses them. The key you paste
        stays in this page only; close the page and it is gone.
      </p>
      <div className="mt-6 space-y-3">
        <label className="block text-sm font-medium">API key
          <input type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} placeholder="sk_live_…" className="mt-1 w-full rounded-lg border border-[var(--ss-line-strong)] bg-[var(--ss-raised)] px-3 py-2" />
        </label>
        <label className="block text-sm font-medium">Video file (mp4/mov/webm)
          <input ref={fileRef} type="file" accept="video/mp4,video/quicktime,video/webm" className="mt-1 w-full" />
        </label>
        <label className="block text-sm font-medium">Webhook URL (optional, for the delivery step)
          <input type="url" value={webhookUrl} onChange={(e) => setWebhookUrl(e.target.value)} placeholder="https://example.com/hooks/shortsage" className="mt-1 w-full rounded-lg border border-[var(--ss-line-strong)] bg-[var(--ss-raised)] px-3 py-2" />
        </label>
        <button onClick={run} disabled={running} className="rounded-lg bg-[var(--ss-accent)] px-4 py-2 font-medium text-black disabled:opacity-50">
          {running ? 'Running…' : 'Run all endpoint tests'}
        </button>
        {note && <p className="text-sm text-[var(--ss-muted)]">{note}</p>}
      </div>
      <table className="mt-8 w-full text-left text-sm">
        <thead><tr><th className="py-2">Endpoint</th><th className="py-2">Result</th><th className="py-2">Detail</th></tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.endpoint} className="border-t border-[var(--ss-line)]">
              <td className="py-2 pr-2"><code>{r.endpoint}</code></td>
              <td className="py-2 pr-2">{r.status === 'pass' ? 'PASS' : r.status === 'fail' ? 'FAIL' : r.status === 'running' ? 'RUNNING' : '—'}</td>
              <td className="py-2 text-[var(--ss-muted)]">{r.detail}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </main>
  );
}
