import { pageMeta } from '@/lib/seo';
import SupportEmail from '@/components/SupportEmail';
export const runtime = 'edge'; // Cloudflare Pages (next-on-pages): all non-static routes must run on the Edge Runtime.
export const metadata = pageMeta({ title: 'Terms of Service | ShortSage', description: 'The terms for using ShortSage: your account, your content, connected accounts, plans, credits and acceptable use.', path: '/terms' });
export default function Terms() {
  return (<div className="mx-auto max-w-3xl px-4 py-6 "><h1 className="page-title">Terms of Service</h1>
  <p className="mt-2 text-sm text-[var(--ss-muted)]">Last updated: 27 November 2026</p>
  <p className="mt-4 text-[var(--ss-muted)]">By creating a ShortSage account you agree to these terms. If you do not agree, do not create an account or use the service. You can explore the public pages (home, features, pricing, and these policy pages) without an account, but everything else — uploading, transcribing, rendering, and publishing — needs a signed-in account.</p>

  <h2 className="mt-8 section-title">The service</h2>
  <p className="text-[var(--ss-muted)]">ShortSage turns long videos you upload into short vertical clips: it transcribes the audio, suggests highlights with AI, renders the clips, and — if you choose — uploads a clip to a social account you connected. Processing is queued and may take time depending on video length and queue load. We do not guarantee uninterrupted service.</p>

  <h2 className="mt-8 section-title">Your account</h2>
  <ul className="list-disc pl-5 text-[var(--ss-muted)]">
    <li>You must create an account to use the service. Keep your password safe and never share it or your reset code with anyone.</li>
    <li>Your password must be at least 8 characters with a capital letter, a small letter, a number and a special character — and no sequential numbers or letters (no 123, abc, 987), no repeated characters, and no common passwords. If you forget your password, use Forgot password: we email a 6-digit code that expires in 10 minutes, works once, and stops after 5 wrong attempts. A 4-digit recovery PIN can also be set up in Settings.</li>
    <li>You are responsible for everything done with your account.</li>
    <li>One account per device: when you register or log in, your device is linked to your account. A different account cannot register or log in from a device already linked to another verified account. If you change devices, request an unbind from your dashboard — an administrator approves it. Do not share your device or account to bypass this rule.</li>
    <li>You must be old enough to agree to these terms in your country (at least 13 years old in most places).</li>
  </ul>

  <h2 className="mt-8 section-title">Your content</h2>
  <ul className="list-disc pl-5 text-[var(--ss-muted)]">
    <li>You keep full ownership of every video you upload and every clip we generate from it. We never claim ownership of your content.</li>
    <li>You must own, or have the right to use, any video you upload. You are responsible for the content you create and publish.</li>
    <li>You give us a limited licence to do only what the service needs: store your videos, transcribe them, analyse them for highlights, render clips, and show them back to you. That licence ends when you delete the project or your account.</li>
    <li>We never make your videos public and never use them to train AI models.</li>
  </ul>

  <h2 className="mt-8 section-title">Connected social accounts</h2>
  <ul className="list-disc pl-5 text-[var(--ss-muted)]">
    <li>You may connect your own YouTube, Instagram, Facebook, or TikTok account so ShortSage can upload your clips from here. Each user connects only their own accounts.</li>
    <li>The connection is used only to upload the clips you choose, to the accounts you choose, when you press Publish. We never publish anything without you pressing that button for that clip.</li>
    <li>You are responsible for what you publish, and for following each platform&apos;s own rules (for example, copyright, community, and advertising rules). Once a clip is live on your account, that platform&apos;s rules apply to it.</li>
    <li>You can disconnect any account at any time from your dashboard. Disconnecting deletes the stored access token immediately.</li>
  </ul>

  <h2 className="mt-8 section-title">Plans and processing minutes</h2>
  <p className="text-[var(--ss-muted)]">Your plan gives you a set number of processing minutes each week (see Pricing). Weekly minutes reset at the start of your billing-anchored week — 7 days from your renewal date, never Monday — in your timezone. Unused minutes do not roll over. Processing minutes are deducted only for successful renders; failed renders are not charged, and minutes deducted in error are restored. Paid plans are billed through the payment provider shown at checkout, and prices are shown on the Pricing page. Plans and limits are configurable by the administrator and may change with notice. We apply fair-use limits to protect the service for everyone. These limits may change.</p>

  <h2 className="mt-8 section-title">Top-up minutes</h2>
  <p className="text-[var(--ss-muted)]">On a paid plan, you can buy extra processing minutes (top-ups) from your dashboard. Top-up minutes are used after your plan minutes, oldest expiry first. Top-up minutes expire 6 months after you buy them. You can use them any time within those 6 months — the 6-month clock runs from the purchase date, not from first use. Referral minutes expire 90 days after they are earned. All top-up, referral, promo and bonus minutes live together in one place called Extra minutes, on your dashboard under Usage &amp; Credits. A top-up is refundable only if none of the pack&apos;s minutes were used and you ask within 7 days of buying it; bonus minutes are never refundable. If your subscription ends, your Extra minutes stay valid until they expire, but you cannot buy new top-ups.</p>

  <h2 className="mt-8 section-title">Refer and Earn</h2>
  <p className="text-[var(--ss-muted)]">Each account has one referral code. You earn the advertised reward only when a person you invite creates an account with your code and then verifies their email. Rewards are limited to the number set by the administrator (default 10 referrals per account). No reward is paid for referring yourself, for the same device, for a disabled code, or for referrals beyond the limit. We may cancel rewards earned by abuse, fake accounts, or repeated sign-ups from the same device.</p>

  <h2 className="mt-8 section-title">Acceptable use</h2>
  <p className="text-[var(--ss-muted)]">Do not upload content that infringes copyright, is unlawful, or abuses the service — including attempts to bypass plan limits, access other users&apos; files, use automated tools to scrape the service, or create fake accounts to collect referral rewards. Accounts that abuse the service may be suspended or terminated, and their files may be deleted.</p>

  <h2 className="mt-8 section-title">Temporary login locks</h2>
  <p className="text-[var(--ss-muted)]">If you enter the wrong password too many times, your login is locked for a short time. The lock is always temporary — it is never permanent. It lifts on its own after a while, and resetting your password clears it straight away. A failed login is not a violation of these terms.</p>

  <h2 className="mt-8 section-title">Suspensions, bans and appeals</h2>
  <p className="text-[var(--ss-muted)]">We suspend or ban an account only for a real violation — for example confirmed referral abuse, payment fraud, or repeated copyright violations. Failed logins are never a violation and never cause a suspension or a ban. If your account is suspended or banned and you think it is a mistake, you can appeal: email support at <SupportEmail /> and tell us your account email and what happened. We review every appeal and reply by email.</p>

  <h2 className="mt-8 section-title">Availability and liability</h2>
  <p className="text-[var(--ss-muted)]">ShortSage is provided as-is, without warranties of any kind. We are not liable for indirect losses, lost profits, or content you publish to your own accounts. Our total liability for any claim is limited to the amount you paid us in the 12 months before the claim (or zero, if you paid nothing). Nothing in these terms limits liability that cannot be limited by law.</p>

  <h2 className="mt-8 section-title">Ending your account</h2>
  <p className="text-[var(--ss-muted)]">You can delete your account from Settings at any time. Deleting your account forfeits any remaining processing minutes — including Extra minutes — with no refund. We may suspend or terminate accounts that break these terms, with or without notice for serious abuse. Ending your account ends your access to the service; your files are deleted as described in the <a className="text-brand underline" href="/privacy">Privacy Policy</a>.</p>

  <h2 className="mt-8 section-title">Changes to these terms</h2>
  <p className="text-[var(--ss-muted)]">We may update these terms. If we do, we will update the date at the top of this page and, for important changes, tell you in the app. Continued use after a change means you accept the new terms. If you do not accept them, delete your account and stop using the service.</p>

  <h2 className="mt-8 section-title">Contact</h2>
  <p className="text-[var(--ss-muted)]">Questions about these terms: email support at <SupportEmail /> or use the <a className="text-brand underline" href="/contact">contact page</a>.</p></div>);
}
