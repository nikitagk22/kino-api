FROM node:22-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json* ./
RUN npm ci

FROM node:22-alpine AS builder
WORKDIR /app
ARG PUBLIC_BASE_URL=https://example.com
ENV NEXT_TELEMETRY_DISABLED=1 PUBLIC_BASE_URL=${PUBLIC_BASE_URL}
COPY --from=deps /app/node_modules ./node_modules
COPY . .
# Keep the directory even when a public build has no local migrations.
RUN mkdir -p migrations
# Build-time placeholders only; runtime still requires the real env.
RUN cp .env.example .env
RUN npm run build
RUN rm -f .env
RUN rm -f .next/standalone/.env

FROM node:22-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 PORT=3000 HOSTNAME=0.0.0.0
LABEL org.opencontainers.image.licenses="AGPL-3.0-only"
RUN addgroup --system --gid 1001 nodejs \
 && adduser --system --uid 1001 -G nodejs -H nextjs
COPY --from=builder /app/public ./public
COPY --from=builder --chown=nextjs:nodejs /app/.next/standalone ./
COPY --from=builder --chown=nextjs:nodejs /app/.next/static ./.next/static
COPY --from=builder --chown=nextjs:nodejs /app/scripts/migrate.mjs ./scripts/migrate.mjs
COPY --from=builder --chown=nextjs:nodejs /app/scripts/api-key.mjs ./scripts/api-key.mjs
COPY --from=builder --chown=nextjs:nodejs /app/scripts/kino-config.mjs ./scripts/kino-config.mjs
COPY --from=builder --chown=nextjs:nodejs /app/config/defaults.env ./defaults.env
COPY --from=builder --chown=nextjs:nodejs /app/node_modules/yaml ./node_modules/yaml
COPY --from=builder --chown=nextjs:nodejs /app/migrations ./migrations
COPY --from=builder --chown=nextjs:nodejs /app/LICENSE ./LICENSE
COPY --chown=nextjs:nodejs docker/entrypoint.sh ./docker/entrypoint.sh
ENV RUN_MIGRATIONS_ON_START=true
USER nextjs
EXPOSE 3000
HEALTHCHECK --interval=15s --timeout=4s --start-period=20s --retries=5 \
  CMD wget -qO- http://127.0.0.1:3000/health >/dev/null || exit 1
ENTRYPOINT ["sh", "./docker/entrypoint.sh"]
CMD ["node", "server.js"]
