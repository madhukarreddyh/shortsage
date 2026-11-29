'use client';
import { useEffect, useState } from 'react';
import {
  adminGetPhoneVerificationSettings, adminTestPhoneSend, adminUpdatePhoneVerificationSettings,
  type PhoneVerificationProvider, type PhoneVerificationSettings,
} from '@/lib/api';

/** Admin — phone verification (SMS OTP) provider settings.
 *
 * Lives on the Feature flags page, under the switches. The ON/OFF
 * switch itself is the `phone_verification` flag in the switches
 * list above (PATCH /api/admin/flags) — this section only configures
 * the SMS provider used while it is on.
 *
 * Credentials are WRITE-ONLY: the server never returns them, only
 * `configured` + masked hints. The inputs start empty; a blank
 * field keeps the stored value ("Saved — leave blank to keep").
 * The test-send button sends a REAL SMS to the entered number, so
 * it fires only on an explicit admin click.
 */
export default function PhoneVerificationSettings({ flagOn }: { flagOn: boolean }) {
  const [settings, setSettings] = useState<PhoneVerificationSettings | null>(null);
  const [provider, setProvider] = useState<PhoneVerificationProvider>('mock');
  const [twilioSid, setTwilioSid] = useState('');
  const [twilioToken, setTwilioToken] = useState('');
  const [twilioFrom, setTwilioFrom] = useState('');
  const [msg91AuthKey, setMsg91AuthKey] = useState('');
  const [msg91Sender, setMsg91Sender] = useState('');
  const [testPhone, setTestPhone] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [testBusy, setTestBusy] = useState(false);

  async function load() {
    try {
      const s = await adminGetPhoneVerificationSettings();
      setSettings(s);
      setProvider(s.provider);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load phone verification settings.');
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function save() {
    setBusy(true); setError(''); setMessage('');
    try {
      // Only filled-in fields are sent — a blank credential field
      // keeps the stored value instead of wiping it.
      const patch: Record<string, string> = { provider };
      if (twilioSid.trim()) patch.twilio_sid = twilioSid.trim();
      if (twilioToken.trim()) patch.twilio_token = twilioToken.trim();
      if (twilioFrom.trim()) patch.twilio_from = twilioFrom.trim();
      if (msg91AuthKey.trim()) patch.msg91_auth_key = msg91AuthKey.trim();
      if (msg91Sender.trim()) patch.msg91_sender = msg91Sender.trim();
      const updated = await adminUpdatePhoneVerificationSettings(patch);
      setSettings(updated);
      setTwilioSid(''); setTwilioToken(''); setTwilioFrom(''); setMsg91AuthKey(''); setMsg91Sender('');
      setMessage('Phone verification settings saved.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed.');
    }
    setBusy(false);
  }

  async function testSend() {
    const phone = testPhone.replace(/[\s-]/g, '');
    if (!/^\+?[1-9]\d{6,14}$/.test(phone)) {
      setError('Enter a valid test phone number, with country code (e.g. +919999999999).');
      return;
    }
    setTestBusy(true); setError(''); setMessage('');
    try {
      const r = await adminTestPhoneSend(phone);
      setMessage(r.detail || `Test SMS sent to ${phone}.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Test SMS failed.');
    }
    setTestBusy(false);
  }

  return (
    <section className="card mt-6 p-5">
      <h2 className="section-title">Phone verification (SMS)</h2>
      <p className="mt-2 text-sm text-[var(--ss-muted)]">
        Phone verification is currently <strong>{flagOn ? 'ON' : 'OFF'}</strong> — use the
        &ldquo;Phone verification&rdquo; switch above to turn it on or off. It is OFF by default.
      </p>
      <div role="alert" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
        Turning phone verification on requires an SMS provider configured below. Every
        verification code — and every test SMS — costs money per message (Twilio / MSG91
        rates apply), so enable it only when you are ready to pay for SMS.
      </div>

      {error && <p role="alert" className="mt-4 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-4 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      {!settings && !error && <p className="mt-4 text-sm text-[var(--ss-muted)]">Loading…</p>}
      {settings && (
        <div className="mt-4 space-y-4">
          <p className="text-sm">
            Provider status: {settings.configured
              ? <strong className="text-green-300">Configured</strong>
              : <strong className="text-amber-300">Not configured</strong>}
            {settings.twilio_sid_hint && <span className="block text-xs text-[var(--ss-faint)]">Twilio SID: {settings.twilio_sid_hint}</span>}
            {settings.twilio_from_hint && <span className="block text-xs text-[var(--ss-faint)]">Twilio sender: {settings.twilio_from_hint}</span>}
            {settings.msg91_sender_hint && <span className="block text-xs text-[var(--ss-faint)]">MSG91 sender: {settings.msg91_sender_hint}</span>}
          </p>
          <div>
            <label className="label" htmlFor="pv-provider">SMS provider</label>
            <select id="pv-provider" className="input" value={provider} onChange={(e) => setProvider(e.target.value as PhoneVerificationProvider)}>
              <option value="twilio">Twilio</option>
              <option value="msg91">MSG91</option>
              <option value="mock">Mock (testing only — no real SMS is sent)</option>
            </select>
            {provider === 'mock' && <p className="mt-1 text-xs text-[var(--ss-faint)]">Mock mode logs the code server-side instead of sending an SMS. Use it only for testing — never for real signups.</p>}
          </div>

          {provider === 'twilio' && (
            <>
              <div>
                <label className="label" htmlFor="pv-twilio-sid">Twilio Account SID</label>
                <input id="pv-twilio-sid" className="input" autoComplete="off" value={twilioSid} onChange={(e) => setTwilioSid(e.target.value)} placeholder={settings.twilio_sid_hint ? 'Saved — leave blank to keep' : 'AC…'} />
              </div>
              <div>
                <label className="label" htmlFor="pv-twilio-token">Twilio Auth Token</label>
                <input id="pv-twilio-token" type="password" className="input" autoComplete="off" value={twilioToken} onChange={(e) => setTwilioToken(e.target.value)} placeholder="Saved — leave blank to keep" />
                <p className="mt-1 text-xs text-[var(--ss-faint)]">Stored server-side only. It is never shown back to you.</p>
              </div>
              <div>
                <label className="label" htmlFor="pv-twilio-from">Twilio sender number</label>
                <input id="pv-twilio-from" className="input" autoComplete="off" value={twilioFrom} onChange={(e) => setTwilioFrom(e.target.value)} placeholder={settings.twilio_from_hint ?? '+1…'} />
              </div>
            </>
          )}

          {provider === 'msg91' && (
            <>
              <div>
                <label className="label" htmlFor="pv-msg91-key">MSG91 Auth Key</label>
                <input id="pv-msg91-key" type="password" className="input" autoComplete="off" value={msg91AuthKey} onChange={(e) => setMsg91AuthKey(e.target.value)} placeholder="Saved — leave blank to keep" />
                <p className="mt-1 text-xs text-[var(--ss-faint)]">Stored server-side only. It is never shown back to you.</p>
              </div>
              <div>
                <label className="label" htmlFor="pv-msg91-sender">MSG91 Sender ID</label>
                <input id="pv-msg91-sender" className="input" autoComplete="off" value={msg91Sender} onChange={(e) => setMsg91Sender(e.target.value)} placeholder={settings.msg91_sender_hint ?? 'SHORTSAGE'} />
              </div>
            </>
          )}

          <button id="pv-save" className="btn-primary" onClick={save} disabled={busy}>{busy ? 'Saving…' : 'Save phone verification settings'}</button>

          <div className="border-t border-[var(--ss-border)] pt-4">
            <h3 className="font-semibold">Send a test SMS</h3>
            <p className="mt-1 text-xs text-[var(--ss-muted)]">Sends one real SMS to the number below using the saved provider. Only sent when you click the button — it costs one message.</p>
            <div className="mt-3 flex flex-col gap-2 sm:flex-row">
              <input id="pv-test-phone" type="tel" className="input flex-1" autoComplete="off" placeholder="+919999999999" value={testPhone} onChange={(e) => setTestPhone(e.target.value)} />
              <button id="pv-test-send" className="btn-ghost" onClick={testSend} disabled={testBusy}>{testBusy ? 'Sending…' : 'Send test SMS'}</button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
