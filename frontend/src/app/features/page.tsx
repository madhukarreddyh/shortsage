import { pageMeta } from '@/lib/seo';
import { Captions, Crop, Languages, Hash, Scissors, ShieldCheck, Wand2, Zap } from 'lucide-react';
export const metadata = pageMeta({ title: 'AI Video Repurposing Features | ShortSage', description: 'AI highlight detection, vertical 9:16 rendering, auto captions in English, Hindi and Telugu, and ready-to-publish titles and hashtags.', path: '/features', keywords: ['AI highlight detection', 'vertical video rendering', 'auto captions', 'shorts maker features'] });
const items = [
  { icon: Wand2, t: 'AI highlight detection', d: 'Transcript analysis finds hooks, advice, surprising facts and conclusions, with a reason and scores for every clip.' },
  { icon: Crop, t: 'Vertical 9:16 rendering', d: 'Centre crop, blurred background and fit modes. Real FFmpeg output at 1080×1920, H.264 MP4.' },
  { icon: Captions, t: 'Burned-in captions', d: 'Captions rendered into the video, plus an SRT download. Style, size, colour and position are configurable.' },
  { icon: Languages, t: 'English, Hindi & Telugu', d: 'Transcription and captions in EN/HI/TE, with translation where your plan includes it.' },
  { icon: Hash, t: 'Titles & hashtags', d: 'AI drafts titles, descriptions and hashtags per clip. Regenerate or copy in one tap.' },
  { icon: Scissors, t: 'Clip editor', d: 'Edit start/end times and titles before rendering. No manual timestamps needed for the automatic flow.' },
  { icon: Zap, t: 'Fast, CPU-based queue', d: 'Background jobs with real stage progress — no fake progress bars. Concurrency is limited so costs stay low.' },
  { icon: ShieldCheck, t: 'Private by default', d: 'Private storage, signed download URLs, and automatic deletion after your plan retention period.' },
];
export default function Features() {
  return (<div className="mx-auto max-w-6xl px-4 py-14"><h1 className="text-3xl font-bold md:text-4xl">AI Video Repurposing Features</h1><p className="mt-3 max-w-2xl text-gray-400">Everything in the pipeline is real: transcription, AI selection, FFmpeg rendering and validated MP4 output.</p><div className="mt-8 grid gap-4 md:grid-cols-2">{items.map((i) => (<article key={i.t} className="card p-6"><i.icon className="text-violet-400" /><h2 className="mt-3 text-lg font-semibold">{i.t}</h2><p className="mt-1 text-gray-400">{i.d}</p></article>))}</div></div>);
}
