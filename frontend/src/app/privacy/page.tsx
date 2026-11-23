import { pageMeta } from '@/lib/seo';
export const metadata = pageMeta({ title: 'Privacy Policy | ShortSage', description: 'How ShortSage collects, uses, stores and deletes your videos, transcripts and account data. We never sell your data, and social accounts are connected only to upload your clips.', path: '/privacy' });
export default function Privacy() {
  return (<div className="mx-auto max-w-3xl px-4 py-14 prose prose-invert"><h1 className="text-3xl font-bold">Privacy Policy</h1>
  <p className="mt-2 text-sm text-gray-400">Last updated: 22 November 2026</p>
  <p className="mt-4 text-gray-300">ShortSage turns your long videos into short vertical clips. In plain words: <strong>we never sell your data, we never share it with advertisers or data brokers, we never use your videos to train AI, and your videos are never made public by us.</strong> Everything below explains exactly what we collect, why, and how you can delete it.</p>

  <h2 className="mt-8 text-xl font-semibold">What we collect</h2>
  <ul className="list-disc pl-5 text-gray-300">
    <li><strong>Account details:</strong> your name, email address, password (stored only as a one-way hash — we cannot read it), plan, and country (set once, to show prices in your currency).</li>
    <li><strong>Your videos and clips:</strong> the videos you upload, the clips we generate from them, and the transcripts and highlight data derived from them.</li>
    <li><strong>Usage:</strong> processing minutes used, clips created, and which features you use — only to enforce your plan limits and to show you your own progress.</li>
    <li><strong>Device identifier:</strong> a random device id stored in your browser (a UUID created on first visit) plus a short hash of your browser&apos;s user-agent string, used only for the one-account-per-device rule. We do not use browser fingerprinting beyond this, and we do not block accounts by IP address alone.</li>
    <li><strong>Referrals:</strong> if you use or share a referral code, we store the code, the referrer, the invited email, and whether the reward was paid. Other users see only a masked version of referred emails (for example a***@example.com).</li>
    <li><strong>Connected social accounts:</strong> only if you choose to connect one — the account name and the access token that lets us upload on your behalf. Tokens are stored server-side and are never shown to anyone, including you, after they are saved. See the next section.</li>
    <li><strong>Payments:</strong> payment records are held by the payment gateway. We do not store your card numbers.</li>
  </ul>

  <h2 className="mt-8 text-xl font-semibold">What we never do with your data</h2>
  <ul className="list-disc pl-5 text-gray-300">
    <li>We never sell your personal data, your videos, your transcripts, or your clips — to anyone, for any price.</li>
    <li>We never share your data with advertisers, data brokers, or any third party for marketing.</li>
    <li>We never use your videos or transcripts to train AI models.</li>
    <li>We never make your videos or clips public. Only you can see them, until you choose to publish a clip yourself.</li>
    <li>We never read your private messages, followers, feed, or any other part of a connected social account (see below).</li>
  </ul>

  <h2 className="mt-8 text-xl font-semibold">Connected social accounts — why we ask, and what we do with them</h2>
  <p className="text-gray-300">ShortSage can upload your clips straight to your own YouTube, Instagram, Facebook, or TikTok account — like OpusClip does. To do that, we ask you to connect the account. That connection is used <strong>only to upload the clips you choose, from here</strong>. Nothing else.</p>
  <ul className="list-disc pl-5 text-gray-300">
    <li><strong>Only for uploads:</strong> the connection is used for one purpose — sending a clip you picked to the account you picked, when you press Publish. We never post anything on your behalf without you pressing that button for that clip.</li>
    <li><strong>Only what the upload needs:</strong> we access only your account identity and the upload permission. We do not read your messages, comments, followers, feed, watch history, or any other data from that account.</li>
    <li><strong>Your accounts, your choice:</strong> each user connects their own accounts. Nobody else&apos;s clips can be published to your accounts, and your clips can never be published to someone else&apos;s accounts.</li>
    <li><strong>Disconnect any time:</strong> you can disconnect an account from your dashboard at any moment. Disconnecting deletes the stored access token immediately, and ShortSage can no longer upload to that account.</li>
    <li><strong>You are responsible for what you publish:</strong> once a clip is live on your YouTube, Instagram, Facebook, or TikTok account, that platform&apos;s own rules apply to it. Delete or change it there if you change your mind.</li>
  </ul>

  <h2 className="mt-8 text-xl font-semibold">How your content is processed</h2>
  <p className="text-gray-300">Transcription runs on our own servers. To pick highlights, your transcript (text with timestamps — not the video file) is sent to the configured AI service. The AI service uses it only to return highlight suggestions for that video. API keys are held server-side only and are never exposed in your browser. If the AI service is busy, highlights are picked by a simple on-device rule instead, and the app tells you so — rule picks are never presented as AI picks.</p>

  <h2 className="mt-8 text-xl font-semibold">Who else sees your data</h2>
  <ul className="list-disc pl-5 text-gray-300">
    <li>The AI service above, for highlight analysis (transcript text only).</li>
    <li>The payment gateway, when you pay (payment details only).</li>
    <li>The social platform you connected, when you press Publish (only the clip you chose).</li>
    <li>Nobody else. We do not share data with advertisers, analytics companies, or data brokers.</li>
  </ul>

  <h2 className="mt-8 text-xl font-semibold">Cookies and local storage</h2>
  <p className="text-gray-300">We use a small number of cookies and browser storage entries to keep you signed in, remember your language, store your device id, and remember that you agreed to these terms. We do not use advertising cookies or third-party ad trackers. Full details are in our <a className="text-violet-300 underline" href="/cookies">Cookie Policy</a>.</p>

  <h2 className="mt-8 text-xl font-semibold">How long videos are stored</h2>
  <p className="text-gray-300">Retention depends on your plan: Starter keeps files for 7 days; Creator up to 30 days; Studio Pro up to 90 days or permanently (your choice, where the plan allows it); Enterprise keeps files permanently. Files are deleted automatically after that period. Deleting a project deletes its files immediately.</p>

  <h2 className="mt-8 text-xl font-semibold">Your rights</h2>
  <p className="text-gray-300">You can download your clips at any time, disconnect any social account, and ask an administrator to unbind your device if you change devices. You can request account deletion from Settings — deletion schedules removal of your profile, projects, source files, generated clips and transcripts within 7 days. Backups may retain copies for a limited period after that; we do not promise instant deletion from backups.</p>

  <h2 className="mt-8 text-xl font-semibold">Security</h2>
  <p className="text-gray-300">Passwords are stored only as one-way hashes. Access tokens for connected accounts are stored server-side and never exposed in the browser. Sign-in and upload endpoints are rate-limited, and suspicious bursts can trigger a temporary lockdown that pauses changes without losing your work. No system is perfect — if you think your account has been misused, tell us through the <a className="text-violet-300 underline" href="/contact">contact page</a> and change your password.</p>

  <h2 className="mt-8 text-xl font-semibold">Children</h2>
  <p className="text-gray-300">ShortSage is for people who are old enough to agree to these terms in their own country (at least 13 years old in most places). We do not knowingly collect data from younger children.</p>

  <h2 className="mt-8 text-xl font-semibold">Changes to this policy</h2>
  <p className="text-gray-300">If we change this policy, we will update the date at the top of this page and, for important changes, tell you in the app. Continued use after a change means you accept the new policy.</p>

  <h2 className="mt-8 text-xl font-semibold">Contact</h2>
  <p className="text-gray-300">Questions about this policy: use the <a className="text-violet-300 underline" href="/contact">contact page</a>.</p></div>);
}
