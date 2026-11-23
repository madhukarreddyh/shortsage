import { pageMeta } from '@/lib/seo';
import ContactForm from '@/components/ContactForm';

export const metadata = pageMeta({ title: 'Contact ShortSage Support', description: 'Get help with ShortSage, billing, or a failed job. We reply by email.', path: '/contact' });

export default function Contact() {
  return (
    <div className="mx-auto max-w-2xl px-4 py-14">
      <h1 className="text-3xl font-bold md:text-4xl">Contact ShortSage Support</h1>
      <p className="mt-3 text-gray-400">Get help with ShortSage, billing, or a failed job. We reply by email.</p>
      <ContactForm />
    </div>
  );
}
