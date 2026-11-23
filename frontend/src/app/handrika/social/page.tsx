'use client';
import AdminShell from '@/components/AdminShell';
import { useEffect, useState } from 'react';
import { fetchSocialLinks, adminUpdateSocialLinks, getAdminSession, type SocialLinks } from '@/lib/api';

const FIELDS: { key: keyof SocialLinks; label: string; placeholder: string }[] = [
  { key: 'youtube', label: 'YouTube channel URL', placeholder: 'https://www.youtube.com/@ShortSage' },
  { key: 'instagram', label: 'Instagram profile URL', placeholder: 'https://www.instagram.com/shortsage' },
  { key: 'twitter', label: 'Twitter / X profile URL', placeholder: 'https://x.com/shortsage' },
  { key: 'facebook', label: 'Facebook page URL', placeholder: 'https://www.facebook.com/shortsage' },
];

export default function AdminSocialLinks() {
  const [links, setLinks] = useState<SocialLinks>({ youtube: '', instagram: '', twitter: '', facebook: '' });
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    fetchSocialLinks()
      .then((l) => { setLinks(l); setLoaded(true); })
      .catch(() => setError('Could not load the current links.'));
  }, []);

  async function save() {
    setBusy(true); setError(''); setMessage('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      const saved = await adminUpdateSocialLinks(session.token, links);
      setLinks(saved);
      setMessage('Saved — the footer shows the new links on every page now.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed.');
    }
    setBusy(false);
  }

  return (
    <AdminShell active="social" title="Footer social links">
      <p className="mt-2 text-gray-400">The YouTube, Instagram, Twitter and Facebook icons in the site footer. Paste each profile URL below — leave a field empty and that icon stays hidden. These are ShortSage&apos;s own public profiles, not a user&apos;s connected accounts.</p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <section className="card mt-6 p-5">
        <div className="grid gap-4 sm:grid-cols-2">
          {FIELDS.map((f) => (
            <div key={f.key}>
              <label className="label" htmlFor={`social-${f.key}`}>{f.label}</label>
              <input
                id={`social-${f.key}`}
                className="input"
                value={links[f.key]}
                onChange={(e) => setLinks({ ...links, [f.key]: e.target.value })}
                placeholder={f.placeholder}
                inputMode="url"
                disabled={!loaded || busy}
              />
            </div>
          ))}
        </div>
        <div className="mt-5 flex flex-wrap items-center gap-3">
          <button className="btn-primary" onClick={save} disabled={!loaded || busy}>{busy ? 'Saving…' : 'Save social links'}</button>
          <span className="text-sm text-gray-400">Links must start with https:// — empty hides the icon. The footer updates immediately; no rebuild needed.</span>
        </div>
      </section>
      <p className="mt-4 text-sm text-gray-400"><a href="/" className="text-violet-300 underline">Open the home page</a> and scroll to the footer to see the icons.</p>
    </AdminShell>
  );
}
