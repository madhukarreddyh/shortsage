/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  // Standalone output (Phase 7A deploy prep): `next start` runs from
  // the self-contained .next/standalone bundle, so the frontend can
  // deploy as a Docker image on Railway / Render / any VPS without
  // node_modules. This is what the Docker-based hosts in
  // docs/DEPLOY.md use. (Vercel needs no config file and is NOT the
  // pick for a commercial SaaS on its free Hobby tier — see DEPLOY.md.)
  output: 'standalone',
  async headers() {
    return [
      {
        source: '/:path*',
        headers: [
          { key: 'X-Content-Type-Options', value: 'nosniff' },
          { key: 'X-Frame-Options', value: 'DENY' },
          { key: 'Referrer-Policy', value: 'strict-origin-when-cross-origin' },
          { key: 'Permissions-Policy', value: 'camera=(), microphone=(), geolocation=()' },
        ],
      },
    ];
  },
};
export default nextConfig;
