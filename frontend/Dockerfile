# syntax=docker/dockerfile:1.7
# Image web (vé p8/05): build SPA rồi serve bằng cấu hình nginx mặc định của image.
# Proxy/SSE nằm ở ingress `nginx` (mount deploy/nginx.conf từ compose), không phải ở đây,
# nên hai image này không cần mount cấu hình.
#
# Hai đích build từ **cùng** tầng `build` (vé p9/06): `chat` phục vụ `dist`, `admin` phục vụ
# `dist-admin` (base `/admin/`). Compose dựng mỗi service bằng `target` riêng nên image chat
# không mang asset quản trị.
FROM oven/bun:1-alpine AS build
WORKDIR /app

COPY package.json bun.lock ./
RUN bun install --frozen-lockfile

COPY . ./
# `bun run build` = tsc --noEmit + vite build (chat) + vite build --mode admin (dist-admin).
RUN bun run build

FROM nginx:1.29-alpine AS chat
COPY --from=build /app/dist /usr/share/nginx/html

FROM nginx:1.29-alpine AS admin
COPY --from=build /app/dist-admin /usr/share/nginx/html
