import MaintenancePage from '@/components/MaintenancePage';
import { pageMeta } from '@/lib/seo';

export const metadata = pageMeta({ title: 'Under maintenance | ShortSage', description: 'ShortSage is under maintenance — we’ll be back soon.', path: '/maintenance', noindex: true });

export default function Maintenance() {
  return <MaintenancePage />;
}
