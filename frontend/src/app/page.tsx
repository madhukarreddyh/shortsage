import Link from 'next/link';
import { ArrowRight, Captions, Crop, Play, Sparkles, Upload, Wand2 } from 'lucide-react';
import { pageMeta, jsonLd } from '@/lib/seo';

export const metadata = pageMeta({
  title: 'Turn Long Videos Into Viral Shorts | ShortSage',
  description: 'Let AI find your best moments, create vertical clips, add captions, and prepare your content for Shorts, Reels and TikTok in minutes.',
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

const features = [
  { icon: Sparkles, title: 'AI highlight detection', text: 'AI reads your transcript and finds hooks, surprising facts, advice and strong conclusions — not just timestamps.' },
  { icon: Crop, title: 'Vertical 9:16 rendering', text: 'Real FFmpeg rendering to 1080×1920 for Shorts, Reels and TikTok. Centre crop, blurred background or fit mode.' },
  { icon: Captions, title: 'Auto captions in EN / HI / TE', text: 'Captions in English, Hindi and Telugu, burned into the video, with an SRT download.' },
  { icon: Wand2, title: 'Titles, captions & hashtags', text: 'AI drafts a title, description and hashtags for every clip. Copy, edit, regenerate.' },
];

const steps = [
  { icon: Upload, title: '1. Upload', text: 'Drop in an MP4, MOV or WebM video up to your plan limit.' },
  { icon: Sparkles, title: '2. AI analyses', text: 'Transcription, then AI highlight selection with scores and reasons.' },
  { icon: Play, title: '3. Pick clips', text: 'Review recommended clips, edit start/end times and titles.' },
  { icon: ArrowRight, title: '4. Render & download', text: 'Real vertical MP4 files with captions — preview, then download.' },
];

export default function Home() {
  return (
    <div>
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: jsonLd(orgLd) }} />
      <section className="mx-auto max-w-6xl px-4 py-16 text-center md:py-24">
        <img src="/logo-lockup.png" alt="ShortSage" width={128} height={128} className="mx-auto w-32" />
        <p className="animate-fade-up mx-auto mt-8 inline-block rounded-full border border-violet-500/40 bg-violet-500/10 px-4 py-1 text-sm text-violet-300">AI video repurposing studio</p>
        <h1 className="animate-fade-up-2 mx-auto mt-6 max-w-3xl text-4xl font-extrabold leading-tight md:text-6xl">Turn Long Videos Into Viral Shorts</h1>
        <p className="mx-auto mt-5 max-w-2xl text-lg text-gray-300">Let AI find your best moments, create vertical clips, add captions, and prepare your content for social media in minutes.</p>
        <div className="mt-8 flex flex-wrap justify-center gap-3">
          <Link href="/register" className="btn-primary">Start Creating Free <ArrowRight size={18} /></Link>
          <Link href="/how-it-works" className="btn-ghost">See How It Works</Link>
        </div>
        <div className="card animate-floaty mx-auto mt-12 max-w-3xl p-5 text-left">
          <p className="text-sm font-semibold text-gray-300">Upload workflow</p>
          <div className="mt-4 grid gap-3 text-sm md:grid-cols-4">
            {steps.map((s) => (
              <div key={s.title} className="rounded-xl bg-[#0b0b12] p-3"><s.icon className="text-violet-400" size={20} /><p className="mt-2 font-semibold">{s.title}</p><p className="text-gray-400">{s.text}</p></div>
            ))}
          </div>
          <p className="mt-4 text-xs text-gray-500">Supported: YouTube Shorts · Instagram Reels · TikTok — 1080×1920, H.264 MP4 with captions.</p>
        </div>
      </section>

      <section className="mx-auto max-w-6xl px-4 py-10">
        <h2 className="text-2xl font-bold md:text-3xl">Everything you need to repurpose video</h2>
        <div className="mt-6 grid gap-4 md:grid-cols-2">
          {features.map((f) => (
            <article key={f.title} className="card p-6"><f.icon className="text-violet-400" /><h3 className="mt-3 text-lg font-semibold">{f.title}</h3><p className="mt-1 text-gray-400">{f.text}</p></article>
          ))}
        </div>
      </section>

      <section className="mx-auto max-w-6xl px-4 py-10">
        <h2 className="text-2xl font-bold md:text-3xl">Before / after</h2>
        <div className="mt-6 grid gap-4 md:grid-cols-2">
          <div className="card p-6"><p className="font-semibold">Before</p><p className="mt-2 text-gray-400">One 45-minute landscape video, sitting on your channel, reaching the same audience.</p></div>
          <div className="card p-6"><p className="font-semibold">After</p><p className="mt-2 text-gray-400">Five vertical, captioned Shorts — each with its own hook, title and hashtags — ready for Shorts, Reels and TikTok.</p></div>
        </div>
        <div className="mt-6 flex flex-wrap gap-3">
          <Link href="/pricing" className="btn-primary">See pricing</Link>
          <Link href="/faq" className="btn-ghost">Read the FAQ</Link>
        </div>
      </section>
    </div>
  );
}
