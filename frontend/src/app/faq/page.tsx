import { pageMeta, jsonLd } from '@/lib/seo';
import { fetchSupportEmail } from '@/lib/api';
export const runtime = 'edge'; // Cloudflare Pages (next-on-pages): all non-static routes must run on the Edge Runtime.
export const metadata = pageMeta({ title: 'FAQ | ShortSage', description: 'How does AI clip selection work, what formats are supported, how long are videos stored, and how do credits work?', path: '/faq' });
export default async function Faq() {
  // Support email comes from the admin setting via the public
  // /api/support/contact endpoint — never hardcoded. When the backend
  // cannot be reached, the appeal answer falls back to the contact page.
  const supportEmail = await fetchSupportEmail();
  const appealAnswer = supportEmail
    ? `Email support at ${supportEmail} and tell us your account email and what happened. We review every appeal and reply by email.`
    : 'Use the contact page to tell us your account email and what happened. We review every appeal and reply by email.';
  const faqs = [
  { q: 'How does AI clip selection work?', a: 'Your video is transcribed with timestamps. ShortSage AI reads the transcript and ranks self-contained moments — strong hooks, advice, surprising facts and conclusions — with a reason and scores. You pick which clips to render.' },
  { q: 'What formats are supported?', a: 'MP4, MOV and WebM where supported. Output is always MP4 (H.264 video, AAC audio) at 1080×1920 for Shorts, Reels and TikTok.' },
  { q: 'How long are videos stored?', a: 'It depends on your plan: Free 7 days, Creator 30 days, Studio Pro 90 days, Business permanently (or your custom retention). Files are deleted automatically after that. Deleting a project deletes its files immediately.' },
  { q: 'How do processing minutes work?', a: 'Your plan gives you a set number of processing minutes each week. A 10-minute video uses 10 processing minutes. Unused minutes do not roll over — weekly minutes reset at the start of your billing-anchored week, 7 days from your renewal date, in your timezone. Minutes are charged once per video at analysis — re-renders cost no extra minutes. A failed render is never charged.' },
  { q: 'What are top-up minutes, and who can buy them?', a: 'Top-up minutes are extra processing minutes you buy when your plan minutes run out. They are available on paid plans only — Free users need to upgrade first. Buy them from Buy minutes on your dashboard. Top-up minutes expire 6 months after you buy them. You can use them any time within those 6 months.' },
  { q: 'What are referral minutes, and how do I earn them?', a: 'Referral minutes are the processing minutes you earn when a person you invite creates an account with your referral code and verifies their email. They appear in your Extra minutes and expire 90 days after they are earned.' },
  { q: 'Where do I see my top-up and referral minutes?', a: 'In one place: Extra minutes, on your dashboard under Usage & Credits. Top-up packs, referral rewards, promo minutes and bonus minutes from support all live together there, each with its remaining minutes and expiry date.' },
  { q: 'Which minutes are used first?', a: 'Your plan minutes are used first. When they run out, Extra minutes are used — oldest expiry first, so the minutes that expire soonest get used first.' },
  { q: 'Do unused minutes roll over? Are they refundable?', a: 'No. Weekly minutes reset at the start of your billing-anchored week — unused plan minutes do not roll over. Top-up minutes are refundable only if none of the pack’s minutes were used and you ask within 7 days of buying; once any of them are used, they are not refundable. Bonus and referral minutes are never refundable. If your subscription ends, your Extra minutes stay valid until they expire, but you cannot buy new top-ups. If you delete your account, any remaining minutes are lost with no refund.' },
  { q: 'What are fair-use limits?', a: 'We apply fair-use limits to protect the service for everyone. These limits may change. If one blocks you, the app tells you in plain words — see the Acceptable Use Policy.' },
  { q: 'Can I edit clips before rendering?', a: 'Yes. You can change start/end times, titles and subtitle style before rendering, and re-render after edits.' },
  { q: 'Which languages are supported?', a: 'The interface is available in English, Hindi and Telugu. Transcription and captions support every language, on every plan; translation depends on your plan.' },
  { q: 'Do you publish to YouTube or Instagram for me?', a: 'No. Version 1 does not auto-publish. You download the MP4 files and publish them yourself.' },
  { q: 'What happens if I enter the wrong password too many times?', a: 'Your login is locked for a short time. The lock is always temporary — it is never permanent. It lifts on its own after a while, and resetting your password clears it straight away.' },
  { q: 'Can I be banned for failed logins?', a: 'No. Failed logins are not a violation and never cause a suspension or a ban. Suspensions and bans are only for real violations, for example confirmed referral abuse, payment fraud, or repeated copyright violations.' },
  { q: 'How do I appeal a suspension or a ban?', a: appealAnswer },
];
const faqLd = { '@context': 'https://schema.org', '@type': 'FAQPage', mainEntity: faqs.map((f) => ({ '@type': 'Question', name: f.q, acceptedAnswer: { '@type': 'Answer', text: f.a } })) };
  return (<div className="mx-auto max-w-4xl px-4 py-6"><script type="application/ld+json" dangerouslySetInnerHTML={{ __html: jsonLd(faqLd) }} /><h1 className="page-title md:text-4xl">FAQ</h1><div className="mt-8 space-y-4">{faqs.map((f) => (<article key={f.q} className="surface p-6"><h2 className="section-title">{f.q}</h2><p className="mt-2 text-[var(--ss-muted)]">{f.a}</p></article>))}</div></div>);
}
