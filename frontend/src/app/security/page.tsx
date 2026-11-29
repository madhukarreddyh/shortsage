import { pageMeta } from '@/lib/seo';
import SecurityReportForm from '@/components/SecurityReportForm';
import SecurityHallOfFame from '@/components/SecurityHallOfFame';

export const metadata = pageMeta({
  title: 'Security — Report a problem | ShortSage',
  description: 'Found a security problem in ShortSage? Tell us here. We fix real problems and reply to every report.',
  path: '/security',
});

/** Responsible disclosure policy in plain words: what is in scope,
 *  what is out of scope, how to report, and what happens after.
 *  No reward of any kind is promised — there is no formal bug
 *  bounty program. If the admin chooses to thank a researcher
 *  publicly, their name may appear in the hall of fame below, and
 *  only with their permission. */
export default function Security() {
  return (
    <div className="mx-auto max-w-2xl px-4 py-14">
      <div className="pricing-section rounded-2xl p-4 sm:p-6">
        <h1 className="page-title md:text-4xl">Security</h1>
        <p className="lede mt-3">Found a security problem in ShortSage? Thank you for looking. Tell us here, and we will fix it.</p>

        <h2 className="mt-8 text-lg font-semibold text-white">What you can report</h2>
        <p className="mt-2 text-sm leading-relaxed text-gray-300">
          Anything in the ShortSage app and the public API: a way to see or change another person&apos;s account,
          videos, or payments; a way to pay less than the real price; a way to get a plan without paying;
          a way to read data you should not be able to read; or a way past the sign-in.
        </p>

        <h2 className="mt-6 text-lg font-semibold text-white">What is out of scope</h2>
        <ul className="mt-2 list-disc space-y-1 pl-5 text-sm leading-relaxed text-gray-300">
          <li>Problems in other companies&apos; services (for example Razorpay, Google, or Cloudflare) — report those to that company.</li>
          <li>Attacks that take the site down (DDoS) or flood it with spam.</li>
          <li>Tricking people (phishing, social engineering) or spamming our users.</li>
          <li>Reports with no proof — we need steps we can repeat.</li>
        </ul>

        <h2 className="mt-6 text-lg font-semibold text-white">Rules while you test</h2>
        <ul className="mt-2 list-disc space-y-1 pl-5 text-sm leading-relaxed text-gray-300">
          <li>Only test your own account. Never read, change, or delete another person&apos;s data.</li>
          <li>Do not run automated scans that harm the service or flood it with requests.</li>
          <li>Do not share the problem publicly until we have fixed it — give us time first.</li>
          <li>Do not ask us for money to keep a problem quiet. That is not a report.</li>
        </ul>

        <h2 className="mt-6 text-lg font-semibold text-white">What happens after you report</h2>
        <ol className="mt-2 list-decimal space-y-1 pl-5 text-sm leading-relaxed text-gray-300">
          <li>We read your report and try to repeat the problem.</li>
          <li>We reply to your email to confirm it and tell you what we are doing.</li>
          <li>We fix it, and we tell you when it is fixed.</li>
          <li>If we thank you publicly, and you agreed, we list your name in the hall of fame below.</li>
        </ol>
        <p className="mt-3 text-sm leading-relaxed text-gray-300">
          Your report stays private. Nobody except the ShortSage team can see it, and you cannot see other people&apos;s reports.
          You can also write to us directly — see our security.txt file at <a className="text-brand underline underline-offset-2" href="/.well-known/security.txt">/.well-known/security.txt</a>.
        </p>

        <h2 className="mt-8 text-lg font-semibold text-white">Report a problem</h2>
        <div className="mt-3">
          <SecurityReportForm />
        </div>

        <h2 className="mt-8 text-lg font-semibold text-white">Hall of fame</h2>
        <p className="mt-2 text-sm leading-relaxed text-gray-300">Researchers we publicly thanked for helping make ShortSage safer, listed here only with their permission.</p>
        <div className="mt-3">
          <SecurityHallOfFame />
        </div>
      </div>
    </div>
  );
}
