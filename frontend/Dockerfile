FROM node:22-bookworm-slim AS build

WORKDIR /workspace

COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY frontend/package.json ./frontend/package.json

RUN corepack enable && pnpm install --frozen-lockfile \
    --filter @control-center/frontend...

COPY frontend ./frontend

ARG VITE_API_MODE=real
ARG VITE_API_BASE_URL=/

ENV VITE_API_MODE=${VITE_API_MODE} \
    VITE_API_BASE_URL=${VITE_API_BASE_URL}

RUN pnpm --filter @control-center/frontend build
RUN pnpm --filter @control-center/frontend build:overview

FROM nginx:1.27-alpine

RUN apk add --no-cache ca-certificates

COPY frontend/deploy/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /workspace/frontend/dist /usr/share/nginx/html
COPY --from=build /workspace/frontend/overview/dist/index.html /usr/share/nginx/html/overview/index.html
COPY --from=build /workspace/frontend/overview/dist/assets /usr/share/nginx/html/assets

EXPOSE 18080
