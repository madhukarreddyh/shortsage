'use client';
import AdminShell from '@/components/AdminShell';

/** Admin — publishing overview. The per-platform setup lives on
 *  the sub-pages (TikTok client + account, connected accounts for
 *  YouTube/Instagram/Facebook); this page is the landing route so
 *  /handrika/publish is a real page instead of a 404. */
export default function AdminPublishPage() {
  const cards = [
    { href: '/handrika/publish/tiktok', title: 'TikTok publishing', desc: 'Save the TikTok client key + secret and connect the TikTok account for direct posting.' },
    { href: '/handrika/connections', title: 'Connected accounts', desc: 'Who has connected which platform, publish jobs by status and by platform, failures, per-platform quotas and kill switches.' },
    { href: '/handrika/social', title: 'Footer social links', desc: 'ShortSage\u2019s own public YouTube, Instagram, X and Facebook profile links shown in the site footer.' },
    { href: '/handrika/flags', title: 'Feature flags', desc: 'Kill switches for uploads, analysis, rendering, publishing and signups — enforced server-side.' },
  ];
  return (
    <AdminShell active="publish" title="Publishing" description="Direct posting to YouTube, Instagram and TikTok, and the accounts behind it.">
      <p className="mt-2 text-[var(--ss-muted)]">Publishing runs from the owner\u2019s connected accounts (YouTube and Instagram via Meta, TikTok via its own client). Pick a platform below to set it up or check its status.</p>
      <div className="mt-6 grid gap-4 sm:grid-cols-2">
        {cards.map((c) => (
          <a key={c.href} href={c.href} className="card block p-5 hover:border-[var(--ss-accent)]">
            <h2 className="font-semibold">{c.title}</h2>
            <p className="mt-1 text-sm text-[var(--ss-muted)]">{c.desc}</p>
            <span className="mt-3 inline-block text-sm font-semibold text-[var(--ss-accent-text)]">Open →</span>
          </a>
        ))}
      </div>
    </AdminShell>
  );
}
