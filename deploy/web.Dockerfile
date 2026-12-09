# The dashboard, built and served by Caddy, which also terminates HTTPS (automatic certificates
# for PV_DOMAIN) and forwards /api to the API container.
FROM node:22.12.0-alpine AS build
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-fund --no-audit
COPY frontend/ ./
COPY backend/tests/fixtures/migration_run_sample.json /backend/tests/fixtures/migration_run_sample.json
RUN npm run build

FROM caddy:2.8.4-alpine
COPY deploy/Caddyfile /etc/caddy/Caddyfile
COPY --from=build /web/dist /srv
