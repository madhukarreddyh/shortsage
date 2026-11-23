/** Splash screen — shown while a route is loading (Next.js App Router
 * renders this whenever navigation suspends). The full ShortSage
 * lockup on the dark background, with a gentle pulse. */
export default function Loading() {
  return (
    <div className="flex min-h-[70vh] flex-col items-center justify-center px-4 py-16 text-center">
      <img src="/logo-lockup.png" alt="ShortSage" width={224} height={224} className="w-56 animate-pulse" />
      <p className="mt-6 text-sm text-gray-400">Loading ShortSage…</p>
    </div>
  );
}
