'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import { adminListFlags, adminSetFlags, type FeatureFlags } from '@/lib/api';
import PhoneVerificationSettings from './PhoneVerificationSettings';

/** Admin — feature flags (Phase 6 kill switches). When a flag is OFF
 *  the matching endpoints answer 503 with a plain message and the
 *  frontend hides or disables the action. The server enforces the
 *  flags too — turning one off here never relies on the UI. */
const FLAG_INFO: { key: string; label: string; desc: string; /** A missing key means OFF (new flags the server has not shipped yet). */ missingMeansOff?: boolean }[] = [
  { key: 'uploads', label: 'Uploads', desc: 'Users can upload long videos.' },
  { key: 'analysis', label: 'Video analysis', desc: 'Transcription and AI highlight finding run.' },
  { key: 'rendering', label: 'Rendering', desc: 'Vertical clips render.' },
  { key: 'publishing', label: 'Publishing', desc: 'Clips can be published to YouTube, Instagram, Facebook and TikTok.' },
  { key: 'signups', label: 'New signups', desc: 'New accounts can be created.' },
  { key: 'virality', label: 'Virality score', desc: 'Score badges and the three-part breakdown show on recommended clips. The scores are still calculated server-side when this is off.' },
  { key: 'word_captions', label: 'Word-highlight captions', desc: 'Animated word-by-word captions and the caption editor show. Renders fall back to sentence captions when this is off.' },
  { key: 'clip_cleaning', label: 'Clip cleaning', desc: 'Silence and filler-word removal shows in the clip editor. When off, the clean endpoints answer 503.' },
  { key: 'auto_edit', label: 'Auto-edit', desc: 'Whole-video silence and filler-word removal shows on the project page. When off, the auto-edit endpoints answer 503.' },
  { key: 'media_library', label: 'Media library', desc: 'Free music, sound effects and motion graphics show on the project and clip pages. When off, the library endpoints answer 503.' },
  { key: 'pro_wait', label: 'Wait for ShortSage Pro', desc: 'When ShortSage Pro is unavailable, a Pro analysis pauses and the user chooses: wait for Pro, or use ShortSage Lite now. When off, Pro jobs fall back to Lite silently (the old behaviour) and already-waiting jobs are moved to Lite by the sweeper.' },
  { key: 'youtube_autopost', label: 'YouTube auto-post', desc: 'The Publish to YouTube button shows and publish jobs can be created. When off, the publish endpoints answer 503.' },
  { key: 'instagram_autopost', label: 'Instagram auto-post', desc: 'The Publish to Instagram button shows and Instagram publish jobs can be created. When off, the Instagram publish endpoints answer 503.' },
  { key: 'facebook_autopost', label: 'Facebook auto-post', desc: 'The Publish to Facebook button shows and Facebook publish jobs can be created. When off, the Facebook publish endpoints answer 503.' },
  { key: 'tiktok_autopost', label: 'TikTok auto-post', desc: 'The Publish to TikTok button shows and TikTok publish jobs can be created. When off, the TikTok publish endpoints answer 503.' },
  { key: 'scheduler', label: 'Post scheduler', desc: 'The “Schedule for later” option and the Scheduled posts page show, and posts can be scheduled. When off, the schedule endpoints answer 503. Already-scheduled posts still go out.' },
  { key: 'phone_verification', label: 'Phone verification', desc: 'Signup asks for a phone number and a 6-digit SMS code before creating the account. OFF by default — turning it on requires an SMS provider configured in the section below (SMS costs money per message). When off, signup is unchanged and the phone endpoints answer 503/422.', missingMeansOff: true },
];

export default function AdminFlags() {
  const [flags, setFlags] = useState<FeatureFlags | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      setFlags(await adminListFlags());
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load feature flags.');
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function save() {
    if (!flags) return;
    setBusy(true); setError(''); setMessage('');
    try {
      const updated = await adminSetFlags(flags);
      setFlags(updated);
      setMessage('Feature flags saved — they take effect immediately.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed.');
    }
    setBusy(false);
  }

  return (
    <AdminShell active="flags" title="Feature flags" description="Kill switches for the main features — enforced server-side.">
      <p className="mt-2 text-[var(--ss-muted)]">
        One switch per major feature. When a flag is off, the matching endpoints answer with a plain “turned off” message and the app hides or disables that action. The check is enforced on the server, so turning a feature off here works even if someone calls the API directly. A snapshot is taken before every change, so you can roll back from the Versions page.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <section className="card mt-6 p-5">
        <h2 className="section-title">Switches</h2>
        {!flags && <p className="mt-2 text-sm text-[var(--ss-muted)]">Loading…</p>}
        {flags && (
          <div className="mt-4 space-y-3">
            {FLAG_INFO.map((f) => {
              const on = f.missingMeansOff ? flags[f.key] === true : flags[f.key] !== false;
              return (
              <label key={f.key} className="flex items-start gap-3 text-sm">
                <input
                  id={`flag-${f.key}`}
                  type="checkbox"
                  className="mt-1"
                  checked={on}
                  onChange={(e) => setFlags({ ...flags, [f.key]: e.target.checked })}
                />
                <span>
                  <strong>{f.label}</strong> — {f.desc}
                  <span className="block text-xs text-[var(--ss-faint)]">{on ? 'On' : 'Off — the feature is paused'}</span>
                </span>
              </label>
              );
            })}
          </div>
        )}
        <button id="flags-save" className="btn-primary mt-5" onClick={save} disabled={busy || !flags}>Save feature flags</button>
      </section>

      <PhoneVerificationSettings flagOn={flags?.phone_verification === true} />
    </AdminShell>
  );
}
