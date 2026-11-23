'use client';
import { useEffect, useState, type ReactNode } from 'react';
import { useRouter } from 'next/navigation';
import {
  CreditCard, Stamp, Captions, RectangleHorizontal, FileText, Share2,
  Sparkles, Users, Wrench, ShieldAlert, ShieldCheck, Flag, Ban, Music2,
  Wallet, Receipt, History, Bell, FlaskConical, ScrollText,
} from 'lucide-react';
import AdminShell from '@/components/AdminShell';
import {
  getAdminSession, adminListPages, fetchAnticheat, fetchAiSettings,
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
  '/handrika/emergency': <ShieldAlert size={18} />,
  '/handrika/anticheat': <ShieldCheck size={18} />,
  '/handrika/credits': <Wallet size={18} />,
  '/handrika/payments': <Receipt size={18} />,
  '/handrika/flags': <Flag size={18} />,
  '/handrika/notifications': <Bell size={18} />,
  '/handrika/beta-features': <FlaskConical size={18} />,
  '/handrika/versions': <History size={18} />,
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
      { href: '/handrika/pages', title: 'Pages (add / delete)', desc: 'Add, edit, hide and delete pages — policy pages and any other pages on the site.' },
      { href: '/handrika/versions', title: 'Versions & rollback', desc: 'Build history and settings snapshots — roll back plans and flags (never user data).' },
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
      { href: '/handrika/ai', title: 'AI highlights (Gemini + free OpenRouter fallback)', desc: 'AI highlight keys and the free fallback chain.' },
      { href: '/handrika/publish/tiktok', title: 'TikTok publishing', desc: 'Save the TikTok client key + secret and connect the TikTok account for direct posting.' },
    ],
  },
  {
    title: 'Users & safety',
    tools: [
      { href: '/handrika/referrals', title: 'Referrals & Devices', desc: 'Referral rewards and one-account-per-device bindings.' },
      { href: '/handrika/maintenance', title: 'Maintenance mode', desc: 'Put the app into maintenance mode during updates.' },
      { href: '/handrika/emergency', title: 'Emergency lockdown & alarm', desc: 'Lock the app read-only and review lockdown events.' },
      { href: '/handrika/anticheat', title: 'Anti-cheat', desc: 'Abuse signals, flagged identities and temporary blocks — for review, not verdicts.' },
      { href: '/handrika/flags', title: 'Feature flags', desc: 'Kill switches for uploads, analysis, rendering, publishing and signups — enforced server-side.' },
      { href: '/handrika/security', title: 'Bot protection (Cloudflare Turnstile)', desc: 'Bot check on login, register and forgot-password — only runs once both Turnstile keys are saved.' },
      { href: '/handrika/alerts', title: 'Webhook alerts (out-of-band)', desc: 'Lockdown and payment failures page an admin webhook URL — test ping included.' },
      { href: '/handrika/notifications', title: 'Notifications', desc: 'Admin inbox and broadcast announcements to all, paid, free or one user.' },
      { href: '/handrika/beta-features', title: 'Beta features (early access)', desc: 'Percentage rollout per feature — free % and paid % — plus release to all users.' },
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
    const session = getAdminSession();
    if (!session) {
      router.replace('/handrika/login');
      return;
    }
    setChecked(true);
    const token = session.token;
    Promise.allSettled([
      adminListPages(token),
      fetchAnticheat(token),
      fetchAiSettings(token),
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
  }, [router]);

  if (!checked) {
    return (
      <div className="mx-auto max-w-3xl px-4 py-14 text-center">
        <p className="text-gray-400">Checking admin sign-in…</p>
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
          <a key={c.label} href={c.href} className="card block p-5 transition hover:border-[#7C3AED]/60">
            <div className="flex items-center justify-between">
              <span className="flex h-9 w-9 items-center justify-center rounded-lg border border-[#7C3AED]/40 bg-[#7C3AED]/20 text-[#A78BFA]">{c.icon}</span>
            </div>
            <p className="mt-4 text-2xl font-semibold tabular-nums text-white">{c.value}</p>
            <p className="mt-1 text-xs font-medium uppercase tracking-wide text-[#94A3B8]">{c.label}</p>
            <p className="mt-0.5 text-xs text-[#64748B]">{c.hint}</p>
          </a>
        ))}
      </div>

      <div className="mt-4 grid gap-4 md:grid-cols-2">
        <div className="card flex flex-wrap items-center justify-between gap-3 p-5">
          <div>
            <p className="text-sm font-semibold text-gray-200">AI highlights</p>
            <p className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-gray-400">
              <span className="inline-flex items-center gap-1.5">
                <span aria-hidden="true" className={`h-2 w-2 rounded-full ${stats.ai?.configured ? 'bg-[#10B981]' : 'bg-[#F59E0B]'}`} />
                Gemini: <strong className="text-gray-200">{stats.ai ? (stats.ai.configured ? 'Configured' : 'Not configured') : '—'}</strong>
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span aria-hidden="true" className={`h-2 w-2 rounded-full ${stats.ai?.openrouter_configured ? 'bg-[#10B981]' : 'bg-[#F59E0B]'}`} />
                OpenRouter: <strong className="text-gray-200">{stats.ai ? (stats.ai.openrouter_configured ? 'Configured' : 'Not configured') : '—'}</strong>
              </span>
            </p>
          </div>
          <a href="/handrika/ai" className="text-sm font-semibold text-[#A78BFA]">Manage →</a>
        </div>
        <div className="card flex flex-wrap items-center justify-between gap-3 p-5">
          <div>
            <p className="text-sm font-semibold text-gray-200">Publishing</p>
            <p className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-gray-400">
              <span className="inline-flex items-center gap-1.5">
                <span aria-hidden="true" className={`h-2 w-2 rounded-full ${stats.youtube?.connected ? 'bg-[#10B981]' : 'bg-[#F59E0B]'}`} />
                YouTube publishing: {stats.youtube
                  ? (stats.youtube.connected ? <>Connected — <strong className="text-gray-200">{stats.youtube.channel_title || 'channel'}</strong></> : 'Not connected')
                  : '—'}
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span aria-hidden="true" className={`h-2 w-2 rounded-full ${stats.tiktok?.connected ? 'bg-[#10B981]' : 'bg-[#F59E0B]'}`} />
                TikTok publishing: {stats.tiktok
                  ? (stats.tiktok.connected ? <>Connected{stats.tiktok.account_name ? <> — <strong className="text-gray-200">{stats.tiktok.account_name}</strong></> : ''}</> : (stats.tiktok.client_configured ? 'Not connected' : 'Not set up'))
                  : '—'}
              </span>
            </p>
          </div>
          <a href="/handrika/publish/tiktok" className="text-sm font-semibold text-[#A78BFA]">TikTok publishing →</a>
        </div>
      </div>

      {SECTIONS.map((section) => (
        <section key={section.title} className="mt-10">
          <h2 className="text-xl font-semibold tracking-tight text-white">{section.title}</h2>
          <div className="mt-4 grid gap-4 md:grid-cols-2 lg:grid-cols-3">
            {section.tools.map((tool) => (
              <a key={tool.href} href={tool.href} className="card group block p-5 transition hover:border-[#7C3AED]/60">
                <span className="flex h-9 w-9 items-center justify-center rounded-lg border border-[#7C3AED]/40 bg-[#7C3AED]/20 text-[#A78BFA]">{TOOL_ICONS[tool.href]}</span>
                <p className="mt-3 font-semibold text-white">{tool.title}</p>
                <p className="mt-1.5 text-sm leading-relaxed text-gray-400">{tool.desc}</p>
                <p className="mt-4 text-sm font-semibold text-[#A78BFA]">
                  Open <span className="inline-block transition-transform group-hover:translate-x-1" aria-hidden="true">→</span>
                </p>
              </a>
            ))}
          </div>
        </section>
      ))}

      <p className="mt-10 text-center text-xs text-gray-500">Signing in stays in this browser tab only — closing the tab signs you out. The old ADMIN_TOKEN still works on the tool pages if you type it in.</p>
    </AdminShell>
  );
}
