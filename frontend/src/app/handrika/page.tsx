'use client';
import { useEffect, useState, type ReactNode } from 'react';
import { useRouter } from 'next/navigation';
import {
  CreditCard, Stamp, Captions, RectangleHorizontal, FileText, Share2,
  Sparkles, Users, Wrench, ShieldCheck, Flag, Ban, Music2,
  Wallet, Receipt, History, Bell, FlaskConical, ScrollText, HardDrive,
  RotateCcw,
} from 'lucide-react';
import AdminShell from '@/components/AdminShell';
import {
  adminMe, adminListPages, fetchAnticheat, fetchAiSettings,
  youtubePublishStatus, tiktokStatus, type AiSettings, type TiktokStatus,
} from '@/lib/api';

const TOOL_ICONS: Record<string, ReactNode> = {
  '/handrika/plans': <CreditCard size={18} />,
  '/handrika/watermark': <Stamp size={18} />,
  '/handrika/captions/languages': <Captions size={18} />,
  '/handrika/ratios': <RectangleHorizontal size={18} />,
  '/handrika/pages': <FileText size={18} />,
  '/handrika/social': <Share2 size={18} />,
  '/handrika/ai': <Sparkles size={18} />,
  '/handrika/publish/tiktok': <Music2 size={18} />,
  '/handrika/referrals': <Users size={18} />,
  '/handrika/maintenance': <Wrench size={18} />,
  '/handrika/anticheat': <ShieldCheck size={18} />,
  '/handrika/credits': <Wallet size={18} />,
  '/handrika/payments': <Receipt size={18} />,
  '/handrika/flags': <Flag size={18} />,
  '/handrika/notifications': <Bell size={18} />,
  '/handrika/beta-features': <FlaskConical size={18} />,
  '/handrika/versions': <History size={18} />,
  '/handrika/releases': <RotateCcw size={18} />,
  '/handrika/storage': <HardDrive size={18} />,
  '/handrika/users': <Users size={18} />,
  '/handrika/live-watch': <FlaskConical size={18} />,
  '/handrika/audit': <ScrollText size={18} />,
};

const SECTIONS: {
  title: string;
  tools: { href: string; title: string; desc: string }[];
}[] = [
  {
    title: 'Plans & content',
    tools: [
      { href: '/handrika/plans', title: 'Plans & Email', desc: 'Edit plans, prices, yearly discounts and email settings.' },
      { href: '/handrika/watermark', title: 'Watermark', desc: 'Control the watermark text, logo, opacity and movement.' },
      { href: '/handrika/captions/languages', title: 'Caption languages', desc: 'Add and manage caption languages and fonts.' },
      { href: '/handrika/ratios', title: 'Video ratios', desc: 'Manage aspect ratios and which plans can use them.' },
      { href: '/handrika/pages', title: 'Pages', desc: 'Add, edit, hide and delete pages — policy pages and any other pages on the site.' },
      { href: '/handrika/storage', title: 'Storage', desc: 'Total storage used, per-user usage and the auto-delete sweeper.' },
      { href: '/handrika/versions', title: 'Versions & rollback', desc: 'Build history and settings snapshots — roll back plans and flags (never user data).' },
      { href: '/handrika/releases', title: 'Releases & rollback', desc: 'Deployed code versions — roll back to a previous release (code only, never data).' },
    ],
  },
  {
    title: 'Billing & payments',
    tools: [
      { href: '/handrika/credits', title: 'User credits', desc: 'Per-user minutes and clips, ledger, admin grant and adjust.' },
      { href: '/handrika/payments', title: 'Payments', desc: 'Gateway keys, orders, refunds and the payment audit log.' },
    ],
  },
  {
    title: 'Publishing & AI',
    tools: [
      { href: '/handrika/social', title: 'Footer social links', desc: 'Set the YouTube, Instagram, Twitter and Facebook links in the footer.' },
      { href: '/handrika/ai', title: 'AI highlights', desc: 'AI highlight keys and the free fallback chain.' },
      { href: '/handrika/publish/tiktok', title: 'TikTok publishing', desc: 'Save the TikTok client key + secret and connect the TikTok account for direct posting.' },
      { href: '/handrika/live-watch', title: 'Live Watch', desc: 'Live stream clipping — settings, quotas and watched sessions.' },
    ],
  },
  {
    title: 'Users & safety',
    tools: [
      { href: '/handrika/users', title: 'Users', desc: 'All users, plans, bans and per-user admin actions.' },
      { href: '/handrika/referrals', title: 'Referrals & Devices', desc: 'Referral rewards and one-account-per-device bindings.' },
      { href: '/handrika/maintenance', title: 'Maintenance mode', desc: 'Put the app into maintenance mode during updates.' },
      { href: '/handrika/anticheat', title: 'Anti-cheat', desc: 'Abuse signals, flagged identities and temporary blocks — for review, not verdicts.' },
      { href: '/handrika/flags', title: 'Feature flags', desc: 'Kill switches for uploads, analysis, rendering, publishing and signups — enforced server-side.' },
      { href: '/handrika/security', title: 'Bot protection', desc: 'Bot check on login, register and forgot-password — only runs once both Turnstile keys are saved.' },
      { href: '/handrika/alerts', title: 'Webhook alerts', desc: 'Payment failures page an admin webhook URL — test ping included.' },
      { href: '/handrika/notifications', title: 'Notifications', desc: 'Admin inbox and broadcast announcements to all, paid, free or one user.' },
      { href: '/handrika/beta-features', title: 'Beta features', desc: 'Percentage rollout per feature — free % and paid % — plus release to all users.' },
      { href: '/handrika/audit', title: 'Audit log', desc: 'Every admin action, payment, credit and plan change — newest first, read-only.' },
    ],
  },
];

type Stats = {
  pages: number | null;
  eventsToday: number | null;
  flagged: number | null;
  blocks: number | null;
  ai: AiSettings | null;
  youtube: { connected: boolean; channel_title: string } | null;
  tiktok: TiktokStatus | null;
};

function statValue(v: number | null): string {
  return v === null ? '—' : String(v);
}

export default function Handrika() {
  const router = useRouter();
  const [checked, setChecked] = useState(false);
  const [stats, setStats] = useState<Stats>({
    pages: null, eventsToday: null, flagged: null, blocks: null, ai: null, youtube: null, tiktok: null,
  });

  useEffect(() => {
    adminMe().then(() => {
      setChecked(true);
      Promise.allSettled([
        adminListPages(),
        fetchAnticheat(),
        fetchAiSettings(),
        youtubePublishStatus(),
        tiktokStatus(),
      ]).then(([p, a, ai, yt, tt]) => {
      setStats({
        pages: p.status === 'fulfilled' ? p.value.length : null,
        eventsToday: a.status === 'fulfilled' ? a.value.totals.events_today : null,
        flagged: a.status === 'fulfilled' ? a.value.totals.flagged : null,
        blocks: a.status === 'fulfilled' ? a.value.totals.active_blocks : null,
        ai: ai.status === 'fulfilled' ? ai.value : null,
        youtube: yt.status === 'fulfilled' ? yt.value : null,
        tiktok: tt.status === 'fulfilled' ? tt.value : null,
      });
    });
  }).catch(() => router.replace('/handrika/login'));
}, [router]);

  if (!checked) {
    return (
      <div className="mx-auto max-w-3xl px-4 py-14 text-center">
        <p className="text-[var(--ss-muted)]">Checking admin sign-in…</p>
      </div>
    );
  }

  const statCards: { label: string; value: string; href: string; hint: string; icon: ReactNode }[] = [
    { label: 'Custom pages', value: statValue(stats.pages), href: '/handrika/pages', hint: 'live on the site', icon: <FileText size={18} /> },
    { label: 'Anti-cheat events today', value: statValue(stats.eventsToday), href: '/handrika/anticheat', hint: 'signals recorded today', icon: <ShieldCheck size={18} /> },
    { label: 'Flagged for review', value: statValue(stats.flagged), href: '/handrika/anticheat', hint: 'need a human look', icon: <Flag size={18} /> },
    { label: 'Active blocks', value: statValue(stats.blocks), href: '/handrika/anticheat', hint: 'temporary, 1 hour', icon: <Ban size={18} /> },
  ];

  return (
    <AdminShell active="dashboard" title="Dashboard" description="Everything here changes the live app for all users — change settings carefully.">
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {statCards.map((c) => (
          <a key={c.label} href={c.href} className="card block p-5 transition hover:border-[var(--ss-accent)]">
            <div className="flex items-center justify-between">
              <span className="flex h-9 w-9 items-center justify-center rounded-lg border border-[var(--ss-accent)] bg-[var(--ss-accent-soft)] text-[var(--ss-accent-text)]">{c.icon}</span>
            </div>
            <p className="mt-4 stat-num tabular-nums">{c.value}</p>
            <p className="mt-1 text-xs font-medium uppercase tracking-wide text-[var(--ss-muted)]">{c.label}</p>
            <p className="mt-0.5 text-xs text-[var(--ss-faint)]">{c.hint}</p>
          </a>
        ))}
      </div>

      <div className="mt-4 grid gap-4 md:grid-cols-2">
        <div className="card flex flex-wrap items-center justify-between gap-3 p-5">
          <div>
            <p className="text-sm font-semibold text-[var(--ss-text)]">AI highlights</p>
            <p className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-[var(--ss-muted)]">
              <span className="inline-flex items-center gap-1.5">
                <span aria-hidden="true" className={`h-2 w-2 rounded-full ${stats.ai?.configured ? 'bg-[var(--ss-ok)]' : 'bg-[var(--ss-warn)]'}`} />
                Gemini: <strong className="text-[var(--ss-text)]">{stats.ai ? (stats.ai.configured ? 'Configured' : 'Not configured') : '—'}</strong>
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span aria-hidden="true" className={`h-2 w-2 rounded-full ${stats.ai?.openrouter_configured ? 'bg-[var(--ss-ok)]' : 'bg-[var(--ss-warn)]'}`} />
                OpenRouter: <strong className="text-[var(--ss-text)]">{stats.ai ? (stats.ai.openrouter_configured ? 'Configured' : 'Not configured') : '—'}</strong>
              </span>
            </p>
          </div>
          <a href="/handrika/ai" className="text-sm font-semibold text-[var(--ss-accent-text)]">Manage →</a>
        </div>
        <div className="card flex flex-wrap items-center justify-between gap-3 p-5">
          <div>
            <p className="text-sm font-semibold text-[var(--ss-text)]">Publishing</p>
            <p className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-[var(--ss-muted)]">
              <span className="inline-flex items-center gap-1.5">
                <span aria-hidden="true" className={`h-2 w-2 rounded-full ${stats.youtube?.connected ? 'bg-[var(--ss-ok)]' : 'bg-[var(--ss-warn)]'}`} />
                YouTube publishing: {stats.youtube
                  ? (stats.youtube.connected ? <>Connected — <strong className="text-[var(--ss-text)]">{stats.youtube.channel_title || 'channel'}</strong></> : 'Not connected')
                  : '—'}
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span aria-hidden="true" className={`h-2 w-2 rounded-full ${stats.tiktok?.connected ? 'bg-[var(--ss-ok)]' : 'bg-[var(--ss-warn)]'}`} />
                TikTok publishing: {stats.tiktok
                  ? (stats.tiktok.connected ? <>Connected{stats.tiktok.account_name ? <> — <strong className="text-[var(--ss-text)]">{stats.tiktok.account_name}</strong></> : ''}</> : (stats.tiktok.client_configured ? 'Not connected' : 'Not set up'))
                  : '—'}
              </span>
            </p>
          </div>
          <a href="/handrika/publish/tiktok" className="text-sm font-semibold text-[var(--ss-accent-text)]">TikTok publishing →</a>
        </div>
      </div>

      {SECTIONS.map((section) => (
        <section key={section.title} className="mt-10">
          <h2 className="section-title">{section.title}</h2>
          <div className="mt-4 grid gap-4 md:grid-cols-2 lg:grid-cols-3">
            {section.tools.map((tool) => (
              <a key={tool.href} href={tool.href} className="card group block p-5 transition hover:border-[var(--ss-accent)]">
                <span className="flex h-9 w-9 items-center justify-center rounded-lg border border-[var(--ss-accent)] bg-[var(--ss-accent-soft)] text-[var(--ss-accent-text)]">{TOOL_ICONS[tool.href]}</span>
                <p className="mt-3 font-semibold text-[var(--ss-text)]">{tool.title}</p>
                <p className="mt-1.5 text-sm leading-relaxed text-[var(--ss-muted)]">{tool.desc}</p>
                <p className="mt-4 text-sm font-semibold text-[var(--ss-accent-text)]">
                  Open <span className="inline-block transition-transform group-hover:translate-x-1" aria-hidden="true">→</span>
                </p>
              </a>
            ))}
          </div>
        </section>
      ))}

      <p className="mt-10 text-center text-xs text-[var(--ss-faint)]">Sign in once — it stays signed in on this device until you log out.</p>
    </AdminShell>
  );
}
