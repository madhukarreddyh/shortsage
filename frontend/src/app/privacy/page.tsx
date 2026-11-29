import { pageMeta } from '@/lib/seo';
import { fetchPlans } from '@/lib/api';
import { retentionLabel } from '@/lib/api';
import SupportEmail from '@/components/SupportEmail';
export const runtime = 'edge'; // Cloudflare Pages (next-on-pages): all non-static routes must run on the Edge Runtime.
export const metadata = pageMeta({ title: 'Privacy Policy | ShortSage', description: 'How ShortSage collects, uses, stores and deletes your videos, transcripts and account data. We never sell your data, and social accounts are connected only to upload your clips.', path: '/privacy' });
export default async function Privacy() {
  // Retention is read from the plans store (the same source the
  // pricing page reads), never hardcoded — an admin retention change
  // updates this line. Falls back to the current values if the API
  // is unreachable.
  let retentionLine = 'Free keeps files for 7 days; Creator up to 30 days; Studio Pro up to 90 days or permanently (your choice, where the plan allows it); Business keeps files permanently.';
  try {
    const plans = await fetchPlans();
    if (plans.length > 0) {
      retentionLine = plans.map((p) => {
        if (p.pricing_mode === 'contact') return `${p.name} keeps files permanently`;
        if (p.retention_days === null) return `${p.name} keeps files permanently`;
        const perm = (p.retention_options ?? []).includes(null) ? ' or permanently (your choice, where the plan allows it)' : '';
        return `${p.name} keeps files for up to ${retentionLabel(p.retention_days)}${perm}`;
      }).join('; ') + '.';
    }
  } catch {
    /* keep the fallback line above */
  }
  return (<div className="mx-auto max-w-3xl px-4 py-6 "><h1 className="page-title">Privacy Policy</h1>
  <p className="mt-2 text-sm text-[var(--ss-muted)]">Last updated: 29 November 2026</p>
  <p className="mt-4 text-[var(--ss-muted)]">ShortSage turns your long videos into short vertical clips. In plain words: <strong>we never sell your data, we never share it with advertisers or data brokers, we never use your videos to train AI, and — except for the home-page showcase described below — your videos are never made public by us.</strong> Everything below explains exactly what we collect, why, and how you can delete it.</p>

  <h2 className="mt-8 section-title">What we collect</h2>
  <ul className="list-disc pl-5 text-[var(--ss-muted)]">
    <li><strong>Account details:</strong> your name, email address, password (stored only as a one-way hash — we cannot read it), plan, and country (set once, to show prices in your currency).</li>
    <li><strong>Your videos and clips:</strong> the videos you upload, the clips we generate from them, and the transcripts and highlight data derived from them.</li>
    <li><strong>Usage:</strong> processing minutes used, clips created, and which features you use — only to enforce your plan limits and to show you your own progress.</li>
    <li><strong>Device identifier:</strong> a random device id stored in your browser (a UUID created on first visit) plus a short hash of your browser&apos;s user-agent string, used only for the one-account-per-device rule. We do not block accounts by IP address alone.</li>
    <li><strong>Device fingerprint (a hash, not raw device details):</strong> when you sign up or log in, your browser combines stable browser signals (such as browser version, screen size, time zone, language, and graphics settings) into a single one-way hash (SHA-256) on your device. Only that hash is sent to us — the raw details never leave your browser. We use the hash only for security and fraud prevention, to enforce the one-account-per-device rule. If fingerprinting fails in your browser, sign-up and log-in still work without it.</li>
    <li><strong>Phone number (only if phone verification is turned on):</strong> if we ask you to verify a phone number at signup, we send a one-time code to that number by SMS and store the verified number with your account. The code itself is never stored. Phone verification is off by default and is only used to confirm the number is yours.</li>
    <li><strong>Referrals:</strong> if you use or share a referral code, we store the code, the referrer, the invited email, and whether the reward was paid. Other users see only a masked version of referred emails (for example a***@example.com).</li>
    <li><strong>Connected social accounts:</strong> only if you choose to connect one — the account name and the access token that lets us upload on your behalf. Tokens are stored server-side and are never shown to anyone, including you, after they are saved. See the next section.</li>
    <li><strong>Payments:</strong> payment records are held by the payment gateway. We do not store your card numbers.</li>
  </ul>

  <h2 className="mt-8 section-title">What we never do with your data</h2>
  <ul className="list-disc pl-5 text-[var(--ss-muted)]">
    <li>We never sell your personal data, your videos, your transcripts, or your clips — to anyone, for any price.</li>
    <li>We never share your data with advertisers, data brokers, or any third party for marketing.</li>
    <li>We never use your videos or transcripts to train AI models.</li>
    <li>We never make your videos or clips public — except for the home-page showcase below, which shows only your best clips on our own home page. Otherwise only you can see them, until you choose to publish a clip yourself.</li>
    <li>We never read your private messages, followers, feed, or any other part of a connected social account (see below).</li>
  </ul>

  <h2 className="mt-8 section-title">Home page showcase</h2>
  <p className="text-[var(--ss-muted)]">Your best clips — the ones with the highest virality scores — may be shown on the ShortSage home page, in the weekly showcase of top moments. The set changes automatically every week, and a clip is not shown two weeks in a row while there are fresh clips to show. This is part of the agreement you accept when you create your account.</p>
  <ul className="list-disc pl-5 text-[var(--ss-muted)]">
    <li>Only clips are shown — never your full videos, never your account details, and never your email address.</li>
    <li>We do not sell your clips to anyone, for any price.</li>
    <li>We do not use your clips to train AI models.</li>
    <li>We do not publish your clips to YouTube, Instagram, Facebook, TikTok, or anywhere else — only you can publish, from your own dashboard.</li>
    <li>If you delete a project, its clips leave future weekly showcases. If you delete your account, your clips leave the showcase entirely.</li>
  </ul>

  <h2 className="mt-8 section-title">Connected social accounts — why we ask, and what we do with them</h2>
  <p className="text-[var(--ss-muted)]">ShortSage can upload your clips straight to your own YouTube, Instagram, Facebook, or TikTok account — like OpusClip does. To do that, we ask you to connect the account. That connection is used <strong>only to upload the clips you choose, from here</strong>. Nothing else.</p>
  <ul className="list-disc pl-5 text-[var(--ss-muted)]">
    <li><strong>Only for uploads:</strong> the connection is used for one purpose — sending a clip you picked to the account you picked, when you press Publish. We never post anything on your behalf without you pressing that button for that clip.</li>
    <li><strong>Only what the upload needs:</strong> we access only your account identity and the upload permission. We do not read your messages, comments, followers, feed, watch history, or any other data from that account.</li>
    <li><strong>Your accounts, your choice:</strong> each user connects their own accounts. Nobody else&apos;s clips can be published to your accounts, and your clips can never be published to someone else&apos;s accounts.</li>
    <li><strong>Disconnect any time:</strong> you can disconnect an account from your dashboard at any moment. Disconnecting deletes the stored access token immediately, and ShortSage can no longer upload to that account.</li>
    <li><strong>You are responsible for what you publish:</strong> once a clip is live on your YouTube, Instagram, Facebook, or TikTok account, that platform&apos;s own rules apply to it. Delete or change it there if you change your mind.</li>
  </ul>

  <h2 className="mt-8 section-title">How your content is processed</h2>
  <p className="text-[var(--ss-muted)]">Transcription runs on our own servers. To pick highlights, your transcript (text with timestamps — not the video file) is sent to the configured AI service. The AI service uses it only to return highlight suggestions for that video. API keys are held server-side only and are never exposed in your browser. If the AI service is busy, highlights are picked by a simple on-device rule instead, and the app tells you so — rule picks are never presented as AI picks.</p>

  <h2 className="mt-8 section-title">Who else sees your data</h2>
  <ul className="list-disc pl-5 text-[var(--ss-muted)]">
    <li>The AI service above, for highlight analysis (transcript text only).</li>
    <li>The payment gateway, when you pay (payment details only).</li>
    <li>The social platform you connected, when you press Publish (only the clip you chose).</li>
    <li>Nobody else. We do not share data with advertisers, analytics companies, or data brokers.</li>
  </ul>

  <h2 className="mt-8 section-title">Cookies and local storage</h2>
  <p className="text-[var(--ss-muted)]">We use a small number of cookies and browser storage entries to keep you signed in, remember your language, store your device id, and remember that you agreed to these terms. We do not use advertising cookies or third-party ad trackers. Full details are in our <a className="text-brand underline" href="/cookies">Cookie Policy</a>.</p>

  <h2 className="mt-8 section-title">How long videos are stored</h2>
  <p className="text-[var(--ss-muted)]">Retention depends on your plan: {retentionLine} Files are deleted automatically after that period. Deleting a project deletes its files immediately.</p>

  <h2 className="mt-8 section-title">Your rights</h2>
  <p className="text-[var(--ss-muted)]">You can download your clips at any time, disconnect any social account, and ask an administrator to unbind your device if you change devices. You can request account deletion from Settings — deletion schedules removal of your profile, projects, source files, generated clips and transcripts within 7 days. Backups may retain copies for a limited period after that; we do not promise instant deletion from backups.</p>

  <h2 className="mt-8 section-title">Security</h2>
  <p className="text-[var(--ss-muted)]">Passwords are stored only as one-way hashes. Access tokens for connected accounts are stored server-side and never exposed in the browser. Sign-in and upload endpoints are rate-limited, and suspicious bursts can trigger a temporary block. If you enter the wrong password too many times in a row, your login is locked for a short time only. The lock is always temporary — it is never permanent. It lifts on its own after a while, and resetting your password clears it straight away. A failed login is not a violation and never leads to a suspension or a ban. No system is perfect — if you think your account has been misused, tell us through the <a className="text-brand underline" href="/contact">contact page</a> and change your password.</p>

  <h2 className="mt-8 section-title">Suspensions, bans and appeals</h2>
  <p className="text-[var(--ss-muted)]">We suspend or ban an account only for a real violation — for example confirmed referral abuse, payment fraud, or repeated copyright violations. Failed logins are never a violation and never cause a suspension or a ban. If your account is suspended or banned and you think it is a mistake, you can appeal: email support at <SupportEmail /> and tell us your account email and what happened. We review every appeal and reply by email.</p>

  <h2 className="mt-8 section-title">Children</h2>
  <p className="text-[var(--ss-muted)]">ShortSage is for people who are old enough to agree to these terms in their own country (at least 13 years old in most places). We do not knowingly collect data from younger children.</p>

  <h2 className="mt-8 section-title">Changes to this policy</h2>
  <p className="text-[var(--ss-muted)]">If we change this policy, we will update the date at the top of this page and, for important changes, tell you in the app. Continued use after a change means you accept the new policy.</p>

  <h2 className="mt-8 section-title">Contact</h2>
  <p className="text-[var(--ss-muted)]">Questions about this policy: email support at <SupportEmail /> or use the <a className="text-brand underline" href="/contact">contact page</a>.</p></div>);
}
