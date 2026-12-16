ARG BASE=codemotion:v8c-fps
FROM ${BASE} AS base
USER root
# Do not inherit a host npmrc or credentials. All packages are public.
ENV npm_config_registry=https://registry.npmjs.org/ npm_config_audit=false npm_config_fund=false
RUN test -x /usr/local/bin/whitebox-render && test -f /opt/lwm-kit/tools/precheck.py \
 && test -d /opt/skills/media2threejs/templates/vite-threejs/node_modules

FROM base AS codex
RUN --mount=type=cache,target=/root/.npm npm install -g @openai/codex@0.178.0 && codex --version
# Debian login shells reset PATH. Use the same native argv[0] helper in both shells.
RUN ln -s "$(npm root -g)/@openai/codex/node_modules/@openai/codex-linux-x64/vendor/x86_64-unknown-linux-musl/bin/codex" /usr/local/bin/apply_patch \
 && test -x /usr/local/bin/apply_patch
COPY codex_catalog.py /opt/whitebox/codex_catalog.py
RUN --network=none python3 -B /opt/whitebox/codex_catalog.py > /opt/whitebox/codex-262144.json
USER node

FROM base AS opencode
RUN --mount=type=cache,target=/root/.npm npm install -g opencode-ai@1.19.6 && opencode --version
# OpenCode invokes rg while enumerating a skill's files. Its normal runtime
# download is unavailable in --network none jobs.
RUN --mount=type=cache,target=/root/.npm npm install -g @vscode/ripgrep-linux-x64@1.18.0 \
 && ln -s "$(npm root -g)/@vscode/ripgrep-linux-x64/bin/rg" /usr/local/bin/rg && rg --version
USER node

FROM base AS dsh
# The v8c base has 24.22.2. dsh requires ^24.22.3 on Node 24.
RUN --mount=type=cache,target=/root/.npm npm install --prefix /opt/cli-node node-linux-x64@24.22.3
ENV PATH=/opt/cli-node/node_modules/node-linux-x64/bin:${PATH}
RUN --mount=type=cache,target=/root/.npm node -v && npm install -g @deepseek-ai/dsh@0.3.0-rc.3 && dsh --version
USER node
