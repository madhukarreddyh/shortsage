import { pageMeta } from '@/lib/seo';
import ContactForm from '@/components/ContactForm';

export const metadata = pageMeta({ title: 'Contact ShortSage Support', description: 'Get help with ShortSage, billing, or a failed job. Business plan enquiries welcome — we reply by email.', path: '/contact' });

export default function Contact() {
  return (
    <div className="mx-auto max-w-2xl px-4 py-14">
      <div className="pricing-section rounded-2xl p-4 sm:p-6">
        <h1 className="page-title md:text-4xl">Contact ShortSage Support</h1>
        <p className="lede mt-3">Get help with ShortSage, billing, or a failed job — or tell us about a Business plan enquiry. We reply by email.</p>
        <ContactForm />
      </div>
    </div>
  );
}
