'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import { adminListFlags, adminSetFlags, getAdminSession, type FeatureFlags } from '@/lib/api';

/** Admin — feature flags (Phase 6 kill switches). When a flag is OFF
 *  the matching endpoints answer 503 with a plain message and the
 *  frontend hides or disables the action. The server enforces the
 *  flags too — turning one off here never relies on the UI. */
const FLAG_INFO: { key: string; label: string; desc: string }[] = [
  { key: 'uploads', label: 'Uploads', desc: 'Users can upload long videos.' },
  { key: 'analysis', label: 'Video analysis', desc: 'Transcription and AI highlight finding run.' },
  { key: 'rendering', label: 'Rendering', desc: 'Vertical clips render.' },
  { key: 'publishing', label: 'Publishing', desc: 'Clips can be published to YouTube, Instagram, Facebook and TikTok.' },
  { key: 'signups', label: 'New signups', desc: 'New accounts can be created.' },
];

export default function AdminFlags() {
  const [flags, setFlags] = useState<FeatureFlags | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      setFlags(await adminListFlags(session.token));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load feature flags.');
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function save() {
    if (!flags) return;
    setBusy(true); setError(''); setMessage('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      const updated = await adminSetFlags(session.token, flags);
      setFlags(updated);
      setMessage('Feature flags saved — they take effect immediately.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed.');
    }
    setBusy(false);
  }

  return (
    <AdminShell active="flags" title="Feature flags" description="Kill switches for the main features — enforced server-side.">
      <p className="mt-2 text-gray-400">
        One switch per major feature. When a flag is off, the matching endpoints answer with a plain “turned off” message and the app hides or disables that action. The check is enforced on the server, so turning a feature off here works even if someone calls the API directly. A snapshot is taken before every change, so you can roll back from the Versions page.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <section className="card mt-6 p-5">
        <h2 className="text-xl font-bold">Switches</h2>
        {!flags && <p className="mt-2 text-sm text-gray-400">Loading…</p>}
        {flags && (
          <div className="mt-4 space-y-3">
            {FLAG_INFO.map((f) => (
              <label key={f.key} className="flex items-start gap-3 text-sm">
                <input
                  id={`flag-${f.key}`}
                  type="checkbox"
                  className="mt-1"
                  checked={flags[f.key] !== false}
                  onChange={(e) => setFlags({ ...flags, [f.key]: e.target.checked })}
                />
                <span>
                  <strong>{f.label}</strong> — {f.desc}
                  <span className="block text-xs text-gray-500">{flags[f.key] !== false ? 'On' : 'Off — the feature is paused'}</span>
                </span>
              </label>
            ))}
          </div>
        )}
        <button id="flags-save" className="btn-primary mt-5" onClick={save} disabled={busy || !flags}>Save feature flags</button>
      </section>
    </AdminShell>
  );
}
