import { pageMeta } from '@/lib/seo';
export const metadata = pageMeta({ title: 'Refund Policy | ShortSage', description: 'When ShortSage refunds a payment, how failed renders are handled, and how to request a refund.', path: '/refund' });
export default function Refund() {
  return (<div className="mx-auto max-w-3xl px-4 py-6 "><h1 className="page-title">Refund Policy</h1>
  <p className="mt-2 text-sm text-[var(--ss-muted)]">Last updated: 22 November 2026</p>
  <p className="mt-4 text-[var(--ss-muted)]">In plain words: <strong>you are never charged for work that fails.</strong> If a clip fails to render, no credits are deducted, and any credits deducted in error are restored. Paid billing is still being set up — the rules below apply to paid plans once billing goes live.</p>

  <h2 className="mt-8 section-title">Failed renders are never charged</h2>
  <p className="text-[var(--ss-muted)]">Credits are deducted only for successful renders. If a render fails — for example the video cannot be processed, the analysis fails, or the app shows an error — nothing is deducted. If credits were deducted in error, tell us and we will restore them. You do not need to pay anything to get a failed render fixed or re-run.</p>

  <h2 className="mt-8 section-title">Top-up minutes</h2>
  <p className="text-[var(--ss-muted)]">Top-up minutes are extra processing minutes you buy on a paid plan. They are used after your plan minutes, oldest expiry first. Top-up minutes expire 6 months after you buy them. You can use them any time within those 6 months — the 6-month clock runs from the purchase date, not from first use.</p>
  <p className="mt-2 text-[var(--ss-muted)]">A top-up is refundable only if none of the pack&apos;s minutes were used and you ask within 7 days of buying it. Once any of the pack&apos;s minutes are used, it is not refundable. Bonus minutes (referral rewards, promo minutes and minutes granted by support) are never refundable. If your subscription ends, your Extra minutes stay valid until they expire, but you cannot buy new top-ups. If you delete your account, any remaining minutes are lost with no refund.</p>

  <h2 className="mt-8 section-title">Subscription refunds</h2>
  <p className="text-[var(--ss-muted)]">Paid plans are billed through the payment provider shown at checkout. If you are charged in error, or a paid feature does not work as described and support cannot fix it, contact us within 7 days of the charge and we will review the case. Approved refunds are returned to the original payment method through the payment gateway; gateway processing times apply, so the money may take a few working days to reach you.</p>

  <h2 className="mt-8 section-title">What is not refunded</h2>
  <ul className="list-disc pl-5 text-[var(--ss-muted)]">
    <li>Unused processing minutes on a cancelled plan are not refunded, unless the charge itself was in error. Weekly minutes reset at the start of your billing-anchored week — unused minutes do not roll over, and are not refunded. Cancelling stops future billing; it does not refund the current billing period.</li>
    <li>Minutes you used successfully are not refunded — a render that completed and was available for download counts as used, even if you later delete the clip.</li>
    <li>Top-up minutes are refundable only if none of the pack&apos;s minutes were used and you ask within 7 days of buying. Bonus minutes (referral rewards, promo minutes and minutes granted by support) are never refundable.</li>
    <li>Refunds are not given for a change of mind after a paid plan has been used, or for clips you published and later removed from a social platform.</li>
    <li>Deleting your account forfeits any remaining minutes with no refund.</li>
  </ul>

  <h2 className="mt-8 section-title">Plan changes and price changes</h2>
  <p className="text-[var(--ss-muted)]">You can change plans from your dashboard. Changing to a cheaper plan takes effect at the next billing date; the current period is not refunded. If we change prices, we will tell you before the new price applies, and you can cancel before it takes effect if you do not accept it.</p>

  <h2 className="mt-8 section-title">How to request a refund</h2>
  <p className="text-[var(--ss-muted)]">Use the <a className="text-brand underline" href="/contact">contact page</a> and include your account email, your plan, the date of the charge, and the payment reference from your receipt. Send the request within 7 days of the charge. We will review it and reply with the decision; if approved, the refund goes back to the original payment method.</p>

  <h2 className="mt-8 section-title">Contact</h2>
  <p className="text-[var(--ss-muted)]">Questions about refunds: use the <a className="text-brand underline" href="/contact">contact page</a>.</p></div>);
}
