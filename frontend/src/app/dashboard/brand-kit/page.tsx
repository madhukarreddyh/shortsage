import BrandKitPage from '@/components/BrandKitPage';

export const metadata = { title: 'Brand Kit | ShortSage', robots: { index: false, follow: false } };

/** Brand Kit (Phase 6) — logo, brand colours, custom fonts,
 *  templates and intro/outro, applied to new projects by default.
 *  The page is reachable at /dashboard/brand-kit; the dashboard nav
 *  hook (add a "Brand Kit" item) is left to the coordinator. */
export default function BrandKitRoute() {
  return <BrandKitPage />;
}
