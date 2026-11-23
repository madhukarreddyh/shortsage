import { pageMeta } from '@/lib/seo';
export const metadata = pageMeta({ title: 'Copyright Policy | ShortSage', description: 'Copyright rules for ShortSage: only upload video you have the right to use, and how to report infringement.', path: '/copyright' });
export default function Copyright() {
  return (<div className="mx-auto max-w-3xl px-4 py-14 prose prose-invert"><h1 className="text-3xl font-bold">Copyright Policy</h1>
  <p className="mt-2 text-sm text-gray-400">Last updated: 22 November 2026</p>
  <p className="mt-4 text-gray-300">ShortSage turns your long videos into short clips. That only works if you have the right to use the video you upload. In plain words: <strong>only upload videos you own or have permission to repurpose, and do not use ShortSage to copy someone else&apos;s work.</strong></p>

  <h2 className="mt-8 text-xl font-semibold">What you may upload</h2>
  <ul className="list-disc pl-5 text-gray-300">
    <li>Videos you recorded or created yourself.</li>
    <li>Videos you have a licence or written permission to edit and repurpose — for example, client work, or stock footage whose licence covers editing and redistribution.</li>
    <li>Videos in the public domain, or released under a licence that allows this kind of use.</li>
  </ul>

  <h2 className="mt-8 text-xl font-semibold">What you may not upload</h2>
  <ul className="list-disc pl-5 text-gray-300">
    <li>Someone else&apos;s videos, films, TV shows, or livestreams without their permission.</li>
    <li>Music that is the main focus of a clip without permission from the rights holder — background music you do not own can also get your published clip muted or removed by the platform you publish to.</li>
    <li>Any content that infringes copyright, trademark, or other rights, even if you only clip a small part of it.</li>
  </ul>
  <p className="text-gray-300">You are responsible for what you upload and publish. ShortSage does not check every video for copyright, and using the service does not give you any rights over someone else&apos;s work.</p>

  <h2 className="mt-8 text-xl font-semibold">Reporting infringement</h2>
  <p className="text-gray-300">If you believe content processed through ShortSage infringes your copyright, contact us via the <a className="text-violet-300 underline" href="/contact">contact page</a>. A report should include:</p>
  <ul className="list-disc pl-5 text-gray-300">
    <li>The work you own, and proof of ownership (for example, the original upload, a licence, or a registration).</li>
    <li>Where the infringing content appears — the video or clip, and the account that published it, if you know it.</li>
    <li>Your name and a way to contact you.</li>
    <li>A statement that you believe in good faith the use is not authorised by you, your agent, or the law.</li>
  </ul>

  <h2 className="mt-8 text-xl font-semibold">What happens after a report</h2>
  <p className="text-gray-300">We review every report. Where a report is valid, we remove the infringing content from ShortSage and tell the account owner what was removed and why. Accounts that repeatedly infringe copyright may be suspended or terminated, and their files may be deleted. If a report is incomplete or unclear, we may ask for more information before acting.</p>

  <h2 className="mt-8 text-xl font-semibold">Counter-notice</h2>
  <p className="text-gray-300">If your content was removed and you believe it was a mistake — for example, you own the work or have permission to use it — contact us via the <a className="text-violet-300 underline" href="/contact">contact page</a> with the same details as a report, plus an explanation of why the removal was wrong and proof of your right to use the material. We will review the counter-notice and, where appropriate, restore the content.</p>

  <h2 className="mt-8 text-xl font-semibold">Your content</h2>
  <p className="text-gray-300">You keep ownership of the videos you upload and the clips we generate for you. ShortSage does not claim ownership of your content. You give us only the limited licence described in the <a className="text-violet-300 underline" href="/terms">Terms of Service</a> — to store, transcribe, analyse, render, and show your content back to you — and that licence ends when you delete the project or your account.</p>

  <h2 className="mt-8 text-xl font-semibold">Contact</h2>
  <p className="text-gray-300">Copyright questions and reports: use the <a className="text-violet-300 underline" href="/contact">contact page</a>.</p></div>);
}
