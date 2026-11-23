import { pageMeta } from '@/lib/seo';
export const metadata = pageMeta({ title: 'Terms of Service | ShortSage', description: 'The terms for using ShortSage: your account, your content, connected accounts, plans, credits and acceptable use.', path: '/terms' });
export default function Terms() {
  return (<div className="mx-auto max-w-3xl px-4 py-14 prose prose-invert"><h1 className="text-3xl font-bold">Terms of Service</h1>
  <p className="mt-2 text-sm text-gray-400">Last updated: 22 November 2026</p>
  <p className="mt-4 text-gray-300">By creating a ShortSage account you agree to these terms. If you do not agree, do not create an account or use the service. You can explore the public pages (home, features, pricing, and these policy pages) without an account, but everything else — uploading, transcribing, rendering, and publishing — needs a signed-in account.</p>

  <h2 className="mt-8 text-xl font-semibold">The service</h2>
  <p className="text-gray-300">ShortSage turns long videos you upload into short vertical clips: it transcribes the audio, suggests highlights with AI, renders the clips, and — if you choose — uploads a clip to a social account you connected. Processing is queued and may take time depending on video length and queue load. We do not guarantee uninterrupted service.</p>

  <h2 className="mt-8 text-xl font-semibold">Your account</h2>
  <ul className="list-disc pl-5 text-gray-300">
    <li>You must create an account to use the service. Keep your password safe and never share it or your reset code with anyone.</li>
    <li>Your password must be at least 8 characters with a capital letter, a small letter, a number and a special character — and no sequential numbers or letters (no 123, abc, 987), no repeated characters, and no common passwords. If you forget your password, use Forgot password: we email a 6-digit code that expires in 10 minutes, works once, and stops after 5 wrong attempts. A 4-digit recovery PIN can also be set up in Settings.</li>
    <li>You are responsible for everything done with your account.</li>
    <li>One account per device: when you register or log in, your device is linked to your account. A different account cannot register or log in from a device already linked to another verified account. If you change devices, request an unbind from your dashboard — an administrator approves it. Do not share your device or account to bypass this rule.</li>
    <li>You must be old enough to agree to these terms in your country (at least 13 years old in most places).</li>
  </ul>

  <h2 className="mt-8 text-xl font-semibold">Your content</h2>
  <ul className="list-disc pl-5 text-gray-300">
    <li>You keep full ownership of every video you upload and every clip we generate from it. We never claim ownership of your content.</li>
    <li>You must own, or have the right to use, any video you upload. You are responsible for the content you create and publish.</li>
    <li>You give us a limited licence to do only what the service needs: store your videos, transcribe them, analyse them for highlights, render clips, and show them back to you. That licence ends when you delete the project or your account.</li>
    <li>We never make your videos public and never use them to train AI models.</li>
  </ul>

  <h2 className="mt-8 text-xl font-semibold">Connected social accounts</h2>
  <ul className="list-disc pl-5 text-gray-300">
    <li>You may connect your own YouTube, Instagram, Facebook, or TikTok account so ShortSage can upload your clips from here. Each user connects only their own accounts.</li>
    <li>The connection is used only to upload the clips you choose, to the accounts you choose, when you press Publish. We never publish anything without you pressing that button for that clip.</li>
    <li>You are responsible for what you publish, and for following each platform&apos;s own rules (for example, copyright, community, and advertising rules). Once a clip is live on your account, that platform&apos;s rules apply to it.</li>
    <li>You can disconnect any account at any time from your dashboard. Disconnecting deletes the stored access token immediately.</li>
  </ul>

  <h2 className="mt-8 text-xl font-semibold">Plans and credits</h2>
  <p className="text-gray-300">Processing minutes, clip counts, storage and retention depend on your plan (see Pricing). Credits are deducted only for successful renders; failed renders are not charged, and credits deducted in error are restored. Paid plans are billed through the payment provider shown at checkout, and prices are shown on the Pricing page. Plans and limits are configurable by the administrator and may change with notice.</p>

  <h2 className="mt-8 text-xl font-semibold">Refer and Earn</h2>
  <p className="text-gray-300">Each account has one referral code. You earn the advertised reward only when a person you invite creates an account with your code and then verifies their email. Rewards are limited to the number set by the administrator (default 10 referrals per account). No reward is paid for referring yourself, for the same device, for a disabled code, or for referrals beyond the limit. We may cancel rewards earned by abuse, fake accounts, or repeated sign-ups from the same device.</p>

  <h2 className="mt-8 text-xl font-semibold">Acceptable use</h2>
  <p className="text-gray-300">Do not upload content that infringes copyright, is unlawful, or abuses the service — including attempts to bypass plan limits, access other users&apos; files, use automated tools to scrape the service, or create fake accounts to collect referral rewards. Accounts that abuse the service may be suspended or terminated, and their files may be deleted.</p>

  <h2 className="mt-8 text-xl font-semibold">Availability and liability</h2>
  <p className="text-gray-300">ShortSage is provided as-is, without warranties of any kind. We are not liable for indirect losses, lost profits, or content you publish to your own accounts. Our total liability for any claim is limited to the amount you paid us in the 12 months before the claim (or zero, if you paid nothing). Nothing in these terms limits liability that cannot be limited by law.</p>

  <h2 className="mt-8 text-xl font-semibold">Ending your account</h2>
  <p className="text-gray-300">You can delete your account from Settings at any time. We may suspend or terminate accounts that break these terms, with or without notice for serious abuse. Ending your account ends your access to the service; your files are deleted as described in the <a className="text-violet-300 underline" href="/privacy">Privacy Policy</a>.</p>

  <h2 className="mt-8 text-xl font-semibold">Changes to these terms</h2>
  <p className="text-gray-300">We may update these terms. If we do, we will update the date at the top of this page and, for important changes, tell you in the app. Continued use after a change means you accept the new terms. If you do not accept them, delete your account and stop using the service.</p>

  <h2 className="mt-8 text-xl font-semibold">Contact</h2>
  <p className="text-gray-300">Questions about these terms: use the <a className="text-violet-300 underline" href="/contact">contact page</a>.</p></div>);
}
