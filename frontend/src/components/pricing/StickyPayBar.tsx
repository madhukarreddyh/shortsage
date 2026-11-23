'use client';

/** Mobile-only sticky bottom bar: the total and an action button.
 *  Hidden on tablet/desktop (md:hidden) where the payment section
 *  itself is in view. The page adds bottom padding on mobile so
 *  this bar never covers content. actionLabel defaults to "Pay now";
 *  a "contact" plan shows "Contact us" instead. When actionHref is
 *  given, the action is a link (e.g. /contact) instead of a button. */
export default function StickyPayBar({
  planName, totalLabel, disabled, busy, onPay, actionLabel, actionHref,
}: {
  planName: string;
  totalLabel: string;
  disabled: boolean;
  busy: boolean;
  onPay: () => void;
  actionLabel?: string;
  actionHref?: string;
}) {
  const label = busy ? 'Creating order…' : (actionLabel ?? 'Pay now');
  return (
    <div className="fixed inset-x-0 bottom-0 z-40 border-t border-[color:var(--ss-line)] bg-[color:var(--ss-canvas)]/95 px-4 py-3 backdrop-blur md:hidden">
      <div className="mx-auto flex max-w-6xl items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="text-muted truncate text-xs">{planName}</p>
          <p className="truncate text-base font-bold tabular-nums">{totalLabel}</p>
        </div>
        {actionHref ? (
          <a href={actionHref} className="btn-brand shrink-0">
            {label}
          </a>
        ) : (
          <button type="button" className="btn-brand shrink-0" onClick={onPay} disabled={disabled || busy}>
            {label}
          </button>
        )}
      </div>
    </div>
  );
}
