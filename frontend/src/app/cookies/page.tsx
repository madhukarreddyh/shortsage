import { pageMeta } from '@/lib/seo';
export const metadata = pageMeta({ title: 'Cookie Policy | ShortSage', description: 'What cookies and browser storage ShortSage uses, why, and how to clear them. No advertising cookies, no third-party ad trackers.', path: '/cookies' });
export default function Cookies() {
  return (<div className="mx-auto max-w-3xl px-4 py-14 prose prose-invert"><h1 className="text-3xl font-bold">Cookie Policy</h1>
  <p className="mt-2 text-sm text-gray-400">Last updated: 22 November 2026</p>
  <p className="mt-4 text-gray-300">ShortSage uses a small number of cookies and browser storage entries to make the app work. <strong>We do not use advertising cookies, and we do not use third-party ad trackers.</strong> This page lists everything we store in your browser and why.</p>

  <h2 className="mt-8 text-xl font-semibold">What we store in your browser</h2>
  <ul className="list-disc pl-5 text-gray-300">
    <li><strong>Sign-in session</strong> — keeps you signed in while you use the app. Cleared when you sign out or close the tab, depending on your browser.</li>
    <li><strong>Admin session</strong> — keeps an administrator signed in to the admin panel, in that browser tab only. Closing the tab signs the admin out.</li>
    <li><strong>Language preference</strong> — remembers the language you chose for the interface.</li>
    <li><strong>Device id</strong> — a random id created on your first visit, used only for the one-account-per-device rule. It does not identify you by name, and it is not shared with anyone.</li>
    <li><strong>Terms agreement record</strong> — remembers that you agreed to the Terms of Service and Privacy Policy when you registered, so we do not ask you again.</li>
  </ul>

  <h2 className="mt-8 text-xl font-semibold">What we do not use</h2>
  <ul className="list-disc pl-5 text-gray-300">
    <li>No advertising cookies and no third-party trackers for ads.</li>
    <li>No cross-site tracking for marketing. We do not sell or share your browsing data.</li>
    <li>The AI service and the payment gateway only receive data when you use those features (a transcript for highlight analysis, or payment details at checkout). They do not set cookies in your browser for ShortSage.</li>
  </ul>

  <h2 className="mt-8 text-xl font-semibold">How to clear them</h2>
  <p className="text-gray-300">You can clear cookies and browser storage at any time from your browser&apos;s settings (usually under Privacy or Site data). Clearing them signs you out and forgets your language choice — the app will still work, and you can sign in again. The device id is recreated on your next visit.</p>

  <h2 className="mt-8 text-xl font-semibold">Changes to this policy</h2>
  <p className="text-gray-300">If we start using any new cookie or storage entry, we will update this page and the date at the top. Questions: use the <a className="text-violet-300 underline" href="/contact">contact page</a>.</p></div>);
}
