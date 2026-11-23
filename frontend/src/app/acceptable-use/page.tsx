import { pageMeta } from '@/lib/seo';
export const metadata = pageMeta({ title: 'Acceptable Use Policy | ShortSage', description: 'What you may and may not do with ShortSage: lawful use, no abuse of plan limits, publishing, or referral rewards.', path: '/acceptable-use' });
export default function AcceptableUse() {
  return (<div className="mx-auto max-w-3xl px-4 py-14 prose prose-invert"><h1 className="text-3xl font-bold">Acceptable Use Policy</h1>
  <p className="mt-2 text-sm text-gray-400">Last updated: 22 November 2026</p>
  <p className="mt-4 text-gray-300">ShortSage is for turning your own long videos into short clips. In plain words: <strong>use the service fairly, lawfully, and only with content you have the right to use.</strong> Breaking these rules can lead to suspension or termination of your account. We apply fair-use limits to protect the service for everyone. These limits may change.</p>

  <h2 className="mt-8 text-xl font-semibold">Lawful and honest use</h2>
  <ul className="list-disc pl-5 text-gray-300">
    <li>Do not upload content that is unlawful, defamatory, or that infringes anyone&apos;s copyright, trademark, privacy, or other rights. See the <a className="text-violet-300 underline" href="/copyright">Copyright Policy</a>.</li>
    <li>Do not upload content that is violent, hateful, or intended to harass, threaten, or deceive anyone.</li>
    <li>Do not use ShortSage to create misleading clips — for example, cutting a video to make someone appear to say something they did not say.</li>
    <li>Do not upload content involving children in a sexual or exploitative way, or any other illegal material. Such accounts are terminated and reported where the law requires it.</li>
  </ul>

  <h2 className="mt-8 text-xl font-semibold">Do not bypass plan limits</h2>
  <ul className="list-disc pl-5 text-gray-300">
    <li>Do not try to get around your plan&apos;s limits on processing minutes, clips, storage, or video length — for example, by splitting one video across many accounts, or by re-uploading the same video to reset a quota.</li>
    <li>Do not share your account or your device to let someone else use your plan. One account per device, as described in the <a className="text-violet-300 underline" href="/terms">Terms of Service</a>.</li>
    <li>Do not resell access to your account or to the service.</li>
  </ul>

  <h2 className="mt-8 text-xl font-semibold">No scraping or automation abuse</h2>
  <ul className="list-disc pl-5 text-gray-300">
    <li>Do not use automated tools, scripts, or bots to scrape the service, bulk-download other users&apos; files, or flood the service with requests.</li>
    <li>Do not try to access other users&apos; projects, clips, or files, and do not try to break into, probe, or overload the service.</li>
    <li>Do not attempt to reverse-engineer the service, or to extract API keys, tokens, or other secrets from the app.</li>
  </ul>

  <h2 className="mt-8 text-xl font-semibold">Referral rewards</h2>
  <p className="text-gray-300">Do not create fake accounts, or use the same device or email tricks, to collect referral rewards. Rewards are only for real people you invite who create an account and verify their email. Rewards earned by abuse may be cancelled, and the accounts involved may be suspended.</p>

  <h2 className="mt-8 text-xl font-semibold">Publishing</h2>
  <p className="text-gray-300">You may only publish clips to social accounts you own or are authorised to manage. Do not publish clips to someone else&apos;s account, and do not use the publish feature to spam a platform or to post content that breaks that platform&apos;s own rules. Once a clip is live on your account, that platform&apos;s rules apply to it.</p>

  <h2 className="mt-8 text-xl font-semibold">What happens if you break these rules</h2>
  <p className="text-gray-300">We may warn you, limit your account, remove offending content, or suspend or terminate your account, depending on how serious the abuse is. For serious abuse — including illegal content, repeated copyright infringement, or attacks on the service — we may act without notice. Ending your account ends your access to the service, and your files are deleted as described in the <a className="text-violet-300 underline" href="/privacy">Privacy Policy</a> and the <a className="text-violet-300 underline" href="/data-deletion">Data Deletion page</a>.</p>

  <h2 className="mt-8 text-xl font-semibold">Contact</h2>
  <p className="text-gray-300">Questions about this policy: use the <a className="text-violet-300 underline" href="/contact">contact page</a>.</p></div>);
}
