import { pageMeta } from '@/lib/seo';
export const metadata = pageMeta({ title: 'Refund Policy | ShortSage', description: 'When ShortSage refunds a payment, how failed renders are handled, and how to request a refund.', path: '/refund' });
export default function Refund() {
  return (<div className="mx-auto max-w-3xl px-4 py-14 prose prose-invert"><h1 className="text-3xl font-bold">Refund Policy</h1>
  <p className="mt-2 text-sm text-gray-400">Last updated: 22 November 2026</p>
  <p className="mt-4 text-gray-300">In plain words: <strong>you are never charged for work that fails.</strong> If a clip fails to render, no credits are deducted, and any credits deducted in error are restored. Paid billing is still being set up — the rules below apply to paid plans once billing goes live.</p>

  <h2 className="mt-8 text-xl font-semibold">Failed renders are never charged</h2>
  <p className="text-gray-300">Credits are deducted only for successful renders. If a render fails — for example the video cannot be processed, the analysis fails, or the app shows an error — nothing is deducted. If credits were deducted in error, tell us and we will restore them. You do not need to pay anything to get a failed render fixed or re-run.</p>

  <h2 className="mt-8 text-xl font-semibold">Subscription refunds</h2>
  <p className="text-gray-300">Paid plans are billed through the payment provider shown at checkout. If you are charged in error, or a paid feature does not work as described and support cannot fix it, contact us within 7 days of the charge and we will review the case. Approved refunds are returned to the original payment method through the payment gateway; gateway processing times apply, so the money may take a few working days to reach you.</p>

  <h2 className="mt-8 text-xl font-semibold">What is not refunded</h2>
  <ul className="list-disc pl-5 text-gray-300">
    <li>Unused credits on a cancelled plan are not refunded, unless the charge itself was in error. Cancelling stops future billing; it does not refund the current billing period.</li>
    <li>Minutes and clips you used successfully are not refunded — a render that completed and was available for download counts as used, even if you later delete the clip.</li>
    <li>Refunds are not given for a change of mind after a paid plan has been used, or for clips you published and later removed from a social platform.</li>
  </ul>

  <h2 className="mt-8 text-xl font-semibold">Plan changes and price changes</h2>
  <p className="text-gray-300">You can change plans from your dashboard. Changing to a cheaper plan takes effect at the next billing date; the current period is not refunded. If we change prices, we will tell you before the new price applies, and you can cancel before it takes effect if you do not accept it.</p>

  <h2 className="mt-8 text-xl font-semibold">How to request a refund</h2>
  <p className="text-gray-300">Use the <a className="text-violet-300 underline" href="/contact">contact page</a> and include your account email, your plan, the date of the charge, and the payment reference from your receipt. Send the request within 7 days of the charge. We will review it and reply with the decision; if approved, the refund goes back to the original payment method.</p>

  <h2 className="mt-8 text-xl font-semibold">Contact</h2>
  <p className="text-gray-300">Questions about refunds: use the <a className="text-violet-300 underline" href="/contact">contact page</a>.</p></div>);
}
