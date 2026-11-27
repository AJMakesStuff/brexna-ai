# Node.js runs the AI CLI tools.
FROM node:22-trixie-slim AS node

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATABASE_PATH=/app/data/chat.db BREXNA_CONTAINER=1
# The container cannot use the host's CLI tools, so they are installed here.
# CLI_PACKAGES chooses which npm packages; an empty value installs none.
ARG CLI_PACKAGES="@anthropic-ai/claude-code @openai/codex @google/gemini-cli"
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && if [ -n "$CLI_PACKAGES" ]; then npm install -g $CLI_PACKAGES && npm cache clean --force; fi
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home brexna
COPY app.py personalities.py ./
COPY providers ./providers
COPY templates ./templates
COPY static ./static
RUN mkdir -p /app/data && chown brexna:brexna /app/data
USER brexna
EXPOSE 5000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/health', timeout=3)"
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "1", "--threads", "24", "--timeout", "240", "app:app"]
