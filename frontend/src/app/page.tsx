import Link from 'next/link';
import { ArrowRight, Play, Search, Sparkles, Upload, Users, Wand2 } from 'lucide-react';
import { pageMeta, jsonLd } from '@/lib/seo';
import HeroDemo from '@/components/landing/HeroDemo';
import ShowcaseSection from '@/components/landing/ShowcaseSection';
import StickyCta from '@/components/landing/StickyCta';
import { FEATURE_PILLS, LANDING_CLIPS } from '@/components/landing/clips';

export const metadata = pageMeta({
  title: 'Turn Long Videos Into Viral Shorts | ShortSage',
  description: 'AI finds your highest-emotion moments, adds studio-grade captions in 100+ languages, and formats vertical clips ready for YouTube Shorts, Reels, and TikTok.',
  path: '/',
  keywords: ['AI video repurposing', 'long video to shorts', 'AI shorts maker', 'YouTube Shorts maker'],
});

const orgLd = {
  '@context': 'https://schema.org',
  '@graph': [
    { '@type': 'Organization', name: 'ShortSage', url: 'https://shortsage.example.com' },
    { '@type': 'WebSite', name: 'ShortSage', url: 'https://shortsage.example.com' },
    { '@type': 'SoftwareApplication', name: 'ShortSage', applicationCategory: 'MultimediaApplication', operatingSystem: 'Web', offers: { '@type': 'Offer', price: '0', priceCurrency: 'INR' } },
  ],
};

// The three pillars: exactly the three strengths the landing page
// sells on — no comparisons, no rival names, outcomes first.
const pillars = [
  {
    icon: Search,
    title: 'Find Moments That Hook',
    text: 'Emotion detection + Prompt-to-Clip search lets you type what you want and extract it instantly.',
    query: 'find the funny story about startup failure',
  },
  {
    icon: Wand2,
    title: 'Studio-Grade Polish in 1 Click',
    text: 'Auto-reframe, speech enhancement, background music/SFX, animated captions in 100+ languages, and direct XML export for pro editors.',
    chips: ['Auto-reframe', 'Speech enhance', 'Music & SFX', 'XML export'],
  },
  {
    icon: Users,
    title: 'Built for Creators & Teams',
    text: 'Live Watch automatically clips new uploads, while team workspaces and brand kits keep agencies moving fast.',
  },
];

// Pricing tiers shown on the landing page — the real prices.
const tiers = [
  {
    name: 'Starter',
    price: 'Free',
    per: 'forever',
    minutes: '20 min / week',
    points: ['20 processing minutes every week', '720p exports', 'Watermark on clips', '2 GB storage'],
    cta: 'Start free',
    href: '/register',
    highlight: false,
  },
  {
    name: 'Creator',
    price: '₹799',
    per: '/ month',
    minutes: '90 min / week',
    points: ['90 processing minutes every week', '1080p, no watermark', 'Caption editing + SRT download', '10 GB storage · 30-day retention'],
    cta: 'Choose Creator',
    href: '/pricing',
    highlight: false,
  },
  {
    name: 'Studio Pro',
    price: '₹2,500',
    per: '/ month',
    minutes: '350 min / week',
    points: ['350 processing minutes every week', 'Up to 4K from real 4K sources', 'Translation + priority queue', '50 GB storage · 90-day retention'],
    cta: 'Choose Studio Pro',
    href: '/pricing',
    highlight: true,
  },
  {
    name: 'Business',
    price: 'Custom',
    per: 'talk to us',
    minutes: 'Unlimited',
    points: ['Unlimited weekly minutes', 'Team seats + API access', 'Custom limits & support', 'Priority onboarding'],
    cta: 'Contact us',
    href: '/contact',
    highlight: false,
  },
];

const steps = [
  { icon: Upload, title: '1. Upload', text: 'Drop in an MP4, MOV or WebM video up to your plan limit.' },
  { icon: Sparkles, title: '2. AI analyses', text: 'Transcription, then AI highlight selection with scores and reasons.' },
  { icon: Play, title: '3. Pick clips', text: 'Review recommended clips, edit start/end times and titles.' },
  { icon: ArrowRight, title: '4. Render & download', text: 'Real vertical MP4 files with captions — preview, then download.' },
];

// Top-scoring highlights, shown in the feature card as the real
// highlight list ShortSage produces for a video.
const topClips = [...LANDING_CLIPS].sort((a, b) => b.score - a.score).slice(0, 3);

export default function Home() {
  return (
    <div className="bg-[#050505] text-white">
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: jsonLd(orgLd) }} />
      <StickyCta />

      {/* ---------- Hero ---------- */}
      <section className="mx-auto max-w-[1200px] px-4 pb-16 pt-16 text-center md:pt-24">
        <p className="text-xs font-semibold uppercase tracking-[0.14em] text-[#9ca3af]">AI video repurposing studio</p>
        <h1 className="mx-auto mt-6 max-w-4xl font-display text-[44px] font-bold leading-[1.04] tracking-[-0.03em] text-white sm:text-[64px] md:text-[76px]">
          Turn Long Videos into
          <br />
          Viral Shorts—Automatically.
        </h1>
        <p className="mx-auto mt-6 max-w-2xl text-lg leading-relaxed text-[#9ca3af]">
          AI finds your highest-emotion moments, adds studio-grade captions in 100+ languages, and formats vertical clips ready for YouTube Shorts, Reels, and TikTok.
        </p>

        <div className="mt-9 flex flex-wrap items-center justify-center gap-3">
          <Link href="/register" className="inline-flex items-center gap-2 rounded-full bg-white px-7 py-3.5 text-base font-semibold text-black transition hover:bg-white/90">
            Start Free — 20 Mins Every Week <ArrowRight size={18} />
          </Link>
          <Link href="/how-it-works" className="rounded-full border border-white/15 px-6 py-3.5 text-sm font-semibold text-white transition hover:border-white/30 hover:bg-white/5">
            See How It Works
          </Link>
        </div>
        <p className="mt-3 text-sm text-[#6b7280]">No credit card required</p>

        <div className="mt-12">
          <HeroDemo />
        </div>

        <div className="mt-8 flex flex-wrap items-center justify-center gap-2">
          {FEATURE_PILLS.map((pill) => (
            <span key={pill} className="rounded-full border border-white/10 bg-white/[0.03] px-3.5 py-1.5 text-xs font-medium text-[#d4d4d8]">
              {pill}
            </span>
          ))}
        </div>
        {/* Outcome line — no time claim: rendering takes longer than
            "in 3 minutes", so the page never promises a time. */}
        <p className="mt-8 text-center text-base font-semibold text-white/85">
          Turn 1 hour of raw video into 15 ready-to-post viral shorts.
        </p>
      </section>

      {/* ---------- Clip marquee ---------- */}
      <section className="pb-20 pt-2" aria-label="Example clips">
        <ShowcaseSection />
      </section>

      {/* ---------- Three pillars ---------- */}
      <section className="mx-auto max-w-[1200px] px-4 py-24">
        <p className="text-center text-xs font-semibold uppercase tracking-[0.14em] text-[#9ca3af]">Three pillars</p>
        <h2 className="mx-auto mt-4 max-w-3xl text-center font-display text-4xl font-bold leading-[1.08] tracking-[-0.02em] text-white md:text-[56px]">
          Find it. Polish it. Ship it.
        </h2>
        <p className="mx-auto mt-5 max-w-2xl text-center text-lg leading-relaxed text-[#9ca3af]">
          Everything ShortSage does comes down to three things — done well.
        </p>

        <div className="mt-14 grid gap-5 md:grid-cols-3">
          {/* Pillar 1 — Prompt-to-Clip search over the real highlight list. */}
          <article className="rounded-[24px] border border-white/10 bg-[#101014] p-6 md:p-8">
            <div className="rounded-2xl border border-white/10 bg-black/40 p-4">
              <div className="flex items-center gap-2 rounded-full border border-white/10 bg-white/5 px-3.5 py-2.5">
                <Search size={15} className="shrink-0 text-[#9ca3af]" />
                <span className="min-w-0 flex-1 truncate text-sm text-white/85">{pillars[0].query}</span>
                <span className="shrink-0 rounded-full bg-[#c9f24b] px-2.5 py-1 text-[11px] font-bold text-black">Find it</span>
              </div>
              <div className="mt-3">
                {topClips.map((clip) => (
                  <div key={clip.range} className="flex items-center gap-3 border-b border-white/5 py-3 last:border-0 last:pb-1 first:pt-1">
                    <span className="w-24 shrink-0 font-mono text-xs text-[#9ca3af]">{clip.range}</span>
                    <span className="h-1.5 flex-1 overflow-hidden rounded-full bg-white/10">
                      <span className="block h-full rounded-full bg-[#c9f24b]" style={{ width: `${clip.score}%` }} />
                    </span>
                    <span className="shrink-0 rounded-full bg-[#c9f24b] px-2 py-0.5 text-[11px] font-bold text-black">SCORE {clip.score}</span>
                  </div>
                ))}
              </div>
            </div>
            <div className="mt-6 flex items-start gap-3">
              <Search className="mt-0.5 shrink-0 text-white" size={22} />
              <div>
                <h3 className="text-xl font-semibold text-white">{pillars[0].title}</h3>
                <p className="mt-1.5 leading-relaxed text-[#9ca3af]">{pillars[0].text}</p>
              </div>
            </div>
          </article>

          {/* Pillar 2 — studio polish: real captioned clip + polish chips. */}
          <article className="rounded-[24px] border border-white/10 bg-[#101014] p-6 md:p-8">
            <div className="relative overflow-hidden rounded-2xl border border-white/10">
              <img src="/landing/clip2.jpg" alt="Clip with burned-in captions" className="aspect-[9/16] max-h-[300px] w-full object-cover object-top" />
              <p className="absolute inset-x-4 bottom-4 rounded-lg bg-black/75 px-3 py-2 text-center text-sm font-semibold leading-snug text-white">
                On SWE-bench Verified, AI coding jumped from 60% to nearly 100% in one year.
              </p>
            </div>
            <div className="mt-4 flex flex-wrap gap-2">
              {pillars[1].chips!.map((chip) => (
                <span key={chip} className="rounded-full border border-white/10 bg-white/5 px-3 py-1 text-xs font-medium text-[#d4d4d8]">{chip}</span>
              ))}
            </div>
            <div className="mt-6 flex items-start gap-3">
              <Wand2 className="mt-0.5 shrink-0 text-white" size={22} />
              <div>
                <h3 className="text-xl font-semibold text-white">{pillars[1].title}</h3>
                <p className="mt-1.5 leading-relaxed text-[#9ca3af]">{pillars[1].text}</p>
              </div>
            </div>
          </article>

          {/* Pillar 3 — Live Watch + team workspaces mock. */}
          <article className="rounded-[24px] border border-white/10 bg-[#101014] p-6 md:p-8">
            <div className="rounded-2xl border border-white/10 bg-black/40 p-4">
              <div className="flex items-center gap-2">
                <span className="relative flex h-2.5 w-2.5">
                  <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-red-500 opacity-75" />
                  <span className="relative inline-flex h-2.5 w-2.5 rounded-full bg-red-500" />
                </span>
                <span className="text-xs font-bold uppercase tracking-[0.12em] text-white">Live Watch</span>
                <span className="ml-auto rounded-full bg-white/5 px-2 py-0.5 text-[11px] font-medium text-[#9ca3af]">YouTube · connected</span>
              </div>
              <div className="mt-4 flex items-center gap-3 rounded-xl border border-white/10 bg-white/[0.03] p-3">
                <img src="/landing/clip4.jpg" alt="New upload auto-clipped" className="h-14 w-10 shrink-0 rounded-md object-cover" />
                <div className="min-w-0">
                  <p className="truncate text-sm font-semibold text-white">New upload detected</p>
                  <p className="text-xs text-[#9ca3af]">3 Shorts auto-clipped · ready to review</p>
                </div>
                <span className="ml-auto shrink-0 rounded-full bg-[#c9f24b] px-2 py-0.5 text-[11px] font-bold text-black">3 clips</span>
              </div>
              <div className="mt-4 flex items-center justify-between gap-3">
                <div className="flex -space-x-2">
                  {['AK', 'PR', 'SK'].map((initials) => (
                    <span key={initials} className="flex h-7 w-7 items-center justify-center rounded-full border-2 border-[#101014] bg-white/10 text-[10px] font-bold text-white">{initials}</span>
                  ))}
                  <span className="flex h-7 w-7 items-center justify-center rounded-full border-2 border-[#101014] bg-[#c9f24b] text-[10px] font-bold text-black">+2</span>
                </div>
                <div className="flex items-center gap-1.5" aria-label="Brand kit colours">
                  {['#c9f24b', '#ffffff', '#7c3aed', '#ec4899'].map((color) => (
                    <span key={color} className="h-4 w-4 rounded-full border border-white/20" style={{ backgroundColor: color }} />
                  ))}
                  <span className="ml-1 text-xs text-[#9ca3af]">Brand kit</span>
                </div>
              </div>
            </div>
            <div className="mt-6 flex items-start gap-3">
              <Users className="mt-0.5 shrink-0 text-white" size={22} />
              <div>
                <h3 className="text-xl font-semibold text-white">{pillars[2].title}</h3>
                <p className="mt-1.5 leading-relaxed text-[#9ca3af]">{pillars[2].text}</p>
              </div>
            </div>
          </article>
        </div>
      </section>

      {/* ---------- How it works ---------- */}
      <section className="mx-auto max-w-[1200px] px-4 py-24">
        <p className="text-center text-xs font-semibold uppercase tracking-[0.14em] text-[#9ca3af]">How it works</p>
        <h2 className="mx-auto mt-4 max-w-3xl text-center font-display text-4xl font-bold leading-[1.08] tracking-[-0.02em] text-white md:text-[56px]">
          From long video to Shorts in four steps
        </h2>
        <div className="mt-14 grid gap-5 sm:grid-cols-2 lg:grid-cols-4">
          {steps.map((s, i) => (
            <div key={s.title} className="rounded-[24px] border border-white/10 bg-[#101014] p-6">
              <p className="font-display text-sm font-bold tracking-wide text-[#6b7280]">0{i + 1}</p>
              <s.icon className="mt-4 text-white" size={22} />
              <p className="mt-3 font-semibold text-white">{s.title}</p>
              <p className="mt-1.5 text-sm leading-relaxed text-[#9ca3af]">{s.text}</p>
            </div>
          ))}
        </div>
      </section>

      {/* ---------- Before / after (warm contrast band) ---------- */}
      <section className="bg-gradient-to-b from-[#2e2620] via-[#241d18] to-[#171310] py-24">
        <div className="mx-auto max-w-[1200px] px-4">
          <p className="text-center text-xs font-semibold uppercase tracking-[0.14em] text-white/50">Before / after</p>
          <h2 className="mx-auto mt-4 max-w-3xl text-center font-display text-4xl font-bold leading-[1.08] tracking-[-0.02em] text-white md:text-[56px]">
            One video in. A week of posts out.
          </h2>
          <div className="mt-14 grid gap-5 md:grid-cols-2">
            <div className="rounded-[24px] border border-white/10 bg-black/30 p-8 backdrop-blur">
              <p className="text-sm font-semibold uppercase tracking-[0.12em] text-white/50">Before</p>
              <p className="mt-3 text-lg leading-relaxed text-white/80">One 45-minute landscape video, sitting on your channel, reaching the same audience.</p>
              <div className="mt-6 overflow-hidden rounded-xl border border-white/10">
                <img src="/landing/long.jpg" alt="One long landscape video" className="aspect-video w-full object-cover opacity-70" />
              </div>
            </div>
            <div className="rounded-[24px] border border-[#c9f24b]/30 bg-black/30 p-8 backdrop-blur">
              <p className="text-sm font-semibold uppercase tracking-[0.12em] text-[#c9f24b]">After</p>
              <p className="mt-3 text-lg leading-relaxed text-white">Five vertical, captioned Shorts — each with its own hook, title and hashtags — ready for Shorts, Reels and TikTok.</p>
              <div className="mt-6 flex gap-2">
                {LANDING_CLIPS.map((clip) => (
                  <div key={clip.img} className="relative flex-1 overflow-hidden rounded-lg border border-white/10">
                    <img src={clip.img} alt={`Vertical short, ${clip.duration}`} className="aspect-[9/16] w-full object-cover" />
                    <span className="absolute bottom-1.5 left-1/2 -translate-x-1/2 whitespace-nowrap rounded-full bg-[#c9f24b] px-1.5 py-0.5 text-[10px] font-bold text-black">{clip.score}</span>
                  </div>
                ))}
              </div>
            </div>
          </div>
          <div className="mt-10 flex flex-wrap justify-center gap-3">
            <Link href="/pricing" className="rounded-full bg-white px-6 py-3 text-sm font-semibold text-black transition hover:bg-white/90">See pricing</Link>
            <Link href="/faq" className="rounded-full border border-white/20 px-6 py-3 text-sm font-semibold text-white transition hover:border-white/40 hover:bg-white/5">Read the FAQ</Link>
          </div>
        </div>
      </section>

      {/* ---------- Pricing ---------- */}
      <section className="mx-auto max-w-[1200px] px-4 py-24">
        <p className="text-center text-xs font-semibold uppercase tracking-[0.14em] text-[#9ca3af]">Pricing</p>
        <h2 className="mx-auto mt-4 max-w-3xl text-center font-display text-4xl font-bold leading-[1.08] tracking-[-0.02em] text-white md:text-[56px]">
          Simple pricing, generous minutes
        </h2>
        <p className="mx-auto mt-5 max-w-2xl text-center text-lg leading-relaxed text-[#9ca3af]">
          Start free. Upgrade when you need more minutes each week. Cancel anytime.
        </p>

        <div className="mt-14 grid gap-5 sm:grid-cols-2 lg:grid-cols-4">
          {tiers.map((tier) => (
            <article
              key={tier.name}
              className={`flex flex-col rounded-[24px] border p-6 ${
                tier.highlight ? 'border-[#c9f24b]/50 bg-[#101014] shadow-[0_0_40px_rgba(201,242,75,0.08)]' : 'border-white/10 bg-[#101014]'
              }`}
            >
              <div className="flex items-center justify-between">
                <h3 className="text-lg font-semibold text-white">{tier.name}</h3>
                {tier.highlight && (
                  <span className="rounded-full bg-[#c9f24b] px-2.5 py-0.5 text-[11px] font-bold text-black">Most popular</span>
                )}
              </div>
              <p className="mt-4 font-display text-4xl font-bold tracking-[-0.02em] text-white">
                {tier.price} <span className="text-base font-medium text-[#9ca3af]">{tier.per}</span>
              </p>
              <p className="mt-1 text-sm font-semibold text-[#c9f24b]">{tier.minutes}</p>
              <ul className="mt-5 flex-1 space-y-2.5">
                {tier.points.map((point) => (
                  <li key={point} className="flex items-start gap-2 text-sm leading-relaxed text-[#9ca3af]">
                    <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-[#c9f24b]" aria-hidden="true" />
                    {point}
                  </li>
                ))}
              </ul>
              <Link
                href={tier.href}
                className={`mt-6 rounded-full px-5 py-2.5 text-center text-sm font-semibold transition ${
                  tier.highlight ? 'bg-white text-black hover:bg-white/90' : 'border border-white/15 text-white hover:border-white/30 hover:bg-white/5'
                }`}
              >
                {tier.cta}
              </Link>
            </article>
          ))}
        </div>
        <p className="mt-8 text-center text-sm text-[#9ca3af]">
          Pay easily with UPI, Cards, or NetBanking. Unused weekly minutes refresh every 7 days.
        </p>
        <p className="mt-2 text-center text-sm text-[#6b7280]">
          Prices in ₹ for India. Yearly plans save more —{' '}
          <Link href="/pricing" className="font-medium text-white/85 underline decoration-white/30 underline-offset-4 hover:text-white">
            see full pricing
          </Link>
          .
        </p>
      </section>

      {/* ---------- Final CTA ---------- */}
      <section className="mx-auto max-w-[1200px] px-4 py-24 text-center">
        <h2 className="mx-auto max-w-3xl font-display text-4xl font-bold leading-[1.08] tracking-[-0.02em] text-white md:text-[56px]">
          Your next video is already a week of posts.
        </h2>
        <p className="mx-auto mt-5 max-w-xl text-lg text-[#9ca3af]">Upload it once. ShortSage finds the moments worth posting.</p>
        <div className="mt-8">
          <Link href="/register" className="inline-flex items-center gap-2 rounded-full bg-white px-7 py-3.5 text-base font-semibold text-black transition hover:bg-white/90">
            Start Creating Free <ArrowRight size={18} />
          </Link>
        </div>
      </section>
    </div>
  );
}
