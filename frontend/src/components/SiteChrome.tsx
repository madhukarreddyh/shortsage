'use client';
import { usePathname } from 'next/navigation';
import Nav from './Nav';
import Footer from './Footer';
import EmergencyBanner from './EmergencyBanner';

/** Public-site chrome (top nav, emergency banner, footer). The admin
 *  area (/handrika*) has its own shell and must not wear the
 *  marketing nav and footer — hide the chrome there. On the server
 *  the pathname is unknown, so the public chrome is the default and
 *  it is removed after hydration on admin pages. */
export default function SiteChrome({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const isAdmin = pathname?.startsWith('/handrika') ?? false;
  if (isAdmin) return <main>{children}</main>;
  return (
    <>
      <EmergencyBanner />
      <Nav />
      <main>{children}</main>
      <Footer />
    </>
  );
}
