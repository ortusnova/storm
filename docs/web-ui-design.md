# Web UI for Co-STORM and STORM: design

Status: implemented · 2026-11-23

## 1. Goal

A local web app, used in the browser, that replaces the terminal loop in
`costorm_cli.py`:

- **Round table (Co-STORM)**: an ongoing session. Watch the experts and the moderator,
  join in at any turn, see the mind map grow, and ask for a cited report whenever you like.
- **One-shot article (STORM)**: a "simplified" session. You give a topic, it runs the
  real upstream `STORMWikiRunner` once, and you get back an article with its outline,
  sources and research conversations. It runs as a single turn with nothing to steer.

Both kinds appear in one session list, use the same page layout, and share the same
models, search and credentials.

**The server is the only thing that runs the engines.** The web UI and the CLI are both
just frontends: they send commands to the server and watch the same event stream. A
session open in the terminal and in a browser at the same time shows the same turns
live in both.

Out of scope for now: more than one user, logins in the browser (`./storm login` runs
locally, see 2.7), streaming text token by token, hosting it anywhere other than
`127.0.0.1`, and "continue a STORM article as a round table".

## 2. Architecture

```
 Browser (storm/web: Vite + React 19 + MUI 9)      Terminal (./storm chat / article)
        │                                                  │
        └──────── REST: commands, snapshots · SSE: progress, turns, mind map ─┘
                                   ▼
 FastAPI (storm/storm_server/app.py) ── uvicorn, 127.0.0.1:8740, serves the built UI as well
   │
   ├─ SessionManager ── live sessions in memory, loads from disk on demand, one job per session
   │     ├─ CoStormSession ─ CoStormRunner   (warm_start / step / generate_report)
   │     └─ StormSession   ─ STORMWikiRunner (curation → outline → article → polish)
   │
   └─ core.py  (taken out of costorm_cli.py)
         LocalEncoder · SearXNGPageRM · resolve_auth · LM config builders · usage tracking
                 │
                 ▼
   knowledge_storm (storm/upstream, editable) · Anthropic (OAuth or API key) · SearXNG :8888
```

### 2.1 Refactor first: `core.py`

`costorm_cli.py` currently mixes reusable parts with the terminal loop. Move these into
`storm_server/core.py` without changing how they behave:

| Moves to `core.py` | Notes |
|---|---|
| `LocalEncoder` + the `costorm_engine.Encoder` patch | applied when `core` is imported |
| `_chunk`, `SearXNGPageRM` | used unchanged by both engines (STORM's `Retriever` accepts the same dicts) |
| `resolve_auth`, `load_secrets` | raise an exception instead of calling `sys.exit`, so the server can show the message |
| `build_costorm_lm_config` (today's `build_lm_config`) | |
| **new** `build_storm_lm_config` | `conv_simulator_lm`, `question_asker_lm` → fast model; `outline_gen_lm`, `article_gen_lm`, `article_polish_lm` → strong model (the same split as upstream's 4o-mini/4o example) |
| `save_session`, `load_session`, `slugify` | session file format unchanged, so existing CLI sessions load as they are |
| usage tracking | per session instead of the module-level `USAGE_TOTALS` (see 2.5) |

The terminal loop is then rewritten as an HTTP client of the server (2.7).

STORM's `StormInformationTable` loads its own `SentenceTransformer("paraphrase-MiniLM-L6-v2")`.
We patch it to use `LocalEncoder` as well, so only one embedding model is downloaded and
held in memory.

### 2.2 Sessions, jobs and threads

- **Session** = one research exploration: one topic, a row in the database (2.6). Ids
  read like `20261123-2013-the-cornish-language-revival`; sessions of the earlier,
  folder-based version kept theirs when they were imported.
- **Job** = one thing you've asked a session to do, which takes seconds to minutes. It
  runs on a worker thread (`asyncio.to_thread`): the engines block and start their own
  thread pools, so the event loop must not wait on them directly.
  - Co-STORM jobs: `warm_start`, `step` (one more turn), `message` (`step(user_utterance)` then `step()`, as the CLI does), `autoplay(n)`, `report`.
  - STORM job: `run` (all stages, or only the missing ones; see 2.4).
- **One job per session at a time.** A conversation can only grow one turn at a time.
  If a command arrives while that session is busy, from any frontend, it gets
  `409 Busy`, and the frontend shows what is already running. Different sessions don't
  wait for each other: they run in parallel. If they hit the subscription's rate limit,
  the session that hit it goes to `limited` (2.5). An optional cap,
  `STORM_MAX_PARALLEL_SESSIONS`, is off by default; when set, extra jobs wait as `queued`.
- **Stopping.** We can't interrupt an LLM call halfway. `stop` sets a flag that the
  session checks between turns (autoplay) or between stages (STORM). The UI says
  "stopping after this turn".
- **Saving.** After every completed Co-STORM turn, the new turns, evidence, panel and
  mind map are written in one transaction. If the server restarts, you lose at most the
  turn that was in progress.
- **Live state in memory.** Runners are built on a session's first job and kept; snapshots
  are made from the last saved state, never from a runner a worker thread may be changing.
  (Dropping idle runners is left for later; a few sessions fit easily in memory.)

### 2.3 Turning engine callbacks into events

Each session has an `EventBus`:

- The engine callbacks run on worker threads. They call
  `bus.publish(event)` → `loop.call_soon_threadsafe(...)`.
- Every event has a session-local `seq` number. The last 1,000 events are kept in memory,
  so a reconnecting browser can catch up (`Last-Event-ID` / `?after=seq`). If it has
  fallen further behind than that, it gets `resync` and fetches a new snapshot.
- Several browser tabs can each have their own subscriber queue.

Callback → event mapping:

| Engine callback | Event |
|---|---|
| Co-STORM `on_turn_policy_planning_start` | `progress {step:"planning", text:"Choosing who speaks next"}` |
| `on_expert_action_planning_start` | `progress {step:"planning"}` |
| `on_expert_information_collection_start/end(info)` | `progress {step:"searching"}` / `{step:"read", count}` |
| `on_expert_utterance_polishing_start` | `progress {step:"writing"}` |
| `on_mindmap_insert_start/end`, `on_mindmap_reorg_start` | `progress {step:"mindmap"}` |
| `on_warmstart_update(message)` | `progress {step:"warmstart", text: message}` |
| after `step()` returns | `turn`, `mindmap`, `usage` |
| STORM `on_identify_perspective_end(perspectives)` | `storm.perspectives` |
| `on_dialogue_turn_end(dlg_turn)` | `storm.dialogue` (the callback isn't told which perspective the turn belongs to, so it's shown as a live feed; the grouped view comes from `conversation_log.json` after research) |
| `on_direct_outline_generation_end` / `on_outline_refinement_end` | `storm.outline {draft: true/false}` |
| (no callback upstream) article generation / polishing | the server sends `status {phase}` itself around each stage |

### 2.4 STORM as a one-shot session

We don't call `runner.run()` directly. The session calls the four `run_*_module` steps
itself (the same order `run()` uses), which lets it:

1. send a `status {phase}` event at each stage boundary (`perspectives → research → outline → article → polish`);
2. check the stop flag between stages;
3. **pick up where it left off** after a crash, restart or stop: a re-run skips the stages
   already stored.

STORM only reads and writes stage results as files, under `output_dir/<topic_dir>/`. Each
run gets a temporary scratch folder as `output_dir`: finished stages are written there
from the database first (STORM's `_load_*_from_local_fs` helpers read them back), and each
stage's output (`conversation_log.json`, the outlines, `storm_gen_article.txt` with
`url_to_info.json`, `storm_gen_article_polished.txt`) is imported right after the stage.
The folder is deleted when the run ends.

Seen through the shared session model, a STORM session has a timeline of exactly two
items: your topic, and one `article` item that holds the outline, references and research.

### 2.5 Usage, credentials, errors

- **Usage.** Each session keeps its own running totals in a registry keyed by session id.
  This avoids the attribute problem the CLI comment warns about: Co-STORM's `to_dict()`
  reads `.kwargs` from every attribute. Totals are collected after every job and sent as
  a `usage` event.
- **Credentials.** `GET /api/health` reports the credential in use, how long the access
  token stays valid, whether an API key is set, and whether SearXNG is reachable. If
  there's no credential, the UI shows a banner telling you to run `./storm login`.
- **Errors.** `AnthropicSubscriptionError` → session `status: "limited"` (it's saved and
  can be resumed later). `OAuthError` → `status: "auth_error"`. Anything else →
  `status: "error"` with the message; Co-STORM sessions stay usable, because the last
  completed turn has been saved.

### 2.6 Storage

All session data is in one SQLite database (`~/.local/share/storm/storm.db`), through
SQLAlchemy 2 with Alembic migrations (`storm_server/store/`); logs are plain files in
`~/.local/state/storm/log/`. The model is normalized and the same for both kinds of
session: a conversation that starts with the user's turn, research threads, evidence
(passages of shared, canonically identified pages, found for a question and query),
documents with their citations, the round table's mind map, and every job with its
model calls (messages, outputs, tokens). Status, topic and token use are computed from
those rows. See `storm_server/store/models.py` and the README.

Only the server writes to the database. Because every frontend goes through it, two
frontends can't overwrite each other, so no locks beyond SQLite's are needed.

### 2.7 The CLI as a frontend

`./storm` is a thin client: it uses the same REST routes and SSE stream as the browser,
and prints what it receives.

| Command | What it does |
|---|---|
| `./storm serve` | start SearXNG if needed, then the server (as `./costorm` does today) |
| `./storm chat "topic"` | new round-table session; the same loop as today's CLI (Enter, type to join in, `/mindmap`, `/report`, `/usage`, `/quit`) |
| `./storm chat <id>` | attach to an existing session, including one that is open in a browser |
| `./storm article "topic"` | one-shot STORM run, prints stage progress, then writes the article path |
| `./storm list` | sessions, with their status |
| `./storm login` / `logout` / `auth-status` | local only: they sign in to Claude and never touch sessions |

If the server isn't running, `chat`, `article` and `list` start it in the background
first, so the terminal works as easily as it does today. `/save` goes away: the server
saves after every turn. `/quit` only detaches the terminal; the session stays on the
server.

## 3. HTTP API

All routes are under `/api`, bound to `127.0.0.1`, with no auth (the server is local only).

| Method & path | Body | Result |
|---|---|---|
| `GET /health` | | `{auth, searxng, models}` |
| `GET /config` | | defaults for the New-session page |
| `GET /providers` | | model providers, whether each is set up, and their models |
| `GET /sessions` | | `SessionSummary[]`, newest first |
| `POST /sessions` | `{mode, topic, options?}` | `201 SessionSummary`; starts `warm_start` (costorm) or `run` (storm) right away |
| `GET /sessions/{id}` | | `Snapshot` (includes `seq`) |
| `DELETE /sessions/{id}` | | `204`; refused while a job is running |
| `POST /sessions/{id}/step` | | `202` next round-table turn |
| `POST /sessions/{id}/messages` | `{text}` | `202` you join in; an expert answers |
| `POST /sessions/{id}/autoplay` | `{turns: 1..20}` | `202` |
| `POST /sessions/{id}/stop` | | `202` stop after the current turn or stage |
| `POST /sessions/{id}/report` | | `202` reorganise mind map + write report |
| `POST /sessions/{id}/resume` | | `202` STORM: run the stages that are missing |
| `GET /sessions/{id}/report.md` | | latest report / article as a Markdown download |
| `GET /sessions/{id}/events?after=seq` | | `text/event-stream` |

Co-STORM-only routes return `400` for STORM sessions, and the other way round. Busy
sessions return `409 {job}`.

## 4. Data model (shared TypeScript types, `web/src/types.ts`)

```ts
type Mode = 'costorm' | 'storm';
type Status = 'idle' | 'queued' | 'running' | 'stopping' | 'done'
            | 'limited' | 'auth_error' | 'error' | 'interrupted';

interface SessionSummary {
  id: string; mode: Mode; topic: string; created: string; updated: string;
  status: Status; error: string | null; turnCount: number; hasReport: boolean; job: Job | null;
}

interface Source { id: number; url: string; title: string; description: string; snippets: string[] }

interface Turn {
  index: number;
  role: string; roleDescription: string;
  kind: 'Original Question' | 'Information Request' | 'Potential Answer' | 'Further Details' | string;
  speaker: 'guest' | 'moderator' | 'expert';       // derived, used for colour/avatar
  phase: 'briefing' | 'discussion';                 // briefing = warm-start turns
  markdown: string;                                 // citations are [n], n = Source.id
  citations: number[];
  queries: string[];
  retrieved: number;                                // how many passages it read
}

interface MindMapNode { name: string; sources: number[]; children: MindMapNode[] }

interface Job { op: string; phase?: string; progress?: string; turnsLeft?: number }

interface CoStormSnapshot extends SessionSummary {
  mode: 'costorm'; seq: number; job: Job | null;
  experts: { name: string; description: string }[];
  turns: Turn[]; mindMap: MindMapNode; sources: Record<number, Source>;
  report: { markdown: string; atTurn: number } | null;
  usage: Record<string, { prompt_tokens: number; completion_tokens: number }>;
}

interface StormSnapshot extends SessionSummary {
  mode: 'storm'; seq: number; job: Job | null;
  phase: 'perspectives' | 'research' | 'outline' | 'article' | 'polish' | 'done';
  perspectives: string[];
  research: { perspective: string; dialogue: { question: string; answer: string; queries: string[] }[] }[];
  outline: string | null; draftOutline: string | null;
  article: { markdown: string; sources: Record<number, Source> } | null;
  usage: CoStormSnapshot['usage'];
}

type Snapshot = CoStormSnapshot | StormSnapshot;
```

Citations: after Co-STORM adds a turn to the mind map, the `[n]` numbers in the turn text
are the knowledge base's `citation_uuid`s, so `knowledge_base.info_uuid_to_info_dict`
gives the `sources` table directly. A turn's citations can be matched against
`MindMapNode.sources`, which lets clicking a turn highlight the mind-map nodes it fed,
and clicking a node highlight the turns behind it.

SSE events (implemented in `web/shared/types.ts` and `web/shared/reducer.ts`):
`status`, `job_end`, `progress`, `usage`, `resync`; Co-STORM: `turn`, `sources` (only the
new ones), `mindmap`, `experts`, `report`; STORM: `storm.phase`, `storm.perspectives`,
`storm.dialogue` (with its index), `storm.research`, `storm.outline`, `storm.article`.
Each one is `{seq, type, data}`. The mind map is sent whole every time (a few KB), not
as a diff. A server-wide stream, `/api/events`, sends `session`, `progress` and `deleted`
for the session list.

## 5. Frontend

`storm/web/`: Vite + React 19 + MUI 9 + TypeScript, set up like `viewer/` (`api.ts`
with an `EventSource` hook, `theme.ts`, `components/`). Additional packages:
`react-markdown` + `remark-gfm` for utterances, reports and articles. No router package:
two views and a small `useRoute()` over `history` (`/` and `/s/:id`). The mind map is a
recursive MUI `List`/`Collapse` tree; a graph view (xyflow + dagre, which `viewer/`
already uses) can be added later.

State: `useSession(id)` fetches the snapshot, then opens `events?after=seq` and passes
each event through a reducer. That one hook drives both views.

### 5.0 Model providers

`storm_server/providers.py` holds a registry of providers (Claude subscription, Anthropic
API, OpenAI API). Each says whether it is set up and how to set it up, lists its models
from its own API (cached, with a fallback list), and builds the model client the engines
use. Sessions store models as `provider/model`; a bare name goes to the first Claude
provider that is set up. `GET /api/providers` returns all of them with their models, and
the New-session page offers them grouped by provider. Creating a session with a model no
provider can serve is refused with 400.

### 5.0b Search providers

`storm_server/search.py` does the same for web search: Keenable (default; keyed with
`KEENABLE_API_KEY`, keyless otherwise) and SearXNG. One retriever serves both engines:
it cleans the queries, throttles per provider, searches, reads the top pages (Keenable:
one batched `POST /v1/fetch`), and keeps the snippet plus the most relevant passages.
Empty searches become a `warning` event and `warning` on the session; a STORM run whose
research found no sources fails, and redoing research deletes every stage file written
from the old research. Sessions store their provider as `search`.

### 5.1 Layout and the New-session page

Every page has the same layout: the sidebar on the left lists every session (live
status, the open one highlighted) under a New-session button; the page is on the right.
Below 900 px the sidebar is a drawer opened from a menu button in the page header.

- `/` (also `/new`) is the **New-session page**, with New session selected in the
  sidebar; there is no separate home page. It has the topic; the kind of session as two
  radio cards (the selected one filled in the primary colour, with a filled radio icon);
  and the settings, always shown (Co-STORM: experts, results per query; STORM:
  perspectives, questions per perspective, results per query; both: the strong and the
  fast model from every enabled provider's models, and the web search provider).
- A health banner on it: no model provider set up, or the default search unavailable.
- `/s/<id>` is a session (5.2, 5.3). Deleting a session is in its header.

### 5.2 Round-table session (Co-STORM)

```
┌ Topic · Round table · ● running: Moderator — searching…        tokens 41k   [Report] ┐
├───────────────────────────────────────────────┬──────────────────────────────────────┤
│ ▸ Background briefing (8 turns, collapsed)    │  [Mind map] [Sources] [Report]       │
│                                               │                                      │
│ ◉ Moderator                                   │  ▾ Cornish language revival     (42) │
│   That question of rescue versus creation…    │    ▾ Early revival (Jenner)      (9) │
│   [3] [7]          searched 2 queries · 6 src │    ▸ Orthography disputes       (14) │
│                                               │    ▸ Education & media          (11) │
│ ◉ Language revivalist (expert)                │    ▸ Recognition & status        (8) │
│   Revivalists have never agreed…  [12] [15]   │                                      │
│                                               │  (select node → its sources and the  │
│ ◉ You                                         │   turns that cite them)              │
│   What about the 2002 recognition?            │                                      │
│ … Language revivalist is writing              │                                      │
├───────────────────────────────────────────────┤                                      │
│ [ Join the conversation…            ] [Send]  │                                      │
│ [Next turn]  [Autoplay ▾ 3]  [Stop]           │                                      │
└───────────────────────────────────────────────┴──────────────────────────────────────┘
```

- **Timeline**: one card per turn, with an avatar coloured by speaker
  (guest/moderator/each expert); the role description is a tooltip. Text is Markdown
  with **citation chips**. Clicking a chip opens a popover with the title, domain,
  snippets and "open page" / "show in mind map". The footer expands to show the search
  queries and how many passages were read. While a job runs, a live progress row at the
  bottom shows the latest `progress` event.
- **Composer**: Enter sends your message; *Next turn* lets the conversation continue;
  *Autoplay* runs N turns with a countdown; *Stop* becomes "Stopping after this turn…".
  While busy, the controls are disabled except Stop.
- **Right panel tabs**:
  *Mind map*: a collapsible tree with source counts; selecting a node lists its sources
  and highlights the turns that cite them.
  *Sources*: every source, searchable, with how many times each was cited.
  *Report*: the rendered report with a contents list, citation chips, "Regenerate (at
  turn N)", "Download .md", and links to earlier reports.
- Narrow screens: the right panel becomes a drawer.

### 5.3 One-shot article session (STORM)

The same header and shell, with no composer.

- **While running**: a vertical MUI `Stepper` (Perspectives → Research → Outline →
  Article → Polish). The active step shows live content: the perspectives found, the
  Q&A feed, the draft and then refined outline.
- **When done**: tabs *Article* (contents sidebar, article with citation chips),
  *References*, *Outline* (draft and refined side by side), *Research* (one accordion
  per perspective with its Q&A and queries). Actions: Download .md; *Resume* if the run
  was interrupted.
- Future option, not in this pass: "Continue as a round table", starting a Co-STORM
  session that is warm-started from this STORM run's research.

## 6. Layout, running, building

Everything that runs on your machine lives in one top-level folder, `storm/`. The
upstream clone moves into it unchanged, and our code sits beside it:

```
storm/
  pyproject.toml           our project: knowledge-storm==1.1.1 (PyPI), fastapi, uvicorn, …
  uv.lock
  .venv/                   uv sync
  storm_server/            the backend package
    core.py                shared engine setup (from costorm_cli.py)
    anthropic_lm.py        moved from costorm/, unchanged
    anthropic_oauth.py     moved from costorm/, unchanged
    app.py                 FastAPI app, routes, static files + SPA fallback
    manager.py             SessionManager, jobs, optional parallel cap, idle eviction
    events.py              EventBus, ring buffer, SSE encoding
    costorm_session.py     CoStormSession (callbacks → events, serialisation)
    storm_session.py       StormSession (stage runner, file reader)
    serialize.py           runner/KB/STORM files → Snapshot JSON
    cli.py                 the terminal frontend (HTTP + SSE client)
    static/                built UI (vite outDir, not checked in)
  web/                     the browser frontend (Vite app)
  searxng/settings.yml     made from storm_server/searxng-settings.yml on first start (not in git)
  sessions/                moved from costorm/
  secrets.toml.example
  storm                    launcher script (2.7)
  tests/
  README.md                merged from costorm/README.md
```

`costorm/` goes away once everything has moved. Your sign-in carries over: the OAuth
store (`~/.costorm/…`, OpenCode's DB) and the `COSTORM_*` environment variables keep
working, with `STORM_*` names accepted alongside them. The venv has to be recreated,
because the editable install's path changes.

- Development: `./storm serve --dev` (uvicorn with reload on :8740) + `pnpm dev` in `web/`
  (:5174, proxies `/api` → :8740).
- Production: `pnpm build` writes to `storm_server/static/`; `./storm serve` serves
  everything on `http://127.0.0.1:8740`.

## 7. Testing

- `FakeCoStormRunner` / `FakeStormRunner` call the same callbacks with canned data and
  no LLM or search calls. They let us test the API, job locking, stop, SSE replay and
  error handling quickly.
- The serialisers are tested against the three Cornish sessions already in `sessions/`.
- A manual check against the real engines: one short Co-STORM session (warm start +
  3 turns + report) and one STORM run with small settings.
- Frontend: `tsc` typecheck, plus `node --test` for the event reducer (same setup as `viewer/shared`).

## 8. Risks and open questions

1. **Thread safety in upstream.** Both engines pass their LMs explicitly through
   `dspy.context`, so separate sessions on separate threads should be fine. To confirm
   in the manual check with two sessions running at once.
2. **Rate limits with parallel sessions.** A STORM run makes many calls in parallel and
   could use up the subscription's rate limit while a round table is also running. The
   other session then goes to `limited` and can be resumed. If this happens often, set
   `STORM_MAX_PARALLEL_SESSIONS=1`.
3. **Report regeneration** calls `knowledge_base.reorganize()`, which changes the mind
   map. The UI sends a `mindmap` event afterwards, so the tree may rearrange itself
   after a report.

## 9. Milestones

1. Move into `storm/` (upstream → `storm/upstream`, new venv, `core.py` refactor); the old CLI loop still runs.
2. Server: manager, Co-STORM session, events, API, tests with fakes.
3. CLI rewritten as a client (`./storm chat`, `list`, `login`, …).
4. Web: home, Co-STORM session view, health banner.
5. STORM session (server, web view, `./storm article`), including resume.
6. Production build served by FastAPI, real-engine check, README.
