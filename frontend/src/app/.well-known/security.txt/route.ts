/** Serves /.well-known/security.txt from the backend (the contact
 *  address comes from the admin settings there). If the backend is
 *  unreachable, fall back to the public support address so the file
 *  still exists. */
export const runtime = 'edge'; // Cloudflare Pages (next-on-pages): all non-static routes must run on the Edge Runtime.
export async function GET() {
  const api = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';
  try {
    const r = await fetch(`${api}/.well-known/security.txt`, { cache: 'no-store', signal: AbortSignal.timeout(5000) });
    if (r.ok) {
      const text = await r.text();
      return new Response(text, { headers: { 'Content-Type': 'text/plain; charset=utf-8' } });
    }
  } catch {
    // Fall through to the default text below.
  }
  const text = [
    'Contact: mailto:shortsage.app@gmail.com',
    'Expires: 2027-11-28T00:00:00.000Z',
    'Preferred-Languages: en',
    'Policy: https://shortsage.vercel.app/security',
  ].join('\n') + '\n';
  return new Response(text, { headers: { 'Content-Type': 'text/plain; charset=utf-8' } });
}
