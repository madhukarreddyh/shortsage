import { pageMeta, jsonLd } from '@/lib/seo';
export const metadata = pageMeta({ title: 'FAQ | ShortSage', description: 'How does AI clip selection work, what formats are supported, how long are videos stored, and how do credits work?', path: '/faq' });
const faqs = [
  { q: 'How does AI clip selection work?', a: 'Your video is transcribed with timestamps. ShortSage AI reads the transcript and ranks self-contained moments — strong hooks, advice, surprising facts and conclusions — with a reason and scores. You pick which clips to render.' },
  { q: 'What formats are supported?', a: 'MP4, MOV and WebM where supported. Output is always MP4 (H.264 video, AAC audio) at 1080×1920 for Shorts, Reels and TikTok.' },
  { q: 'How long are videos stored?', a: 'It depends on your plan: Starter 7 days, Creator 30 days, Studio Pro 90 days, Enterprise 180 days. Files are deleted automatically after that. Deleting a project deletes its files immediately.' },
  { q: 'How do credits work?', a: 'Transcription is 1 credit per source minute, AI analysis 5 credits per video, rendering 2 credits per clip-minute. A failed render costs 0 credits.' },
  { q: 'Can I edit clips before rendering?', a: 'Yes. You can change start/end times, titles and subtitle style before rendering, and re-render after edits.' },
  { q: 'Which languages are supported?', a: 'The interface is available in English, Hindi and Telugu. Transcription and captions support English, Hindi and Telugu; translation depends on your plan.' },
  { q: 'Do you publish to YouTube or Instagram for me?', a: 'No. Version 1 does not auto-publish. You download the MP4 files and publish them yourself.' },
];
const faqLd = { '@context': 'https://schema.org', '@type': 'FAQPage', mainEntity: faqs.map((f) => ({ '@type': 'Question', name: f.q, acceptedAnswer: { '@type': 'Answer', text: f.a } })) };
export default function Faq() {
  return (<div className="mx-auto max-w-4xl px-4 py-14"><script type="application/ld+json" dangerouslySetInnerHTML={{ __html: jsonLd(faqLd) }} /><h1 className="text-3xl font-bold md:text-4xl">FAQ</h1><div className="mt-8 space-y-4">{faqs.map((f) => (<article key={f.q} className="card p-6"><h2 className="text-lg font-semibold">{f.q}</h2><p className="mt-2 text-gray-400">{f.a}</p></article>))}</div></div>);
}
