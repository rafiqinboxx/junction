FROM node:22-bookworm-slim
ARG CODEX_VERSION=0.159.0
RUN apt-get update && apt-get install -y --no-install-recommends python3 ca-certificates git \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g @openai/codex@${CODEX_VERSION}
WORKDIR /app
COPY --chown=node:node src ./src
COPY --chown=node:node dashboard ./dashboard
COPY --chown=node:node config ./config
COPY --chown=node:node prompts ./prompts
COPY --chown=node:node tools ./tools
COPY --chown=node:node demo ./demo
RUN mkdir -p /app/.local/data /app/results && chown -R node:node /app
USER node
CMD ["python3", "-B", "tools/run.py", "--data-dir", "/app/.local/data"]
