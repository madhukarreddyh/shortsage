/** Final call to action at the bottom of the pricing pages. */
export default function PricingCta({ mode }: { mode: 'public' | 'dashboard' }) {
  return (
    <section className="surface mt-10 p-8 text-center" aria-label="Start creating free">
      <h2 className="font-display text-2xl font-semibold">Start creating free</h2>
      <p className="text-muted mx-auto mt-2 max-w-xl text-sm">
        Turn your first long video into Shorts in minutes. No card needed — upgrade only when you need more.
      </p>
      <a href={mode === 'public' ? '/register' : '/dashboard'} className="btn-brand mt-6 inline-flex justify-center">
        Start creating free
      </a>
    </section>
  );
}
