/** @type {import('next').NextConfig} */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

// The version number lives in ONE place: the VERSION file at the
// repo root. It is baked into the frontend build as
// NEXT_PUBLIC_APP_VERSION so the UI and the backend always report
// the same version. A missing VERSION file falls back to 0.0.0-dev
// instead of failing the build.
const __dirname = path.dirname(fileURLToPath(import.meta.url));
let appVersion = '0.0.0-dev';
try {
  appVersion = fs.readFileSync(path.join(__dirname, '..', 'VERSION'), 'utf-8').trim() || appVersion;
} catch {
  // No VERSION file — keep the honest fallback.
}

const nextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  env: {
    NEXT_PUBLIC_APP_VERSION: appVersion,
  },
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
