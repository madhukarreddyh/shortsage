'use client';
import { usePathname } from 'next/navigation';
import Nav from './Nav';
import Footer from './Footer';
import { FlashSaleMarquee } from './FlashSaleBanner';
import LiveChatWidget from './LiveChatWidget';

/** Public-site chrome (top nav, footer). The admin
 *  area (/handrika*) has its own shell and must not wear the
 *  marketing nav and footer — hide the chrome there. On the server
 *  the pathname is unknown, so the public chrome is the default and
 *  it is removed after hydration on admin pages. A live flash sale
 *  adds a scrolling strip above the nav on every public page;
 *  clicking it goes to the pricing page. The live-chat widget sits
 *  on public pages only — never on /handrika or /staff. */
export default function SiteChrome({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const isAdmin = pathname?.startsWith('/handrika') ?? false;
  const isStaff = pathname?.startsWith('/staff') ?? false;
  if (isAdmin) return <main className="flex-1">{children}</main>;
  if (isStaff) return <main className="flex-1">{children}</main>;
  return (
    <>
      <FlashSaleMarquee />
      <Nav />
      <main className="flex-1">{children}</main>
      <Footer />
      <LiveChatWidget />
    </>
  );
}
