'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { fetchPublicApiStatus, fetchPublicOpenApi } from '@/lib/api';

/** Public developer docs, rendered from the live public OpenAPI
 *  schema the backend serves at /api/developers/openapi.json — no
 *  third-party scripts. When the Public API is OFF (the default)
 *  this page shows "Developer tools coming soon" instead of the
 *  docs; the /v1 endpoints answer 404 in that state. */
export default function DevelopersPage() {
  const [status, setStatus] = useState<{ enabled: boolean; coming_soon_message: string | null } | null>(null);
  const [paths, setPaths] = useState<Record<string, Record<string, { summary: string }>> | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    fetchPublicApiStatus().then(setStatus).catch((e) => setError(e instanceof Error ? e.message : 'Could not load API status.'));
  }, []);
  useEffect(() => {
    if (status?.enabled) fetchPublicOpenApi().then((s) => setPaths(s.paths)).catch(() => {});
  }, [status]);

  if (error) return <main className="mx-auto max-w-3xl px-4 py-16"><p className="text-[var(--ss-muted)]">{error}</p></main>;
  if (!status) return <main className="mx-auto max-w-3xl px-4 py-16"><p className="text-[var(--ss-muted)]">Loading…</p></main>;

  if (!status.enabled) {
    return (
      <main className="mx-auto max-w-3xl px-4 py-16">
        <h1 className="text-3xl font-bold">Developer tools coming soon</h1>
        <p className="mt-4 leading-relaxed text-[var(--ss-muted)]">
          The ShortSage Public API is not open yet. When it launches here you will be able to upload a video,
          analyse it, list clips, render and download — all through your own app, billed on the same
          processing minutes as the ShortSage app.
        </p>
        <p className="mt-4 leading-relaxed text-[var(--ss-muted)]">
          Business API customers will create their own API key from their API access page after buying the
          Business API plan. Nothing is sold or shown until pricing is set.
        </p>
        <p className="mt-6"><Link href="/pricing" className="underline">See plans</Link></p>
      </main>
    );
  }

  const endpoints = paths ? Object.entries(paths).sort() : [];
  return (
    <main className="mx-auto max-w-3xl px-4 py-16">
      <h1 className="text-3xl font-bold">ShortSage Public API</h1>
      <p className="mt-4 leading-relaxed text-[var(--ss-muted)]">
        Turn long videos into vertical Shorts from your own app. Authenticate every request with your API key
        in the <code>X-API-Key</code> header. Keys belong to Business API customers — buy the Business API plan,
        then create a key from your API access page. The key is shown once at creation.
      </p>

      <h2 className="mt-10 text-xl font-semibold">How it works, end to end</h2>
      <ol className="mt-3 list-decimal space-y-2 pl-6 leading-relaxed text-[var(--ss-muted)]">
        <li><strong className="text-[var(--ss-text)]">Upload</strong> — POST /v1/videos with your video file (mp4/mov/webm). 202 means stored and queued for validation, not processed. Poll the video until its status is <code>ready</code> (about 2 seconds for a short clip).</li>
        <li><strong className="text-[var(--ss-text)]">Analyse</strong> — POST /v1/videos/{'{id}'}/analyze. 202 means queued. Minutes are charged once here, against your weekly minutes — the same minutes system as the app, so the API can never bypass your limits. A 15-second video costs 0.25 minutes and transcribes in about 12 seconds on the test server; longer videos scale with length. Poll the job until it is <code>done</code>.</li>
        <li><strong className="text-[var(--ss-text)]">List clips</strong> — GET /v1/videos/{'{id}'}/clips. Empty until a render finishes.</li>
        <li><strong className="text-[var(--ss-text)]">Render</strong> — POST /v1/videos/{'{id}'}/render. 202 means queued. Renders charge no additional minutes (minutes were charged at analyse). The ShortSage watermark is on by default for API renders — Business customers may switch it to their own logo or off from their API access page. Poll the job until <code>done</code> (about 12 seconds for a 5-second clip on the test server).</li>
        <li><strong className="text-[var(--ss-text)]">Download</strong> — GET /v1/clips/{'{clip_id}'}/download returns the finished vertical MP4.</li>
      </ol>
      <p className="mt-4 leading-relaxed text-[var(--ss-muted)]">
        Send an <code>Idempotency-Key</code> header with POSTs: repeating a call with the same key returns the
        stored response instead of doing the work twice. Rate limit: 120 requests per minute per key (429 with a
        Retry-After header when exceeded).
      </p>

      <h2 className="mt-10 text-xl font-semibold">Endpoints</h2>
      {endpoints.length === 0 && <p className="mt-3 text-[var(--ss-muted)]">Loading endpoint list…</p>}
      <ul className="mt-3 space-y-2">
        {endpoints.map(([path, methods]) => Object.entries(methods).map(([method, info]) => (
          <li key={`${method} ${path}`} className="rounded-lg border border-[var(--ss-line)] p-3">
            <code className="font-semibold">{method.toUpperCase()} {path}</code>
            <p className="mt-1 text-sm text-[var(--ss-muted)]">{info.summary}</p>
          </li>
        )))}
      </ul>

      <h2 className="mt-10 text-xl font-semibold">Errors</h2>
      <ul className="mt-3 list-disc space-y-1 pl-6 text-[var(--ss-muted)]">
        <li><code>401</code> — missing, unknown or revoked API key.</li>
        <li><code>403</code> — disabled key, or the key lacks the scope for that endpoint.</li>
        <li><code>404</code> — not found (also the answer for every /v1 endpoint while the Public API is disabled, and for resources belonging to another customer).</li>
        <li><code>422</code> — validation or limit error; the message says what to fix (for example, a video too long for the plan, or no minutes left).</li>
        <li><code>429</code> — too many requests; wait for Retry-After seconds.</li>
      </ul>

      <h2 className="mt-10 text-xl font-semibold">Webhooks</h2>
      <p className="mt-3 leading-relaxed text-[var(--ss-muted)]">
        Register a URL to receive <code>video.analyzed</code>, <code>clip.rendered</code> and <code>clip.failed</code> events.
        Every delivery is signed with HMAC-SHA256 over the raw JSON body — verify the <code>X-ShortSage-Signature</code> header
        (<code>sha256=&lt;hex&gt;</code>) with your webhook secret. Delivery status shows in your analytics.
      </p>

      <h2 className="mt-10 text-xl font-semibold">Automate ShortSage</h2>
      <p className="mt-3 leading-relaxed text-[var(--ss-muted)]">
        The same API also drives an MCP server for AI assistants, using your own API key — plans, minutes and
        rate limits apply exactly as above.
      </p>
      <h3 className="mt-6 text-lg font-semibold">AI assistant (MCP server)</h3>
      <p className="mt-2 leading-relaxed text-[var(--ss-muted)]">
        Let your AI assistant work with ShortSage directly: upload a video, analyse it, list clips, render and
        download, check your wallet and analytics. Add the ShortSage MCP server to your assistant&apos;s
        configuration (the server runs on your own machine and talks to the API above):
      </p>
      <pre className="mt-3 overflow-x-auto rounded-lg border border-[var(--ss-line)] p-3 text-sm">{`{
  "mcpServers": {
    "shortsage": {
      "command": "python3",
      "args": ["/path/to/shortsage/backend/mcp_server.py"],
      "env": {
        "SHORTSAGE_API_KEY": "your API key",
        "SHORTSAGE_API_BASE_URL": "https://shortsage-backend.onrender.com"
      }
    }
  }
}`}</pre>
      <p className="mt-3 leading-relaxed text-[var(--ss-muted)]">
        Available tools: check API health, list videos, upload a video, get a video, analyse a video, check a
        job, wait for a job to finish, list clips, render a video, download a clip, check the wallet, view
        analytics, show key details, list, create, delete or test webhooks, and check or resolve a video
        waiting for ShortSage Pro (use ShortSage Lite now, or cancel the wait).
      </p>
      <h2 className="mt-10 text-xl font-semibold">Billing and wallet</h2>
      <p className="mt-3 leading-relaxed text-[var(--ss-muted)]">
        API calls draw from the same weekly processing minutes as the app. Your Business wallet shows the weekly
        balance, what the API used (tracked separately from app usage), and what is left. API pricing is set by
        ShortSage and shown only once set — until then no price is displayed anywhere.
      </p>

      <p className="mt-10">
        <Link href="/developers/test" className="underline">Open the API test client</Link>
        {' — '}
        <Link href="/dashboard/api" className="underline">Business wallet and analytics</Link>
      </p>
    </main>
  );
}
