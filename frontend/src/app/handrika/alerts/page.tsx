'use client';
import AdminShell from '@/components/AdminShell';
import { useEffect, useState } from 'react';
import { fetchAlertsSettings, adminUpdateAlerts, adminTestAlerts, getAdminSession, type AlertsSettings } from '@/lib/api';

/** Admin — out-of-band webhook alerts. When emergency lockdown
 *  engages or a payment fails, ShortSage POSTs a small JSON payload
 *  (event + summary + timestamp, nothing secret) to the webhook URL
 *  saved here — a Slack/Discord/generic webhook receiver. The URL
 *  is stored 0600 on the server and never shown back; the admin GET
 *  only reports a host-only hint. Saving a URL turns alerts on; the
 *  switch pauses them without deleting the URL. */
export default function AdminAlerts() {
  const [settings, setSettings] = useState<AlertsSettings | null>(null);
  const [url, setUrl] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [testResult, setTestResult] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      setSettings(await fetchAlertsSettings(session.token));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load webhook alert settings.');
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function toggle() {
    if (!settings) return;
    setBusy(true); setError(''); setMessage(''); setTestResult('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      await adminUpdateAlerts(session.token, { enabled: !settings.enabled });
      setMessage(settings.enabled ? 'Webhook alerts disabled — no alert will be sent.' : 'Webhook alerts enabled.');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not change the alerts switch.');
    }
    setBusy(false);
  }

  async function save() {
    setBusy(true); setError(''); setMessage(''); setTestResult('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      await adminUpdateAlerts(session.token, { webhook_url: url.trim() });
      setMessage('Webhook URL saved — alerts are on. Send a test ping below to confirm the receiver answers.');
      setUrl('');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed.');
    }
    setBusy(false);
  }

  async function clear() {
    setBusy(true); setError(''); setMessage(''); setTestResult('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      await adminUpdateAlerts(session.token, { webhook_url: '' });
      setMessage('Webhook URL cleared — no alerts will be sent until a new URL is saved.');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Clear failed.');
    }
    setBusy(false);
  }

  async function test() {
    setBusy(true); setError(''); setMessage(''); setTestResult('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      const result = await adminTestAlerts(session.token);
      setTestResult(result.delivered
        ? `Test ping delivered — receiver answered HTTP ${result.status}.`
        : `Test ping NOT delivered — ${result.detail}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Test ping failed.');
    }
    setBusy(false);
  }

  return (
    <AdminShell active="alerts" title="Webhook alerts (out-of-band)">
      <p className="mt-2 text-gray-400">
        When emergency lockdown engages or a payment fails, ShortSage posts a small JSON payload to a webhook URL you
        save here (a Slack, Discord or generic webhook receiver). The payload carries only the event name, a short
        summary and a timestamp — no secrets, no card data, no raw gateway payloads. If the receiver is down, the
        lockdown or payment flow still completes; the failure is only logged.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
      {testResult && <p role="status" className={`mt-6 rounded-lg border p-3 text-sm ${testResult.startsWith('Test ping delivered') ? 'border-green-500/40 bg-green-500/10 text-green-300' : 'border-amber-500/40 bg-amber-500/10 text-amber-300'}`}>{testResult}</p>}

      <section className="card mt-6 p-5">
        <h2 className="text-xl font-bold">Current status</h2>
        {!settings && <p className="mt-2 text-sm text-gray-400">Loading…</p>}
        {settings && (
          <div className="mt-4 space-y-3 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span aria-hidden="true" className={`h-2.5 w-2.5 rounded-full ${settings.configured && settings.enabled ? 'bg-green-400' : 'bg-amber-400'}`} />
              <span className="text-gray-300">Webhook alerts:</span>
              <strong className="text-white">{settings.configured ? (settings.enabled ? 'On — lockdown and payment failures page the webhook' : 'Off — disabled by the admin switch') : 'Off — no webhook URL saved'}</strong>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-gray-300">Receiver:</span>
              <strong className="text-white">{settings.url_hint ? `${settings.url_hint} (full URL never shown back)` : 'Not set'}</strong>
            </div>
            <div className="flex flex-wrap gap-2">
              <button id="alerts-toggle" className="btn-ghost mt-2" onClick={toggle} disabled={busy || !settings.configured}>
                {settings.enabled ? 'Disable alerts' : 'Enable alerts'}
              </button>
              <button id="alerts-test" className="btn-ghost mt-2" onClick={test} disabled={busy || !settings.configured || !settings.enabled}>
                Send test ping
              </button>
              <button id="alerts-clear" className="btn-ghost mt-2" onClick={clear} disabled={busy || !settings.configured}>
                Clear webhook URL
              </button>
            </div>
            {!settings.configured && <p className="text-xs text-gray-500">Save a webhook URL first — the switch and test ping only work once one is configured.</p>}
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="text-xl font-bold">Webhook URL</h2>
        <p className="mt-2 text-sm text-gray-400">Paste the full webhook URL (http or https). It is stored in a 0600 file on the server and never shown back after saving — to change receivers, paste the new URL here. Events sent: <code className="text-gray-300">lockdown_engaged</code>, <code className="text-gray-300">payment_failed</code>, and <code className="text-gray-300">test</code>.</p>
        <label className="label mt-4" htmlFor="alerts-webhook-url">Webhook URL</label>
        <input id="alerts-webhook-url" className="input" type="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://hooks.slack.com/services/… or your receiver URL" autoComplete="off" />
        <button id="alerts-save" className="btn-primary mt-4" onClick={save} disabled={busy || !url.trim()}>{busy ? 'Saving…' : 'Save webhook URL'}</button>
      </section>
    </AdminShell>
  );
}
