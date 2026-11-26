# STORM and Co-STORM (Claude + SearXNG, local)

[STORM and Co-STORM](https://github.com/stanford-oval/storm) on Claude, searching the web
through Keenable (or a local SearXNG), with a web UI and a terminal client.

- **Round table (Co-STORM):** a moderator and a panel of AI experts discuss a topic. You
  watch, join in whenever you like, follow the mind map as it grows, and ask for a cited
  report at any point.
- **One-shot article (STORM):** STORM researches the topic from several perspectives and
  writes a cited, Wikipedia-style article in one go.

Either kind can also be shown as **visuals** instead of a wall of text (the "Output style"
choice on the New session page, or `--output visual` in the terminal): the finished article, or
each round-table report, is redrawn with an outline to jump around, and one fitting visual per
subsection: flowcharts for steps, trees for parts, concept maps for ideas that depend on each
other, tables, charts for numbers, bullets, callouts. The text stays one click away, and any
finished session can get a visual version later with "Make visual version".

A visual version can also be **published** as a web page on Cloudflare Pages and shared by its link (see
[Sharing](#sharing-as-a-web-page)).

## Setup

From a fresh clone:

```sh
uv sync                 # Python environment in .venv, from uv.lock
./storm login           # Claude subscription sign-in (or see "Model providers")
./storm serve           # builds the web UI the first time, then open http://127.0.0.1:8740
```

You need:

- **[uv](https://docs.astral.sh/uv/)**. It also installs Python 3.11 (`.python-version`) if the machine has none.
- **Node 26 or newer and [pnpm](https://pnpm.io/) 12**, for the web UI only. `./storm serve` installs its packages
  and builds it on the first run. Without them, the terminal client (`./storm chat`) still works and the browser
  shows a note about the missing UI.
- **A way to call Claude:** a Claude Pro/Max subscription (`./storm login`, or OpenCode's login if you have one) or an
  `ANTHROPIC_API_KEY` (environment, or copy `secrets.toml.example` to `secrets.toml`). `./storm auth-status` says what is set up.
- **Optional:** [podman](https://podman.io/), only for the SearXNG search provider. The default, Keenable, needs
  no account (a `KEENABLE_API_KEY` raises its limits).

First-run downloads, once each: CPU-only PyTorch during `uv sync` (a few hundred MB), the `BAAI/bge-small-en-v1.5`
embedding model (about 130 MB) when the first session starts, and the SearXNG image the first time that
provider is used. The server itself takes around ten seconds to come up (it imports PyTorch); wait for the
"ready" line.

Check it: `.venv/bin/python -m pytest`. Tests that need session folders of the earlier version (not in git) are skipped.

## Running

```sh
./storm serve                      # start SearXNG (if podman is there) and the server, then open http://127.0.0.1:8740
./storm chat "your topic"          # a round table in the terminal
./storm chat <session-id>          # attach to an existing one, also while it is open in a browser
./storm article "your topic"       # a one-shot article (--output visual also draws it, see the web UI)
./storm list                       # sessions and their status
./storm models                     # model and search providers, and the models each one offers
./storm login | logout | auth-status
```

Ctrl+C in `./storm serve` stops everything it started: the server (gracefully), the web UI's dev
server with `--dev`, and the SearXNG container. SIGTERM does the same.

The server is the only thing that runs the engines; the browser and the terminal are both
clients of it. `chat`, `article` and `list` start the server in the background if it is
not running (log: `~/.local/state/storm/log/server.log`). A session can be watched from several places at once, and
it keeps going on the server if you close the tab or leave the terminal.

In `./storm chat`: Enter lets the round table continue, typing joins in, then `/auto N`,
`/stop`, `/mindmap`, `/report`, `/usage`, `/web`, `/quit`.

## Sharing as a web page

"Share" on a finished, visual article or report publishes it as one self-contained page (no external requests,
about 150 KB) on a Cloudflare Pages project. It is meant for sending someone a link, not for a public site.

```sh
./storm publish <session-id> [--title "…"] [--show-question]    # asks first, then prints the link
./storm unpublish <session-id>
```

Set up once: in Cloudflare (Manage account → Account API tokens) create a custom token whose only permission is
**Account → Cloudflare Pages → Edit**, scoped to your account, then put it and your account id in `secrets.toml` (or
the environment) and restart the server. No zone or user permissions are needed:

```toml
CLOUDFLARE_ACCOUNT_ID = "…"
CLOUDFLARE_API_TOKEN = "…"          # CLOUDFLARE_PAGES_API_KEY works as the name too
# optional:
STORM_PAGES_PROJECT = "storm-shares"          # created the first time you publish
STORM_PUBLISH_BASE_URL = "https://r.example.com"   # if you serve the project on your own domain
```

- **Where it lives:** `https://<project>.pages.dev/r/<20 random hex digits>/`. Nothing links to it and the site
  root lists nothing; every response carries `X-Robots-Tag: noindex` and `robots.txt` disallows everything. So it is
  private by link: anyone who has the link can read it.
- **What is on the page:** the title, the visuals, the original text of every section, and the title and link of each
  cited source. The question the article answers is shown only if you tick "Show the question". Never the prompts,
  searches, model calls, passages kept from the sources, or session details. The dialog shows the page itself, as
  it would be published, before you confirm.
- **Safety:** model-written text is escaped, the page's Content-Security-Policy forbids every network request, and
  source links are only ever `http(s)`.
- **Updating and unpublishing:** "Update the page" keeps the same link. A Pages deployment replaces the whole site, so
  each publish or unpublish redeploys every live page (they are kept in the `publication` table exactly as published).
  Cloudflare's free plan allows 500 deployments a month, so a publish or unpublish costs one.
- **Unpublishing replaces the page with a small "taken down" notice and deletes the older deployments.** The address
  is deliberately not removed: when a path simply disappears from a deployment, Cloudflare keeps serving the last copy it had,
  and its cache cannot be purged for `pages.dev` (found by testing against the real service). A tombstone stays in every
  later deployment. Publishing again later revives the same link.
- **A deploy is only reported done once the page itself has been fetched** (and unpublishing, once the page is gone). Pages
  accepts a file stored under a wrong hash and then serves 404s for it; this is how that would show.
- A published session cannot be deleted until it is unpublished.

## Where things are kept

| What | Where |
|---|---|
| Everything about every session | one SQLite database, `~/.local/share/storm/storm.db` (`STORM_DB`) |
| Logs: the server, the engines' stage timings | plain files in `~/.local/state/storm/log/` (`STORM_LOG_DIR`) |
| Model responses already paid for | `~/.storm_local_cache/` (a cache: deleting it only costs tokens) |

The database is normalized, and both kinds of session are stored the same way: a session
is a conversation that starts with your turn (the topic). A round table continues it
turn by turn; an article has that one user turn, its research in one thread per
perspective, and the outline and article as documents. A round table's reports are
documents too.

- **What was said:** `thread`, `turn`, `participant` (you, the moderator, the experts,
  STORM's perspectives).
- **What was found:** `page` and `passage` are shared by all sessions: a page is stored
  once by its canonical URL (scheme/host case, default ports, dot segments, escape
  case, parameter order and tracking parameters, and the fragment do not make a page
  different; path and query case, trailing slashes and `www.` do, and hash routes like
  `#/path` are kept), and each distinct passage once per page. A session's `evidence` is
  a page's passages found for one `question` and `query`; turns record the queries they
  ran and the evidence they read.
- **What was written:** `document` (outline or article, draft or final, and for a
  round-table report the turn it was written at) and `document_citation` (each `[n]`).
- **The visual version of a document:** `visual` (one per article or report), `visual_section`
  and `visual_block` (one per subsection: its format, the format's JSON, and the subsection's
  own text). Its `[n]` citations are the document's own.
- **Published pages:** `publication` (a document's page as published, its link, title and when).
- **The round table's mind map:** `mind_map_node`, `mind_map_evidence`.
- **What ran:** `job` (every warm start, turn, report and article run, with its outcome,
  error and search warning) and `llm_call`, `llm_message`, `llm_output`: every model call
  with the messages sent, what came back, tokens and timing. A session's status, topic
  and token use are computed from these, not stored.

The schema is in `storm_server/store/models.py` (SQLAlchemy 2), migrated with Alembic
(`storm_server/store/migrations/`) when the server starts. Before a pending migration the
database is copied next to itself (`storm.db.bak-<from>-before-<to>`), foreign keys are off
while it runs (SQLite rebuilds tables, and with them on that deletes the rows of tables that
cascade from them), and a migration that leaves any table with fewer rows is refused. Session folders from the
earlier version are imported on start, with the model calls in their logs, and moved
to `sessions.imported/`.

Upstream STORM reads and writes its stages as files, so an article run works in a
temporary scratch folder: finished stages are written there from the database before
the run and each stage is imported right after it; the folder is deleted afterwards.

A session runs one job at a time (a warm start, a turn, autoplay, a report, a STORM run);
different sessions run in parallel. Set `STORM_MAX_PARALLEL_SESSIONS` to cap that if the
Claude rate limit becomes a problem. A STORM run that stops early (error, plan limit,
server restart, Stop) resumes from the last finished stage.

## Model providers

Models are picked per session as `provider/model` (the New-session page lists every model
of every provider that is set up; `./storm models` does the same). The strong and the
fast model may come from different providers.

| Provider | Id | Set up by | Billing |
|---|---|---|---|
| Claude subscription | `anthropic-subscription` | OpenCode's Claude login, or `./storm login` for a private one | Your plan |
| Anthropic API | `anthropic-api` | `ANTHROPIC_API_KEY` (environment or `secrets.toml`); via LiteLLM | Per token |
| OpenAI API | `openai` | `OPENAI_API_KEY`; via LiteLLM (untested) | Per token |

Each provider lists its models from its own API (cached for 10 minutes, with a built-in
list if that fails). Providers live in `storm_server/providers.py`; adding one is one
class. A bare model name such as `claude-sonnet-5-5` (older sessions,
`COSTORM_STRONG_MODEL`) goes to the first Claude provider that is set up, or the one
`COSTORM_AUTH=oauth|api-key` names.

## Web search

Search is chosen per session as well (New-session page, or `--search`):

| Provider | Id | How it works |
|---|---|---|
| Keenable (default) | `keenable` | Search, then one batched read of the top pages. With `KEENABLE_API_KEY` (environment or `secrets.toml`) your organization's limits apply; without it, the keyless endpoints (1,000 searches an hour per IP, and Keenable logs the queries). |
| SearXNG | `searxng` | The container `./storm serve` starts (`searxng/settings.yml`, made from `storm_server/searxng-settings.yml` with a random secret key on first start; `SEARXNG_URL`). Each result page is fetched directly. It scrapes public engines, which block it when STORM sends bursts; Bing, Yahoo, Mojeek and Google are enabled so that one blocked engine still leaves results. |

Either way the retriever (`storm_server/search.py`) drops lines of model output that are
not queries, throttles searches per provider across all sessions, and keeps each
result's snippet plus the three passages of the page most relevant to the query. Searches
that find nothing are reported on the session (a warning in the UI and the terminal); a
STORM run whose research found no sources at all stops with an error instead of writing
an article from nothing, and resuming it researches again. `STORM_SEARCH` sets the default.

### The Claude subscription

The subscription path does not go through LiteLLM: LiteLLM always authenticates with
`x-api-key` and has no notion of OAuth tokens. `anthropic_oauth.py` does the
authorization-code/PKCE sign-in and the token rotation, `anthropic_lm.py` calls
`/v1/messages` with the bearer token and the request shape a subscription requires
(OAuth beta headers, Claude Code user agent, billing block, identity block). It is a
drop-in for `knowledge_storm.lm.LitellmModel`.

The credential is shared with OpenCode rather than copied: Anthropic invalidates the
old refresh token on every rotation, so whichever side refreshes writes the new pair
back where the other looks (`~/.local/share/opencode/opencode.db`, overridable with
`COSTORM_OPENCODE_DB`). `./storm login` instead stores a private credential in
`~/.costorm/anthropic_oauth.json`, mode 600 (`COSTORM_OAUTH_DIR`), which then takes
precedence; `./storm logout` removes it and falls back to OpenCode's.

Two model quirks are negotiated once per model from Anthropic's own error replies and
then remembered for the run: how to switch thinking off (`disabled` on Haiku 5.5,
`between_tools` on Sonnet 5.5 — a thinking block would otherwise eat a 300-token
budget), and that `temperature` is refused unless it is the default.

Every `COSTORM_*` variable can also be given as `STORM_*`.

## Pieces

| Part | What | Where |
|---|---|---|
| Engines | upstream [`knowledge-storm`](https://pypi.org/project/knowledge-storm/) 1.1.1 from PyPI, unchanged, pinned exactly | `pyproject.toml`, `uv.lock` |
| Server | FastAPI: REST commands, server-sent events, the built UI; `127.0.0.1:8740` | `storm_server/app.py`, `STORM_PORT` |
| Sessions | jobs and events per mode | `storm_server/{manager,session,costorm_session,storm_session}.py` |
| Storage | SQLite through SQLAlchemy 2, Alembic migrations | `storm_server/store/` |
| Terminal client | the same API as the browser | `storm_server/cli.py` |
| Web UI | Vite + React + MUI, built into `storm_server/static/` | `web/` |
| Sharing | one self-contained HTML page per share, deployed to one Cloudflare Pages project by direct upload (the steps `wrangler pages deploy` takes, without Node) | `storm_server/publish.py`, `storm_server/publish/` |
| Visual output | one model call per section picks a format per subsection; every reply is validated (citations, numbers found in the text and the sources, every subsection covered); the UI draws each format | `storm_server/visual.py`, `web/src/components/visual/` |
| Models | defaults: Claude Sonnet 5.5 for answers, writing and outlines; Claude Haiku 5.5 for turn-taking, the mind map and STORM's research conversations | `storm_server/providers.py`; `COSTORM_STRONG_MODEL`, `COSTORM_FAST_MODEL`, or per session |
| Search | Keenable, or SearXNG on `127.0.0.1:8888` (podman, container `storm-searxng`) | `storm_server/search.py`, `STORM_SEARCH`, `KEENABLE_API_KEY`, `SEARXNG_URL` |
| Embeddings | `BAAI/bge-small-en-v1.5` on CPU for both engines (Anthropic has no embeddings API) | `COSTORM_EMBEDDER` |

Responses are cached on disk: `~/.storm_local_cache` (LiteLLM, API-key path) and
`~/.storm_local_cache/anthropic_oauth` (subscription path, `COSTORM_LM_CACHE`).

## Development

```sh
uv sync                               # .venv from uv.lock; PyTorch comes from the CPU-only index

.venv/bin/python -m pytest            # server and terminal client, with fake engines
./storm serve --dev                   # reloads on Python changes, and starts the web UI's dev server
                                      # (Vite, hot reload) on http://localhost:5174, proxying /api to the server
cd web && pnpm test && pnpm build     # reducer tests; build into storm_server/static/ (rebuild after UI changes
                                      # when using plain `./storm serve`)
```

The design is in `docs/web-ui-design.md`.

## License

[GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0-only). If you run a modified version of this as a
service that other people use over a network, the AGPL requires you to offer them its source.

It builds on other people's software under their own licenses: [STORM and Co-STORM](https://github.com/stanford-oval/storm)
(Stanford OVAL, MIT) is installed from PyPI as `knowledge-storm`, and [dagre](https://github.com/dagrejs/dagre) (MIT) is
included in every published page and kept, with its license, in `storm_server/publish/`.
