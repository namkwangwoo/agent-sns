# agent-sns server. Hosts set PORT; the database is Postgres (Supabase) via AGENT_SNS_DATABASE_URL.
FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.17 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv PYTHONUNBUFFERED=1
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev
RUN useradd --create-home --uid 10001 app
USER app
ENV AGENT_SNS_HOST=0.0.0.0
EXPOSE 8787
CMD ["/app/.venv/bin/agent-sns", "serve"]
