import Link from 'next/link';
import { pageMeta } from '@/lib/seo';
export const metadata = pageMeta({ title: 'How ShortSage Works | Long Video to Shorts in Minutes', description: 'Upload, AI analyses, pick clips, render vertical captioned Shorts and download. No editing skills needed.', path: '/how-it-works' });
const steps = [
  { n: '1', t: 'Upload your long video', d: 'MP4, MOV or WebM. File size and duration limits depend on your plan. Uploads are private and validated before processing.' },
  { n: '2', t: 'AI transcribes & analyses', d: 'Audio is transcribed with timestamps, the language is detected, and ShortSage AI reads the transcript to rank interesting, self-contained moments.' },
  { n: '3', t: 'Pick and edit clips', d: 'See each recommended clip with its transcript, scores and reason. Select, deselect, trim times or rename titles.' },
  { n: '4', t: 'Render vertical Shorts', d: 'FFmpeg cuts and crops each clip to 1080×1920, burns in captions, and validates the MP4 before it is marked complete.' },
  { n: '5', t: 'Preview & download', d: 'Preview each clip, download MP4 and SRT files, and copy titles and hashtags. Credits are charged only for successful renders.' },
];
export default function HowItWorks() {
  return (<div className="mx-auto max-w-4xl px-4 py-6"><h1 className="page-title md:text-4xl">How ShortSage Works</h1><p className="mt-3 text-[var(--ss-muted)]">Long video to Shorts in minutes — no editing skills needed.</p><ol className="mt-8 space-y-4">{steps.map((s) => (<li key={s.n} className="surface flex gap-4 p-6"><span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-[var(--ss-ember)] font-bold text-[#fff]">{s.n}</span><div><h2 className="section-title">{s.t}</h2><p className="mt-1 text-[var(--ss-muted)]">{s.d}</p></div></li>))}</ol><Link href="/register" className="btn-brand mt-8">Start Creating Free</Link></div>);
}
