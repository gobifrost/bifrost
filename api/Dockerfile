# Bifrost - Unified Container Image
# Used by all services: API, Discovery, Scheduler, Worker
# Multi-stage build for efficient image size

# Use the same supported Node runtime for every App build surface.
FROM node:26.13.1-bookworm-slim@sha256:5df79989ed685e09f0a98019db4cebfb22fb9df1a53c0161664a011f7ff6b0f1 AS node-toolchain

# =============================================================================
# Stage 1: Builder
# =============================================================================
# Python security patch: interpreter denylist and patched bundled pip.
FROM python:3.15-slim@sha256:65a65fc7b30b06cb6df4930fd4650697cb23f4c2698ab81fc87e4b031bc36928 AS builder

WORKDIR /app

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Copy dependency manifests and install.
# We install from requirements.lock with --require-hashes so every transitive
# dep is pinned by sha256, satisfying Scorecard's Pinned-Dependencies check.
# pyproject.toml is the human-edited source; regen instructions are in
# the header of requirements.lock.
#
# requirements.lock is the runtime-only closure: test/debug packages live
# in requirements-dev.lock (installed by dev/CI images) and never ship in this
# production image. See [project.optional-dependencies] in pyproject.toml
# (issue #1379).
#
# We deliberately do NOT run `pip install --upgrade pip` first — Scorecard
# flags unpinned `pip install <pkg>` invocations. The bundled pip already
# supports --require-hashes (>= 8.0).
COPY pyproject.toml requirements.lock ./
RUN pip install --no-cache-dir --require-hashes -r requirements.lock

# =============================================================================
# Stage 2: Runtime
# =============================================================================
# Python security patch: interpreter denylist and patched bundled pip.
FROM python:3.15-slim@sha256:65a65fc7b30b06cb6df4930fd4650697cb23f4c2698ab81fc87e4b031bc36928 AS runtime-base

WORKDIR /app
ARG BIFROST_VERSION=unknown

# Install runtime dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    libfribidi0 \
    libcairo2 \
    curl \
    gosu \
    libnss-wrapper \
    git \
    libjemalloc2 \
    libatomic1 \
    libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

# npm 10 also crashes in peer-set resolution on valid retained App sources.
# Vendor a supported Node runtime, then install the verified npm resolver.
COPY --from=node-toolchain /usr/local/bin/node /usr/local/bin/node
COPY --from=node-toolchain /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
COPY api/scripts/install-npm.sh /usr/local/bin/install-npm.sh
RUN sh /usr/local/bin/install-npm.sh && rm /usr/local/bin/install-npm.sh

# Copy installed packages from builder
COPY --from=builder /usr/local/lib/python3.15/site-packages /usr/local/lib/python3.15/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin
RUN mv /usr/local/bin/uvicorn /usr/local/bin/uvicorn-real

# Keep OpenSSL's system/private CA selection. Exclude only retired distro
# roots, including their hashed-directory entries, and persist those exclusions.
COPY api/scripts/prune_retired_ca.py /tmp/prune_retired_ca.py
RUN python /tmp/prune_retired_ca.py && rm /tmp/prune_retired_ca.py

# Install `bifrost` CLI shim. The bifrost Python package is mounted at
# /app/bifrost/ via PYTHONPATH=/app, so `python -m bifrost` works. The shim
# below exposes that as the `bifrost` console script on PATH, matching the
# console-script entry declared in api/pyproject.toml. Workflows shell out
# to `bifrost <verb>` from worker subprocesses (see Buildfrost spec at
# Sync/Projects/buildfrost/backend-ask.md).
RUN printf '#!/bin/sh\nexec python -m bifrost "$@"\n' > /usr/local/bin/bifrost \
    && chmod +x /usr/local/bin/bifrost

# Assemble application files and generated artifacts before the final copy.
FROM runtime-base AS app-build

# Copy application code (paths relative to root context)
COPY api/src/ /app/src/
COPY api/shared/ /app/shared/
COPY api/product-updates.bundle.json /app/product-updates.bundle.json
COPY api/alembic/ /app/alembic/
COPY api/alembic.ini /app/
COPY api/bifrost/ /app/bifrost/
COPY api/bifrost.py /app/
COPY api/scripts/ /app/scripts/
COPY --chmod=644 LICENSE /app/LICENSE
COPY assets/ /app/assets/
RUN chmod -R a+rX /app/assets

# The Cloudflare control-plane adapter uploads these immutable Worker modules.
# Keep the canonical deployment source out of the API request path.
COPY deploy/cloudflare/worker/capacity.mjs deploy/cloudflare/worker/capacity-core.mjs \
     /app/artifacts/worker-capacity/cloudflare/

# Build the CLI once as an immutable image artifact. The API serves this file;
# it never packages the live source tree in a request handler.
RUN PYTHONPATH=/app python /app/scripts/build_cli_artifact.py \
      --source /app/bifrost \
      --output /app/artifacts \
      --version "${BIFROST_VERSION}"

# Compile platform source after CLI packaging, before npm adds dependency trees.
# Checked hashes preserve source-change invalidation; keep the full preload graph.
RUN python -m compileall -f --invalidation-mode checked-hash -q /app/src /app/shared /app/bifrost

# Install app compiler Node.js dependencies
COPY api/src/services/app_compiler/package.json api/src/services/app_compiler/package-lock.json* /app/src/services/app_compiler/
COPY api/src/services/app_compiler/compile.js /app/src/services/app_compiler/
COPY api/src/services/app_compiler/tailwind.js /app/src/services/app_compiler/
RUN cd /app/src/services/app_compiler && npm ci --omit=dev && npm cache clean --force

# Install app bundler Node.js dependencies (esbuild)
COPY api/src/services/app_bundler/package.json api/src/services/app_bundler/package-lock.json* /app/src/services/app_bundler/
RUN cd /app/src/services/app_bundler && npm ci --omit=dev && npm cache clean --force

# SDK package builder (esbuild) + the v2 `bifrost` SDK source it bundles. The
# SDK source of truth lives in client/src/lib/app-sdk; it is copied here so
# /api/sdk/download can bundle + serve the installable `bifrost` package without
# the client/ tree at runtime. A unit test enforces this file list stays in sync.
COPY api/src/services/sdk_package/package.json api/src/services/sdk_package/package-lock.json /app/src/services/sdk_package/
COPY api/src/services/sdk_package/build_sdk.js api/src/services/sdk_package/build_types.js api/src/services/sdk_package/tsconfig.types.json /app/src/services/sdk_package/
RUN cd /app/src/services/sdk_package && npm ci --omit=dev && npm cache clean --force
COPY client/src/lib/app-sdk/provider.tsx \
     client/src/lib/app-sdk/tables.ts \
     client/src/lib/app-sdk/transport.ts \
     client/src/lib/app-sdk/use-table.ts \
     client/src/lib/app-sdk/use-infinite-table.ts \
     client/src/lib/app-sdk/ws-client.ts \
     client/src/lib/app-sdk/execution-stream.ts \
     client/src/lib/app-sdk/use-workflow.ts \
     client/src/lib/app-sdk/use-workflow-hooks.ts \
     client/src/lib/app-sdk/files.ts \
     client/src/lib/app-sdk/use-files.ts \
     client/src/lib/app-sdk/use-user.tsx \
     client/src/lib/app-sdk/use-api-query.ts \
     client/src/lib/app-sdk/use-branding.ts \
     client/src/lib/app-sdk/use-organizations.ts \
     client/src/lib/app-sdk/branding-theme.ts \
     client/src/lib/app-sdk/brand-palette.ts \
     client/src/lib/app-sdk/bifrost-header.tsx \
     client/src/lib/app-sdk/errors.ts \
     client/src/lib/app-sdk/hosted-binding.tsx \
     client/src/lib/app-sdk/hosted-contract.ts \
     client/src/lib/app-sdk/hosted-loader.ts \
     /app/src/services/sdk_package/sdk_src/
COPY client/src/lib/app-sdk/index.v2.ts /app/src/services/sdk_package/sdk_src/index.v2.ts
COPY client/src/lib/app-sdk/index.v2.ts /app/src/services/sdk_package/sdk_src/index.ts
COPY client/src/lib/v1.d.ts /app/src/services/sdk_package/sdk_src/v1.d.ts
# Contract version stamp (read directly by Python, not bundled by esbuild) —
# see sdk_contract_version() in sdk_package/__init__.py.
COPY client/src/lib/app-sdk/sdk-contract.json /app/src/services/sdk_package/sdk_src/sdk-contract.json
RUN mkdir -p /app/artifacts/app-sdk \
    && node /app/src/services/sdk_package/build_sdk.js hosted \
      /app/src/services/sdk_package/sdk_src /app/artifacts/app-sdk/hosted-v1.js

FROM runtime-base

# Copy ownership with the artifacts so changing it does not ship a second
# copy of the application, compiled bytecode, and Node dependencies.
RUN useradd -m -u 1000 bifrost && chown bifrost:bifrost /app
COPY --from=app-build --chown=bifrost:bifrost /app/ /app/

# Create directories for workspace and temp
RUN mkdir -p /workspace /tmp/bifrost && \
    chown -R bifrost:bifrost /workspace /tmp/bifrost

# Copy shared API startup scripts. The Uvicorn shim keeps Kubernetes command
# overrides on the API allocator path without invoking the root entrypoint.
COPY api/entrypoint.sh /entrypoint.sh
COPY api/scripts/api-allocator.sh /usr/local/bin/api-allocator.sh
COPY api/scripts/uvicorn-shim.sh /usr/local/bin/uvicorn
RUN chmod 755 /entrypoint.sh /usr/local/bin/api-allocator.sh /usr/local/bin/uvicorn

# Don't switch to bifrost here - entrypoint handles user switching
# This allows the entrypoint to fix volume permissions when needed
ENTRYPOINT ["/entrypoint.sh"]

# Environment variables
ENV PYTHONPATH=/app
ENV PYTHONUNBUFFERED=1

ENV BIFROST_VERSION=${BIFROST_VERSION}

# No default CMD - let docker-compose specify the command per service
