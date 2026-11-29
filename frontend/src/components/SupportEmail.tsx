import { fetchSupportEmail } from '@/lib/api';

/** The support email, read from the admin setting through the public
 *  GET /api/support/contact endpoint — never hardcoded in policy copy.
 *  Renders as a mailto link. When the backend cannot be reached, falls
 *  back to the contact page link instead of showing nothing. */
export default async function SupportEmail() {
  const email = await fetchSupportEmail();
  if (!email) {
    return (<a className="text-brand underline" href="/contact">contact page</a>);
  }
  return (<a className="text-brand underline" href={`mailto:${email}`}>{email}</a>);
}
