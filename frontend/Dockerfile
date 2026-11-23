# ShortSage frontend — Next.js standalone output (see next.config.mjs:
# output: 'standalone'). Multi-stage: build once, ship only the
# self-contained .next/standalone bundle (no node_modules in the image).
#
# IMPORTANT: NEXT_PUBLIC_* vars are inlined into the JS at BUILD time.
# Set NEXT_PUBLIC_API_URL / NEXT_PUBLIC_APP_URL as build args (or in
# the host's build environment) — changing them needs a rebuild.
# No vercel.json: Vercel Hobby is personal/non-commercial only and
# does NOT cover a subscription SaaS; see docs/DEPLOY.md.
FROM node:20-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

FROM node:20-alpine AS builder
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
ENV NEXT_TELEMETRY_DISABLED=1
ARG NEXT_PUBLIC_API_URL
ARG NEXT_PUBLIC_APP_URL
ENV NEXT_PUBLIC_API_URL=$NEXT_PUBLIC_API_URL NEXT_PUBLIC_APP_URL=$NEXT_PUBLIC_APP_URL
RUN npm run build

FROM node:20-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1
RUN addgroup --system --gid 1001 nodejs && adduser --system --uid 1001 nextjs
COPY --from=builder /app/public ./public
COPY --from=builder --chown=nextjs:nodejs /app/.next/standalone ./
COPY --from=builder --chown=nextjs:nodejs /app/.next/static ./.next/static
USER nextjs
EXPOSE 3000
ENV PORT=3000 HOSTNAME="0.0.0.0"
CMD ["node", "server.js"]
