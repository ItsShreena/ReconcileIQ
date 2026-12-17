
# Stage 1: Build the React + Vite frontend
FROM node:22-alpine AS builder

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci
RUN npm install --no-save --package-lock=false @rolldown/binding-linux-x64-musl@1.3.4

COPY index.html ./
COPY metadata.json ./
COPY tsconfig.json ./
COPY vite.config.ts ./
COPY src ./src

ARG VITE_API_BASE_URL=/api/v1
ARG VITE_APP_VERSION=0.3.0
ARG VITE_GIT_SHA=unknown
ARG VITE_BUILD_DATE=unknown

ENV VITE_API_BASE_URL=${VITE_API_BASE_URL}
ENV VITE_APP_VERSION=${VITE_APP_VERSION}
ENV VITE_GIT_SHA=${VITE_GIT_SHA}
ENV VITE_BUILD_DATE=${VITE_BUILD_DATE}

RUN npm run build

# Stage 2: Serve static files through Nginx
FROM nginx/nginx-unprivileged:alpine3.24 AS runtime

USER root
RUN apk update && apk upgrade --no-cache busybox busybox-binsh ssl_client
USER 101

ARG VITE_APP_VERSION=0.3.0
LABEL org.opencontainers.image.version="${VITE_APP_VERSION}"

ARG VITE_APP_VERSION=0.3.0
LABEL org.opencontainers.image.version="${VITE_APP_VERSION}"

COPY infrastructure/nginx/default.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /app/dist /usr/share/nginx/html

USER 101

EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
  CMD wget -qO- http://127.0.0.1:8080/healthz >/dev/null || exit 1
