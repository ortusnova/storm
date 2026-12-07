"""`./storm`: the terminal frontend. It talks to the server like the browser does.

  ./storm serve [--dev]          start SearXNG if needed, the web UI (Vite with --dev), and the server;
                                 Ctrl+C stops them all
  ./storm chat ["topic" | id]    round table (Co-STORM): new, or attach to an existing session
  ./storm article "topic" | id   one-shot article (STORM)
  ./storm list                   sessions and their status
  ./storm publish ID | unpublish ID   share a session's visual version as a Cloudflare Pages link
  ./storm models                 model and search providers, and the models each one offers
  ./storm login | logout | auth-status
"""

import argparse
import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
HOST = os.getenv("STORM_HOST", "127.0.0.1")
PORT = int(os.getenv("STORM_PORT", "8740"))
BASE = os.getenv("STORM_URL", f"http://{HOST}:{PORT}")
SEARXNG_CONTAINER = "storm-searxng"

DIM, BOLD, CYAN, RED, YELLOW, RESET = "\x1b[2m", "\x1b[1m", "\x1b[1;36m", "\x1b[31m", "\x1b[33m", "\x1b[0m"
if not sys.stdout.isatty():
    DIM = BOLD = CYAN = RED = YELLOW = RESET = ""


def dim(text: str):
    print(f"  {DIM}… {text}{RESET}", flush=True)


def width() -> int:
    return min(100, shutil.get_terminal_size((100, 20)).columns)


# --------------------------------------------------------------------------- services


def searxng_url() -> str:
    return os.getenv("SEARXNG_URL", "http://127.0.0.1:8888")


def healthy(url: str) -> bool:
    try:
        return requests.get(url, timeout=1.5).status_code == 200
    except requests.RequestException:
        return False


def ensure_searxng_settings():
    """searxng/settings.yml is not in git (it holds a secret key): make it from the template."""
    settings = ROOT / "searxng" / "settings.yml"
    if settings.exists():
        return
    import secrets

    template = (Path(__file__).parent / "searxng-settings.yml").read_text()
    settings.parent.mkdir(exist_ok=True)
    settings.write_text(template.replace("__SECRET_KEY__", secrets.token_hex(32)))
    settings.chmod(0o644)  # the container's user reads it


def ensure_searxng():
    url = searxng_url()
    if healthy(url + "/healthz"):
        return
    if not shutil.which("podman"):
        print(f"SearXNG is not reachable at {url} and podman is not installed.", file=sys.stderr)
        return
    ensure_searxng_settings()
    exists = subprocess.run(["podman", "container", "exists", SEARXNG_CONTAINER]).returncode == 0
    if exists:
        subprocess.run(["podman", "start", SEARXNG_CONTAINER], stdout=subprocess.DEVNULL, check=False)
    else:
        port = url.rsplit(":", 1)[-1].split("/")[0]
        subprocess.run(
            [
                "podman", "run", "-d", "--name", SEARXNG_CONTAINER, "--restart", "unless-stopped",
                "-p", f"127.0.0.1:{port}:8080", "-v", f"{ROOT / 'searxng'}:/etc/searxng:Z",
                "docker.io/searxng/searxng:latest",
            ],
            stdout=subprocess.DEVNULL,
            check=False,
        )
    for _ in range(40):
        if healthy(url + "/healthz"):
            return
        time.sleep(0.5)
    print(f"SearXNG did not come up at {url}; searches will fail.", file=sys.stderr)


def server_log() -> Path:
    state = Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state")
    return Path(os.getenv("STORM_LOG_DIR") or state / "storm" / "log") / "server.log"


def server_up() -> bool:
    return healthy(f"{BASE}/api/config")


def ensure_server():
    """Start the server in the background if nothing answers yet."""
    if server_up():
        return
    import socket

    with socket.socket() as s:
        if s.connect_ex((HOST, PORT)) == 0:
            sys.exit(f"Port {PORT} is used by another program; pick a free one with STORM_PORT=… .")
    ensure_searxng()
    log_path = server_log()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = open(log_path, "a")
    subprocess.Popen(
        [sys.executable, "-m", "storm_server", "serve", "--no-searxng", "--no-web"],
        stdout=log,
        stderr=log,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
        cwd=ROOT,
    )
    print(f"{DIM}Starting the server in the background (log: {log_path})…{RESET}", flush=True)
    for _ in range(120):
        if server_up():
            return
        time.sleep(0.5)
    sys.exit(f"The server did not start; see {log_path}.")


# --------------------------------------------------------------------------- HTTP


class ApiError(Exception):
    def __init__(self, status: int, detail: str, body: dict):
        super().__init__(detail)
        self.status, self.body = status, body


def api(method: str, path: str, **kwargs):
    r = requests.request(method, f"{BASE}/api{path}", timeout=30, **kwargs)
    if r.status_code >= 400:
        try:
            body = r.json()
        except ValueError:
            body = {"detail": r.text}
        raise ApiError(r.status_code, body.get("detail", r.reason), body)
    if r.status_code == 204 or not r.content:
        return None
    return r.json() if "json" in r.headers.get("content-type", "") else r.text


def api_bytes(path: str, params: dict = None) -> bytes:
    r = requests.get(f"{BASE}/api{path}", params=params, timeout=60)
    if r.status_code >= 400:
        try:
            body = r.json()
        except ValueError:
            body = {"detail": r.text}
        raise ApiError(r.status_code, body.get("detail", r.reason), body)
    return r.content


class Events(threading.Thread):
    """Follows a session's event stream into a queue, reconnecting where it left off."""

    def __init__(self, sid: str, after: int):
        super().__init__(daemon=True)
        self.url = f"{BASE}/api/sessions/{sid}/events"
        self.after = after
        self.queue: queue.Queue = queue.Queue()

    def run(self):
        while True:
            try:
                with requests.get(self.url, params={"after": self.after}, stream=True, timeout=(5, 60)) as r:
                    event = {}
                    for line in r.iter_lines(decode_unicode=True):
                        if line.startswith("id: "):
                            event["seq"] = int(line[4:])
                        elif line.startswith("event: "):
                            event["type"] = line[7:]
                        elif line.startswith("data: "):
                            event["data"] = json.loads(line[6:])
                        elif line == "" and event:
                            self.after = event.get("seq", self.after)
                            self.queue.put(event)
                            event = {}
            except requests.RequestException:
                time.sleep(1)


# --------------------------------------------------------------------------- printing


def print_turn(turn: dict, sources: dict):
    role = f"{CYAN}{'You' if turn['speaker'] == 'guest' else turn['role']}{RESET}"
    if turn.get("roleDescription"):
        role += f" {DIM}({turn['roleDescription']}){RESET}"
    print(f"\n{role}")
    for para in (turn.get("markdown") or "").split("\n"):
        print(textwrap.fill(para, width=width()) if para.strip() else "")
    cited = [sources.get(str(n)) or sources.get(n) for n in turn.get("citations") or []]
    cited = [(n, s) for n, s in zip(turn.get("citations") or [], cited) if s]
    if cited:
        print(f"{DIM}Sources:{RESET}")
        for n, s in cited:
            print(f"  [{n}] {s['title']}\n      {DIM}{s['url']}{RESET}")
    print()


def print_mind_map(node: dict, depth: int = 0):
    if node is None:
        print("The mind map is empty.")
        return
    def under(n: dict) -> set:
        return set(n.get("sources") or []).union(*(under(c) for c in n.get("children") or []))

    for child in node.get("children") or []:
        count = len(under(child))
        print(f"{'  ' * depth}- {child['name']} {DIM}({count}){RESET}")
        print_mind_map(child, depth + 1)


def print_usage(usage: dict):
    if not usage:
        print("No tokens used yet.")
        return
    for model, t in usage.items():
        print(f"  {model}: {t.get('prompt_tokens', 0):,} in / {t.get('completion_tokens', 0):,} out")


def web_url(sid: str) -> str:
    return f"{BASE}/s/{sid}"


# --------------------------------------------------------------------------- following a job


class Follower:
    """Prints a session's events and waits for jobs to end."""

    def __init__(self, snapshot: dict):
        self.sid = snapshot["id"]
        self.sources = {str(k): v for k, v in (snapshot.get("sources") or {}).items()}
        self.events = Events(self.sid, snapshot["seq"])
        self.events.start()

    def handle(self, event: dict):
        kind, data = event["type"], event.get("data")
        if kind == "sources":
            self.sources.update({str(k): v for k, v in data.items()})
        elif kind == "turn":
            print_turn(data, self.sources)
        elif kind == "progress":
            dim(data["text"])
        elif kind == "storm.perspectives":
            dim("Perspectives: " + "; ".join(p.split(":")[0] for p in data))
        elif kind == "storm.phase" and data != "done":
            print(f"{BOLD}{data.capitalize()}{RESET}", flush=True)
        elif kind == "warning":
            print(f"  {YELLOW}! {data['text']}{RESET}", flush=True)
        elif kind == "resync":
            dim("Missed some updates; /mindmap and the web UI show the full state")

    def drain(self):
        while True:
            try:
                self.handle(self.events.queue.get_nowait())
            except queue.Empty:
                return

    def wait(self, job_id=None) -> dict:
        """Print events until the job ends (any job, if no id is given)."""
        try:
            while True:
                event = self.events.queue.get()
                self.handle(event)
                if event["type"] == "resync":
                    snap = api("GET", f"/sessions/{self.sid}")
                    if snap["job"] is None or (job_id and snap["job"]["id"] != job_id):
                        if snap["error"]:
                            print(f"{RED}{snap['error']}{RESET}")
                        else:
                            print(f"{DIM}The job ended without being followed here (the server restarted?): {snap['status']}{RESET}")
                        return {"status": snap["status"], "error": snap["error"]}
                    continue
                if event["type"] == "job_end" and (job_id is None or event["data"]["id"] == job_id):
                    end = event["data"]
                    if end["error"]:
                        print(f"{RED}{end['error']}{RESET}")
                    return end
        except KeyboardInterrupt:
            print(f"\n{DIM}Detached; the job keeps running on the server.{RESET}")
            return {"status": "detached"}


def run_job(follower: Follower, method: str, path: str, **kwargs) -> dict:
    try:
        job = api(method, f"/sessions/{follower.sid}{path}", **kwargs)
    except ApiError as e:
        if e.status == 409:
            print(f"{DIM}Busy with {e.body['job']['op']}; waiting for it to finish.{RESET}")
            follower.wait()
            return run_job(follower, method, path, **kwargs)
        print(f"{RED}{e}{RESET}")
        return {"status": "error"}
    return follower.wait(job["id"])


# --------------------------------------------------------------------------- commands


def open_or_create(target: str, mode: str, options: dict) -> tuple:
    """The session's snapshot, and whether it was just created."""
    if target:
        try:
            snap = api("GET", f"/sessions/{target}")
            if snap["mode"] != mode:
                labels = {"costorm": "round-table", "storm": "article", "product_hunt": "product-hunt"}
                sys.exit(f"{target} is a {labels.get(snap['mode'], snap['mode'])} session.")
            return snap, False
        except ApiError as e:
            if e.status != 404:
                raise
    topic = target or input("Topic: ").strip()
    if not topic:
        sys.exit("No topic given.")
    summary = api("POST", "/sessions", json={"mode": mode, "topic": topic, "options": options})
    snap = api("GET", f"/sessions/{summary['id']}")
    # Follow a new session from its first event, so nothing it did yet is missed.
    return {**snap, "seq": 0, "turns": [], "sources": {}}, True


HELP = """
  <Enter>          let the round table continue (next expert or moderator turn)
  <any text>       join the conversation; the experts respond to you
  /auto N          let it run N turns (Ctrl-C detaches, /stop stops after the turn)
  /stop            stop autoplay after the current turn
  /mindmap         show the mind map built so far
  /report          write a cited report from the mind map
  /usage           token usage of this session
  /web             the address of this session in the browser
  /help            this help
  /quit            leave; the session stays on the server
"""


def chat(args):
    ensure_server()
    options = {k: v for k, v in {"experts": args.experts, "resultsPerQuery": args.results_per_query,
                                 "strongModel": args.strong_model, "fastModel": args.fast_model,
                                 "search": args.search, "outputStyle": args.output}.items() if v}
    snap, created = open_or_create(args.target, "costorm", options)
    follower = Follower(snap)
    print(f"{BOLD}{snap['topic']}{RESET}  {DIM}{snap['id']} · {web_url(snap['id'])}{RESET}")
    for turn in snap.get("turns", [])[-3:]:
        print_turn(turn, follower.sources)
    if created or snap.get("job") or snap["status"] in ("queued", "running", "stopping"):
        if snap["turnCount"] == 0 or created:
            print("Warm start: researching the topic from several perspectives (a few minutes)…")
        follower.wait()
    elif snap["turnCount"] == 0:
        print("The warm start did not finish; starting it again.")
        run_job(follower, "POST", "/resume")
    print("Type /help for commands.\n")
    while True:
        follower.drain()
        try:
            line = input(f"{BOLD}storm>{RESET} ").strip()
        except (EOFError, KeyboardInterrupt):
            line = "/quit"
        if line in ("/quit", "/exit"):
            print(f"Session {snap['id']} stays on the server; ./storm chat {snap['id']} to come back.")
            return
        if line == "/help":
            print(HELP)
        elif line == "/mindmap":
            print_mind_map(api("GET", f"/sessions/{snap['id']}")["mindMap"])
        elif line == "/usage":
            print_usage(api("GET", f"/sessions/{snap['id']}")["usage"])
        elif line == "/web":
            print(web_url(snap["id"]))
        elif line == "/stop":
            print("Stopping after this turn." if api("POST", f"/sessions/{snap['id']}/stop")["stopping"] else "Nothing to stop.")
        elif line == "/report":
            end = run_job(follower, "POST", "/report")
            if end["status"] == "idle":
                print(f"Report written; read it at {web_url(snap['id'])} or download {BASE}/api/sessions/{snap['id']}/report.md")
        elif line.startswith("/auto"):
            parts = line.split()
            turns = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 3
            run_job(follower, "POST", "/autoplay", json={"turns": turns})
        elif line.startswith("/"):
            print("Unknown command. /help lists commands.")
        elif line:
            run_job(follower, "POST", "/messages", json={"text": line})
        else:
            run_job(follower, "POST", "/step")


HUNT_HELP = """
  <any text>               follow up: refine choices, compare trade-offs, or ask to source purchase options
  /table                   show the live choices table (IDs, shortlist status, prices, notes)
  /shortlist ID[,ID...]    add product ID(s) to your shortlist
  /eliminate ID[,ID...]    rule out product ID(s)
  /restore ID[,ID...]      reset product ID(s) back to candidate
  /note ID <comment>       add or update a comment on a product (omit text to clear)
  /enrich                  hunt missing specs/benchmarks until ~80% table coverage
  /source [--refresh]      Stage 2: hunt purchase options, dealers & prices for your shortlist
  /export [file.ods|html|md]  export results (.ods spreadsheet by default)
  /publish                 publish the interactive HTML report to Cloudflare Pages
  /unpublish               take the published page down
  /stop                    stop a running search/extraction job
  /usage                   token usage of this session
  /web                     the address of this session in the browser
  /help                    this help
  /quit                    leave; the session stays on the server
"""


def _print_choices_table(snap: dict):
    spec = snap.get("spec") or {}
    stage = spec.get("stage") or "discover"
    products = snap.get("products") or []
    print(f"\n{BOLD}Choices Table{RESET}  {DIM}stage: {stage} · {len(products)} models{RESET}")
    if not products:
        print("  (no products discovered yet)")
        return
    marks = {"shortlisted": f"{CYAN}[★]{RESET}", "candidate": "[ ]", "eliminated": f"{DIM}[×]{RESET}"}
    for p in products:
        st = p.get("status") or "candidate"
        label = f"{p.get('brand', '')} {p.get('modelName', '')}".strip()
        price = ""
        if p.get("bestPrice") is not None:
            price = f"  best ${p['bestPrice']:,.0f} ({p.get('listingCount', 0)} listings)"
        elif p.get("msrp") is not None:
            price = f"  MSRP ${p['msrp']:,.0f}"
        note = f"  {YELLOW}Note: {p['userNotes']}{RESET}" if p.get("userNotes") else ""
        print(f"  {marks.get(st, '[ ]')} #{p['id']:<3} {label}{DIM}{price}{RESET}{note}")
    print()


def _parse_ids(arg_str: str) -> list:
    ids = []
    for tok in arg_str.replace(",", " ").split():
        tok = tok.lstrip("#")
        if tok.isdigit():
            ids.append(int(tok))
    return ids


def _write_export(sid: str, fmt: str, out_path: "Path | None" = None) -> Path:
    fmt = fmt.lower().lstrip(".")
    if fmt == "ods":
        data = api_bytes(f"/sessions/{sid}/export.ods")
    elif fmt == "html":
        data = api_bytes(f"/sessions/{sid}/export.html")
    elif fmt in ("md", "markdown"):
        fmt = "md"
        data = api_bytes(f"/sessions/{sid}/report.md")
    else:
        sys.exit(f"Unknown export format {fmt!r}; use ods, html, or md.")
    dest = out_path or Path(f"{sid}.{fmt}")
    dest.write_bytes(data)
    return dest


def hunt(args):
    ensure_server()
    options = {
        k: v
        for k, v in {
            "domainMode": args.domain,
            "startStage": args.stage,
            "resultsPerQuery": args.results_per_query,
            "strongModel": args.strong_model,
            "fastModel": args.fast_model,
            "search": args.search,
        }.items()
        if v
    }
    snap, created = open_or_create(args.target, "product_hunt", options)
    follower = Follower(snap)
    print(f"{BOLD}{snap['topic']}{RESET}  {DIM}{snap['id']} · {web_url(snap['id'])}{RESET}")
    for turn in snap.get("turns", [])[-3:]:
        print_turn(turn, follower.sources)
    if created or snap.get("job") or snap["status"] in ("queued", "running", "stopping"):
        if snap["turnCount"] == 0 or created:
            print("Product Hunt: planning, searching, extracting specs and listings…")
        follower.wait()
    elif snap["turnCount"] == 0:
        print("The initial hunt did not finish; starting it again.")
        run_job(follower, "POST", "/resume")

    if args.out:
        out_path = Path(args.out)
        fmt = out_path.suffix.lstrip(".") or "ods"
        dest = _write_export(snap["id"], fmt, out_path)
        print(f"Exported: {dest}")
        if args.once:
            return

    if args.once:
        return

    print("Type a follow-up question or /help for commands.\n")
    while True:
        follower.drain()
        try:
            line = input(f"{BOLD}hunt>{RESET} ").strip()
        except (EOFError, KeyboardInterrupt):
            line = "/quit"
        if line in ("/quit", "/exit"):
            print(f"Session {snap['id']} stays on the server; ./storm hunt {snap['id']} to come back.")
            return
        if line == "/help":
            print(HUNT_HELP)
        elif line == "/usage":
            print_usage(api("GET", f"/sessions/{snap['id']}")["usage"])
        elif line == "/web":
            print(web_url(snap["id"]))
        elif line == "/stop":
            print("Stopping…" if api("POST", f"/sessions/{snap['id']}/stop")["stopping"] else "Nothing to stop.")
        elif line == "/table":
            _print_choices_table(api("GET", f"/sessions/{snap['id']}"))
        elif line.startswith(("/shortlist", "/eliminate", "/restore")):
            cmd, *rest = line.split(maxsplit=1)
            status_map = {"/shortlist": "shortlisted", "/eliminate": "eliminated", "/restore": "candidate"}
            ids = _parse_ids(rest[0] if rest else "")
            if not ids:
                print(f"Usage: {cmd} ID[,ID...]  (see /table for product IDs)")
            else:
                for pid in ids:
                    try:
                        api("PATCH", f"/sessions/{snap['id']}/products/{pid}", json={"status": status_map[cmd]})
                    except ApiError as e:
                        print(f"{RED}#{pid}: {e}{RESET}")
                _print_choices_table(api("GET", f"/sessions/{snap['id']}"))
        elif line.startswith("/note"):
            parts = line.split(maxsplit=2)
            if len(parts) < 2 or not parts[1].lstrip("#").isdigit():
                print("Usage: /note ID [comment text]")
            else:
                pid = int(parts[1].lstrip("#"))
                note_text = parts[2].strip() if len(parts) > 2 else ""
                try:
                    api("PATCH", f"/sessions/{snap['id']}/products/{pid}", json={"userNotes": note_text})
                    print(f"Updated note on #{pid}.")
                except ApiError as e:
                    print(f"{RED}{e}{RESET}")
        elif line.startswith("/enrich"):
            run_job(follower, "POST", "/enrich", json={})
        elif line.startswith("/source"):
            refresh = "--refresh" in line.split()
            run_job(follower, "POST", "/source", json={"refresh": refresh})
        elif line.startswith("/export"):
            parts = line.split(maxsplit=1)
            if len(parts) == 2:
                out_path = Path(parts[1].strip())
                fmt = out_path.suffix.lstrip(".") or "ods"
            else:
                out_path = None
                fmt = "ods"
            dest = _write_export(snap["id"], fmt, out_path)
            print(f"Exported: {dest}")
        elif line == "/publish":
            end = run_job(follower, "POST", "/publish", json={"title": None, "showQuestion": False})
            if end.get("status") in ("done", "idle"):
                pub = published_page(api("GET", f"/sessions/{snap['id']}"))
                if pub:
                    print(f"Published: {pub['url']}")
        elif line == "/unpublish":
            end = run_job(follower, "DELETE", "/publish")
            if end.get("status") in ("done", "idle"):
                print("Unpublished.")
        elif line.startswith("/"):
            print("Unknown command. /help lists commands.")
        elif line:
            run_job(follower, "POST", "/messages", json={"text": line})


def export_session(args):
    ensure_server()
    out_path = Path(args.output) if args.output else None
    fmt = args.format or (out_path.suffix.lstrip(".") if out_path else "ods")
    dest = _write_export(args.session, fmt, out_path)
    print(f"Exported: {dest}")


def article(args):
    ensure_server()
    options = {k: v for k, v in {"perspectives": args.perspectives, "questions": args.questions,
                                 "resultsPerQuery": args.results_per_query, "strongModel": args.strong_model,
                                 "fastModel": args.fast_model, "search": args.search,
                                 "outputStyle": args.output}.items() if v}
    snap, created = open_or_create(args.target, "storm", options)
    follower = Follower(snap)
    print(f"{BOLD}{snap['topic']}{RESET}  {DIM}{snap['id']} · {web_url(snap['id'])}{RESET}")
    if created or snap.get("job"):
        end = follower.wait()
    elif snap["phase"] == "done":
        end = {"status": "done"}
    else:
        print("Picking up where the run stopped.")
        end = run_job(follower, "POST", "/resume")
    if end["status"] == "done":
        print(f"\nArticle:  {web_url(snap['id'])}")
        print(f"Markdown: {BASE}/api/sessions/{snap['id']}/report.md")


def published_page(snap: dict) -> "dict | None":
    return ((snap.get("article") or snap.get("report")) or {}).get("publication")


def publish_session(args):
    ensure_server()
    snap = api("GET", f"/sessions/{args.session}")
    page = published_page(snap)
    setup = api("GET", "/publishing")
    if not setup["configured"]:
        sys.exit(setup["setup"])
    verb = "Update" if page else "Publish"
    print(f"{BOLD}{verb}: {snap['topic'][:100]}{RESET}")
    print("The page is readable by anyone who has its link (it is not listed or indexed). It contains the title, every section")
    print("and the original text of each, and the title and link of each source it cites. Never the prompts, searches or model calls.")
    print(f"The question itself is {'SHOWN' if args.show_question else 'hidden (use --show-question to show it)'}.")
    if not args.yes:
        if not sys.stdin.isatty():
            sys.exit("Not a terminal: pass --yes to publish.")
        if input("Continue? [y/N] ").strip().lower() not in ("y", "yes"):
            sys.exit("Not published.")
    follower = Follower(snap)
    end = run_job(follower, "POST", "/publish", json={"title": args.title, "showQuestion": args.show_question})
    if end.get("status") in ("done", "idle"):
        url = published_page(api("GET", f"/sessions/{args.session}"))["url"]
        print(f"\nPublished: {url}")
    else:
        sys.exit(1)


def unpublish_session(args):
    ensure_server()
    snap = api("GET", f"/sessions/{args.session}")
    if not published_page(snap):
        sys.exit("This session is not published.")
    end = run_job(Follower(snap), "DELETE", "/publish")
    if end.get("status") in ("done", "idle"):
        print("Unpublished: the page and its earlier deployments are gone.")
    else:
        sys.exit(1)


def list_sessions(_args):
    ensure_server()
    sessions = api("GET", "/sessions")
    if not sessions:
        print("No sessions yet.")
    for s in sessions:
        kind = {"costorm": "round table", "storm": "article", "product_hunt": "product hunt"}.get(s["mode"], s["mode"])
        detail = f"{s['turnCount']} turns" if s["mode"] in ("costorm", "product_hunt") else ("done" if s["hasReport"] else "")
        shared = f"  {CYAN}published{RESET}" if s.get("published") else ""
        print(f"{s['id']:<60} {kind:<13} {s['status']:<12} {DIM}{detail}{RESET}{shared}")


def list_models(args):
    ensure_server()
    for p in api("GET", "/providers", params={"refresh": "true"} if args.refresh else None):
        if not p["available"]:
            print(f"{BOLD}{p['label']}{RESET} {DIM}({p['id']}) not set up: {p['setup']}{RESET}")
            continue
        print(f"{BOLD}{p['label']}{RESET} {DIM}({p['id']}){RESET}")
        if p["error"]:
            print(f"  {RED}{p['error']}{RESET}")
        for m in p["models"]:
            print(f"  {p['id']}/{m['id']}" + (f"  {DIM}{m['name']}{RESET}" if m["name"] != m["id"] else ""))
    print(f"\n{BOLD}Web search{RESET}")
    default = api("GET", "/config")["search"]
    for p in api("GET", "/search-providers"):
        state = p["detail"] if p["available"] else f"not available: {p['setup']}"
        print(f"  {p['id']:<10} {p['label']:<10} {DIM}{state}{' (default)' if p['id'] == default else ''}{RESET}")


def searxng_container_running() -> bool:
    if not shutil.which("podman"):
        return False
    r = subprocess.run(
        ["podman", "inspect", "-f", "{{.State.Running}}", SEARXNG_CONTAINER],
        capture_output=True,
        text=True,
    )
    return r.returncode == 0 and r.stdout.strip() == "true"


def stop_searxng():
    if searxng_container_running():
        print("Stopping SearXNG…", flush=True)
        subprocess.run(["podman", "stop", "-t", "3", SEARXNG_CONTAINER], stdout=subprocess.DEVNULL, check=False)


def stop_group(proc: subprocess.Popen, name: str):
    """Stop a child and everything it started (pnpm starts node starts vite)."""
    if proc.poll() is not None:
        return
    print(f"Stopping {name}…", flush=True)
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
    except ProcessLookupError:
        pass
    # pnpm puts what it starts in groups of their own, but they keep its session.
    if shutil.which("pkill"):
        subprocess.run(["pkill", "-KILL", "-s", str(proc.pid)], check=False)


def start_web(dev: bool) -> "subprocess.Popen | None":
    """Make the web UI available: the Vite dev server (--dev), or a build of it if there is none yet."""
    web = ROOT / "web"
    built = (Path(__file__).parent / "static" / "index.html").exists()
    if not (web / "package.json").exists():
        return None
    if not shutil.which("pnpm"):
        if not built:
            print(f"{YELLOW}pnpm is not installed, so the web UI can't be built; the terminal client still works.{RESET}", file=sys.stderr, flush=True)
        return None
    if not (web / "node_modules").exists():
        print("Installing the web UI's packages (first run)…", flush=True)
        if subprocess.run(["pnpm", "install", "--frozen-lockfile"], cwd=web).returncode != 0:
            print(f"{YELLOW}pnpm install failed; going on without the web UI.{RESET}", file=sys.stderr, flush=True)
            return None
    if dev:
        return subprocess.Popen(
            ["pnpm", "dev"],
            cwd=web,
            env={**os.environ, "STORM_PORT": str(PORT)},
            start_new_session=True,  # Ctrl+C is ours to forward, so the shutdown happens in order
        )
    if not built:
        print("Building the web UI (first run)…", flush=True)
        if subprocess.run(["pnpm", "build"], cwd=web).returncode != 0:
            print(f"{YELLOW}The web UI build failed; going on without it.{RESET}", file=sys.stderr, flush=True)
    return None


def serve(args):
    """Run SearXNG, the web UI (Vite with --dev) and the server; Ctrl+C stops all three, in reverse."""
    import uvicorn

    # SIGTERM and a closed terminal end the same orderly way Ctrl+C does.
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: sys.exit(0))

    vite = None
    stopping = threading.Event()
    try:
        if not args.no_searxng:
            ensure_searxng()
        if not args.no_web:
            vite = start_web(args.dev)
        print("Starting STORM (loading the models takes a few seconds, up to a minute the first time)…", flush=True)

        def announce():
            while not stopping.is_set() and not server_up():
                stopping.wait(0.5)
            if stopping.is_set():
                return
            print(f"STORM is ready on http://{HOST}:{PORT}", flush=True)
            if vite:
                print("The web UI with hot reload is on http://localhost:5174", flush=True)

        threading.Thread(target=announce, daemon=True).start()
        uvicorn.run(
            "storm_server.app:create_app",
            factory=True,
            host=HOST,
            port=PORT,
            reload=args.dev,
            reload_dirs=[str(ROOT / "storm_server")] if args.dev else None,
            log_level="warning",
            # Open event streams close on shutdown; this only bounds genuinely stuck requests.
            timeout_graceful_shutdown=2,
        )
    except KeyboardInterrupt:
        pass
    finally:
        # A second Ctrl+C must not leave a server behind half-stopped.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        stopping.set()
        if sys.stdout.isatty():
            print(flush=True)
        if vite:
            stop_group(vite, "the web UI")
        if not args.no_searxng:
            stop_searxng()
        print("Stopped.", flush=True)


def credentials(args):
    from . import anthropic_oauth
    from .core import auth_status

    if args.command == "login":
        anthropic_oauth.login()
    elif args.command == "logout":
        anthropic_oauth.delete_token()
        print("Signed out; the stored Claude credential is gone.")
    else:
        status = auth_status()
        if status["subscription"]:
            left = status["tokenMinutesLeft"]
            state = f"access token valid for {left} min" if left > 0 else "access token expired, refreshed on the next call"
            print(f"Claude subscription: signed in via {status['store']}\n  {state}")
        else:
            print(f"Claude subscription: not signed in\n  would use: {status['store']}")
        print(f"ANTHROPIC_API_KEY:   {'set' if status['apiKey'] else 'not set'}")
        print(f"Claude models use:   {status['using'] or status.get('problem')}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="storm", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("serve", help="start the server, the web UI and SearXNG; Ctrl+C stops them")
    p.add_argument("--dev", action="store_true", help="reload on code changes (Python and the web UI)")
    p.add_argument("--no-searxng", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--no-web", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(func=serve)

    for name, func, help_text in (("chat", chat, "round table (Co-STORM)"), ("article", article, "one-shot article (STORM)")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("target", nargs="?", default="", help="a topic, or the id of an existing session")
        p.add_argument("--results-per-query", type=int)
        p.add_argument("--strong-model", help="provider/model, see ./storm models")
        p.add_argument("--fast-model", help="provider/model, see ./storm models")
        p.add_argument("--search", help="search provider: keenable or searxng, see ./storm models")
        p.add_argument("--output", choices=["article", "visual"], help="also make the finished document into visuals (seen in the web UI)")
        if name == "chat":
            p.add_argument("--experts", type=int, help="perspectives explored during the warm start")
        else:
            p.add_argument("--perspectives", type=int)
            p.add_argument("--questions", type=int, help="questions per perspective")
        p.set_defaults(func=func)

    p = sub.add_parser("hunt", help="product research & comparison (Product Hunt)")
    p.add_argument("target", nargs="?", default="", help="a product query, or the id of an existing Product Hunt session")
    p.add_argument("--domain", choices=["auto", "local_physical", "ecommerce", "hybrid"], help="physical local goods, online ecommerce, or both")
    p.add_argument("--stage", choices=["auto", "discover", "source"], help="start with Stage 1 discovery (default) or jump straight to Stage 2 sourcing")
    p.add_argument("--results-per-query", type=int)
    p.add_argument("--strong-model", help="provider/model, see ./storm models")
    p.add_argument("--fast-model", help="provider/model, see ./storm models")
    p.add_argument("--search", help="search provider: keenable or searxng, see ./storm models")
    p.add_argument("--out", help="also export results to a file (.ods, .html, or .md) after the initial hunt")
    p.add_argument("--once", action="store_true", help="exit after the initial hunt instead of starting the follow-up REPL")
    p.set_defaults(func=hunt)

    p = sub.add_parser("export", help="export a Product Hunt session to .ods, .html, or .md")
    p.add_argument("session", help="the session id (see ./storm list)")
    p.add_argument("--format", "-f", choices=["ods", "html", "md"], help="output format (default: inferred from -o or ods)")
    p.add_argument("--output", "-o", help="destination file path")
    p.set_defaults(func=export_session)

    sub.add_parser("list", help="sessions and their status").set_defaults(func=list_sessions)
    p = sub.add_parser("publish", help="publish a session's visual version as a page on Cloudflare Pages")
    p.add_argument("session", help="the session id (see ./storm list)")
    p.add_argument("--title", help="the page's title (default: from the topic)")
    p.add_argument("--show-question", action="store_true", help="show the question the article answers on the page")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    p.set_defaults(func=publish_session)
    p = sub.add_parser("unpublish", help="take a published page down")
    p.add_argument("session")
    p.set_defaults(func=unpublish_session)
    p = sub.add_parser("models", help="model providers and their models")
    p.add_argument("--refresh", action="store_true", help="ask the providers again instead of the cached list")
    p.set_defaults(func=list_models)
    for name in ("login", "logout", "auth-status"):
        sub.add_parser(name).set_defaults(func=credentials)

    args = ap.parse_args(argv)
    try:
        args.func(args)
    except ApiError as e:
        sys.exit(str(e))
    except requests.ConnectionError:
        sys.exit(f"Cannot reach the server at {BASE}.")


if __name__ == "__main__":
    main()
