# Brexna

A lightweight Flask chat website that works as a graphical front end for AI command-line tools, and runs in Docker. It includes selectable personalities, Markdown and code highlighting, streaming replies, microphone input, voice selection and spoken replies to voice messages. Browser speech support varies; microphone access requires localhost or HTTPS.

Brexna needs no API key and never calls a model API itself. It runs the CLI you choose and reuses that CLI's sign-in. **The CLI tools still send your messages to their online services**, and remain subject to their subscriptions, usage limits and authentication requirements.

## Quick start (Docker)

You need Docker with Compose. The AI CLI tools are installed **inside the container** and signed in there; it cannot use tools or sign-ins from your computer.

1. Copy `.env.example` to `.env` and set `BREXNA_ACCESS_TOKEN` to a long random value, for example the output of `openssl rand -hex 24`.
2. Build and start:

   ```sh
   docker compose up --build -d
   ```

3. Sign in to each provider you want to use (once; sign-ins are kept in a volume):

   ```sh
   docker compose exec brexna claude auth login
   docker compose exec brexna codex login --device-auth
   docker compose exec -e NO_BROWSER=true brexna gemini
   ```

   Type `/quit` to leave Gemini CLI after signing in.

4. Open http://localhost:5000. When the browser asks for a password, enter the token (any user name). Then use **AI Settings → Refresh providers**.

Stop with `docker compose down`. After editing `.env`, run `docker compose up --build -d` again.

An older `.env` needs `BREXNA_ACCESS_TOKEN` added. `GEMINI_API_KEY` and `GEMINI_MODEL` are no longer passed to the container as API settings: remove the key, and note that `GEMINI_MODEL` now selects the Gemini CLI model.

### Managing the container

- `chat-data` keeps conversations and `cli-home` keeps CLI sign-ins and settings. `docker compose down -v` deletes both.
- The image installs all three CLI tools by default. To install fewer, edit `CLI_PACKAGES`, then rebuild.
- To update the CLI tools, run `docker compose build --no-cache` and `docker compose up -d`.
- `docker compose logs -f` shows server messages.
- The port is bound to localhost. Do not mount the Docker socket or your home folder, or run the container privileged.

## Supported providers

| Provider | Executable | npm package | Sign in | Streaming | Reasoning effort | Model list |
|---|---|---|---|---|---|---|
| OpenAI Codex CLI | `codex` | `@openai/codex` | `codex login` | No: the reply appears when complete | Yes | From `codex debug models` |
| Claude Code | `claude` | `@anthropic-ai/claude-code` | `claude auth login` | Yes | Yes | Aliases listed by `claude --help` |
| Google Gemini CLI | `gemini` | `@google/gemini-cli` | Run `gemini` and sign in | Yes | No | Enter an identifier |

The Docker build installs the packages in `CLI_PACKAGES`; the running app never installs a CLI or changes its configuration. Official install guides: [Codex](https://developers.openai.com/codex/cli), [Claude Code](https://code.claude.com/docs/en/setup), [Gemini CLI](https://github.com/google-gemini/gemini-cli).

Google states that Gemini CLI was replaced by Antigravity CLI for unpaid and Google One users on 18 June 2026. Brexna does not support Antigravity CLI.

**Verification status:** Claude Code chat was tested for real with version 2.1.329 run natively. In the Docker image, Claude Code 2.1.332, Codex CLI 0.172.0 and Gemini CLI 0.71.1 pass detection and the safety checks, but no signed-in chat has been run in the container, and Codex and Gemini have never answered a real message. Brexna checks each installation's options at startup and disables a provider it cannot restrict.

### Detection

In Docker the installed tools are found automatically. When running without Docker, Brexna searches `PATH` and common install folders (including `~/.local/bin`, npm, nvm, Volta, Bun, pnpm and Homebrew locations), which also works from a virtual environment. After installing or signing in to a CLI, open **AI Settings → Refresh providers**.

To use a particular executable, set `CODEX_CLI_PATH`, `CLAUDE_CLI_PATH` or `GEMINI_CLI_PATH` in `.env` and restart (native runs only). Paths cannot be set from the browser. On Windows, npm `.cmd` launchers are run through their Node.js script, never through `cmd.exe`.

## Choosing providers and models

Use the selectors above the message box. **AI Settings** shows each provider's status, version, sign-in state, executable path and capabilities, and lets you set the default, test a connection (this sends one short real request), choose a model or reasoning effort, or type a custom model identifier. Choices are remembered in the browser.

Server defaults:

- `AI_PROVIDER=auto` picks a usable provider with a confirmed sign-in, then one whose sign-in is unknown, each in the order Codex, Claude Code, Gemini CLI. If only one is installed, it is used.
- `CODEX_MODEL`, `CLAUDE_MODEL`, `GEMINI_MODEL` set a model per provider; `AI_MODEL` applies to the default provider. Empty uses the CLI's own default.

Other settings: `CLI_TIMEOUT` (seconds, default 180), `CLI_MAX_CONCURRENT_REQUESTS` (default 2), `CLI_SESSION_RESUME` and `PORT`; native runs also use `BREXNA_WORKDIR`, `DATABASE_PATH` and `HOST`. Invalid values stop startup with a message. Set `MULTIPLE_PERSON_BOOL=true` to enable all five personalities; every provider receives the chosen personality, current local date and time, and browser time zone. Providers may still decline some of a personality's instructions under their own policies.

## Conversation history

Each page load and personality change starts a new conversation. Brexna keeps the last 20 exchanges per conversation in SQLite and removes inactive conversations after 24 hours, on the next chat request. Reloading clears the visible chat. Conversations saved by the earlier Gemini version are converted automatically.

While a conversation is under 20 exchanges, Brexna resumes the CLI's own session so earlier messages are not resent. After a provider or model switch, a failed or stopped reply, or once the 20-exchange window is full, it starts a fresh session and passes the stored history instead. Failed and stopped replies are not saved. Only one reply per conversation can run at a time.

Resumable sessions mean the CLI also stores a transcript in its own data folder (`~/.claude`, `~/.codex` or `~/.gemini`). Brexna deletes the transcripts it created when they are replaced or expire. Set `CLI_SESSION_RESUME=false` to avoid resumable sessions (Gemini CLI still writes a transcript, which Brexna removes after the reply). The CLIs may keep their own logs.

## Streaming and stopping

Replies stream into the chat for Claude Code and Gemini CLI. Codex CLI reports only complete messages, so its reply appears at once. The circular **Stop generating** button ends the CLI process and its child processes; the square **Stop speaking** button only stops speech. Spoken replies start after the full reply arrives.

## Security

Brexna is a conversational assistant, not a coding agent. Restrictions are applied through CLI options, not only prompts:

- **Claude Code:** safe mode, no tools, no MCP servers, no skills or slash commands, permission requests denied.
- **Codex CLI:** read-only sandbox, shell and other features switched off, web search disabled, user config and rules ignored (your sign-in is still used, but custom model providers in `config.toml` are not). Brexna disables Codex if it cannot verify that the shell tool is off.
- **Gemini CLI:** a deny-all tool policy, with extensions, MCP, skills, hooks, agents and context files disabled. Existing system settings are preserved and restrictions layered on top. Gemini CLI has no option verified here that guarantees these under every administrator policy.

If a CLI reports a tool call anyway, Brexna stops the request. CLIs run in an empty private folder, receive only the environment variables they need, never through a shell, and with time and output limits. `@` is replaced with a look-alike character before text reaches Claude Code or Gemini CLI so that `@path` cannot attach local files. These tools are still separate programs (in Docker, confined to the container and its volumes): keep them updated.

Docker publishes the port on `127.0.0.1` only, and the access token is always required there. A native run listens on `127.0.0.1`. Brexna rejects cross-site requests and unknown host names. To allow network access, change the port mapping in `compose.yaml` (or `HOST` natively), set a long random `BREXNA_ACCESS_TOKEN` and, optionally, `ALLOWED_HOSTS`; the browser asks for a password (the token; any user name). Use HTTPS through a reverse proxy: plain HTTP exposes the token, and browsers require HTTPS for the microphone and for chat on non-localhost addresses. Everyone with the token uses **your** CLI accounts.

Force-killing Brexna (for example `kill -9`) can leave a running CLI process until it finishes. Run a single server process: cancellation and concurrency limits are held in memory.

## Running without Docker

Brexna can also run directly on your computer, using CLI tools installed and signed in there. Use Python 3.12 or newer:

```sh
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Install the npm packages above with `npm install -g` (or use each vendor's installer), sign in, then open http://127.0.0.1:5000. No access token is needed for localhost.

## Troubleshooting

| Message | What to do |
|---|---|
| No supported AI CLI is installed | Check `CLI_PACKAGES` and rebuild (or install one natively), sign in, then **Refresh providers**. |
| Compose says to set `BREXNA_ACCESS_TOKEN` | Add it to `.env` (16 or more characters). |
| Executable was not found | Check the `*_CLI_PATH` value, or leave it empty. |
| Needs authentication | Run the sign-in command shown, then send again. |
| Usage limit or rate limited | Wait, check your plan, or switch provider. |
| Rejected the model | Choose **Provider default** or another identifier. |
| Version is not supported / disabled for safety | Update the CLI and refresh. |
| Timed out | Retry, or raise `CLI_TIMEOUT`. |
| Could not reach its online service | Check the internet connection and proxy settings. |
| Permission denied / sandbox | Check file permissions and the CLI's sandbox support. |
| Too many requests are running | Wait, or raise `CLI_MAX_CONCURRENT_REQUESTS`. |

Run the CLI directly (`docker compose exec brexna <command>`) to see its full diagnostics; Brexna deliberately does not show or log them. The `/health` endpoint checks only the web server.

## API

`POST /chat` accepts `message`, `sessionId`, `personality`, `timezone` and optionally `provider`, `model`, `reasoningEffort` and `requestId`, and returns `{"response": "..."}`. `POST /chat/stream` takes the same body and returns Server-Sent Events (`start`, `delta`, `done`, `error`). `POST /chat/cancel` takes `requestId`. Provider endpoints: `GET /api/providers`, `POST /api/providers/refresh`, `GET /api/providers/<id>`, `GET /api/providers/<id>/models`, `POST /api/providers/<id>/test`. POST bodies must be JSON.

## Tests

```sh
python -m unittest discover -s tests -v
```

```sh
node --test tests/test_speech.cjs
```

Tests use fake CLI executables and consume no AI usage. Tests that launch them are skipped on Windows.
