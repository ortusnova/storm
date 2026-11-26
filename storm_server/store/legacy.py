"""Session folders written by earlier versions, imported into the database once.

A round table's folder has session.json (Co-STORM's state), log.jsonl (per stage: its
timings and every model call) and its reports; an article's folder has STORM's stage
files and llm_call_history.jsonl. Each stage log becomes a job with its model calls.
Imported folders are moved to `sessions.imported/` next to the folder they came from.
"""

import json
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

from sqlalchemy import select, update

from . import article as article_store
from .db import Database, model_row
from .models import Job, LlmCall, LlmMessage, LlmOutput, ResearchSession, Thread, Turn
from .round_table import add_topic_turn, save_report, save_round_table

log = logging.getLogger("storm")

DEFAULT_PROVIDER = "anthropic-subscription"  # what every earlier session ran on
DEFAULT_STRONG = f"{DEFAULT_PROVIDER}/claude-sonnet-5-5"
DEFAULT_FAST = f"{DEFAULT_PROVIDER}/claude-haiku-5-5"
BRIEFING_ROLE = "Background discussion"


def _iso(value: Optional[str]) -> Optional[str]:
    """Earlier logs wrote local times as '2026-11-23 19:13:27.205'."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc).isoformat(timespec="seconds")
    except ValueError:
        return None


def _spec(value: Optional[str], default: str) -> str:
    if not value:
        return default
    return value if "/" in value else f"{DEFAULT_PROVIDER}/{value}"


def _model_of(entry: dict, fallback: str) -> str:
    response = entry.get("response") if isinstance(entry.get("response"), dict) else {}
    name = response.get("model") or (entry.get("kwargs") or {}).get("model") or fallback.split("/", 1)[1]
    return _spec(name.split("/")[-1], fallback)


def _add_calls(db, job_id: str, started: str, entries: Iterable[dict], fallback_model: str):
    for entry in entries:
        response = entry.get("response") if isinstance(entry.get("response"), dict) else {}
        usage = entry.get("usage") or response.get("usage") or {}
        call = LlmCall(
            job_id=job_id,
            model_id=model_row(db, _model_of(entry, fallback_model)).id,
            purpose="imported",
            started_at=started,
            prompt_tokens=usage.get("input_tokens", usage.get("prompt_tokens")),
            completion_tokens=usage.get("output_tokens", usage.get("completion_tokens")),
            cached=not usage,
        )
        db.add(call)
        db.flush()
        messages = entry.get("messages") or [{"role": "user", "content": entry.get("prompt") or ""}]
        system = entry.get("system")
        if system:
            messages = [{"role": "system", "content": system}, *messages]
        for position, message in enumerate(messages):
            content = message.get("content")
            db.add(LlmMessage(call_id=call.id, position=position, role=message.get("role", "user"),
                              content=content if isinstance(content, str) else json.dumps(content)))
        for position, text in enumerate(entry.get("outputs") or []):
            db.add(LlmOutput(call_id=call.id, position=position, text=text if isinstance(text, str) else json.dumps(text)))


def _op_of(stage: str) -> str:
    if stage.startswith("warm start"):
        return "warm_start"
    if stage.startswith("report generation"):
        return "report"
    return "step"


def _stage_jobs(db, session_id: str, path: Path, fallback_model: str, created: str) -> int:
    count = 0
    #: A stage logged without timings happened after the one before it.
    previous_end = created
    if not path.exists():
        return count
    for number, line in enumerate(path.read_text().splitlines()):
        if not line.strip():
            continue
        for stage, entry in json.loads(line).items():
            if not isinstance(entry, dict):
                continue
            times = [t for t in (entry.get("time_usage") or {}).values() if isinstance(t, dict)]
            starts = sorted(filter(None, (_iso(t.get("start_time")) for t in times)))
            ends = sorted(filter(None, (_iso(t.get("end_time")) for t in times)))
            started = starts[0] if starts else previous_end
            ended = ends[-1] if ends else started
            previous_end = ended
            job = Job(id=f"imported-{session_id[:60]}-{number}", session_id=session_id, op=_op_of(stage),
                      started_at=started, ended_at=ended, outcome="idle")
            db.add(job)
            db.flush()
            _add_calls(db, job.id, started, entry.get("lm_history") or [], fallback_model)
            count += 1
    return count


def _created(folder: Path, meta: dict) -> str:
    if meta.get("created"):
        return _iso(meta["created"]) or meta["created"]
    try:
        return datetime.strptime(folder.name[:13], "%Y%m%d-%H%M").astimezone(timezone.utc).isoformat(timespec="seconds")
    except ValueError:
        return datetime.fromtimestamp(folder.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")


def _import_round_table(db, folder: Path, meta: dict):
    state = json.loads((folder / "session.json").read_text())
    argument = state.get("runner_argument") or {}
    options = meta.get("options") or {}
    sid = folder.name
    row = ResearchSession(
        id=sid,
        kind="round_table",
        strong_model_id=model_row(db, _spec(options.get("strongModel"), DEFAULT_STRONG)).id,
        fast_model_id=model_row(db, _spec(options.get("fastModel"), DEFAULT_FAST)).id,
        search=options.get("search") or "searxng",
        results_per_query=int(options.get("resultsPerQuery") or argument.get("retrieve_top_k") or 6),
        experts=int(options.get("experts") or argument.get("warmstart_max_num_experts") or 3),
        created_at=_created(folder, meta),
    )
    db.add(row)
    db.flush()
    add_topic_turn(db, sid, meta.get("topic") or argument.get("topic") or sid)
    _stage_jobs(db, sid, folder / "log.jsonl", row.strong_model.spec, row.created_at)
    history = state.get("conversation_history") or []
    if history:
        save_round_table(db, sid, state, None, "discussion")
        briefing = meta.get("briefingTurns")
        if briefing is None:
            briefing = 0
            for turn in history:
                if not (turn.get("role") or "").startswith(BRIEFING_ROLE):
                    break
                briefing += 1
        conversation = db.scalar(select(Thread.id).where(Thread.session_id == sid, Thread.kind == "conversation"))
        db.execute(
            update(Turn).where(Turn.thread_id == conversation, Turn.position >= 1, Turn.position <= briefing).values(phase="briefing")
        )
    else:
        # A warm start that never finished: an open job, after whatever the log holds.
        latest = db.scalar(select(Job.ended_at).where(Job.session_id == sid).order_by(Job.ended_at.desc()).limit(1))
        db.add(Job(id=f"imported-{sid[:60]}-open", session_id=sid, op="warm_start", started_at=latest or row.created_at))
    reports = meta.get("reports") or []
    for report in reports:
        path = folder / report.get("file", "")
        if path.is_file():
            save_report(db, sid, path.read_text(), int(report.get("atTurn") or len(history)), None)
    if not reports and (folder / "report.md").exists():
        save_report(db, sid, (folder / "report.md").read_text(), len(history), None)


def _import_article(db, folder: Path, meta: dict):
    options = meta.get("options") or {}
    sid = folder.name
    row = ResearchSession(
        id=sid,
        kind="article",
        strong_model_id=model_row(db, _spec(options.get("strongModel"), DEFAULT_STRONG)).id,
        fast_model_id=model_row(db, _spec(options.get("fastModel"), DEFAULT_FAST)).id,
        search=options.get("search") or "searxng",
        results_per_query=int(options.get("resultsPerQuery") or 3),
        perspectives=int(options.get("perspectives") or 3),
        questions=int(options.get("questions") or 3),
        created_at=_created(folder, meta),
    )
    db.add(row)
    db.flush()
    add_topic_turn(db, sid, meta.get("topic") or sid)
    out = folder / (meta.get("stormDir") or "")
    files = article_store.FILES
    started = _iso(meta.get("updated")) or row.created_at
    finished = (out / files["polished"]).exists()
    job = Job(id=f"imported-{sid[:60]}-run", session_id=sid, op="run", started_at=row.created_at,
              ended_at=started if finished else None, outcome="done" if finished else None)
    db.add(job)
    db.flush()
    history = out / "llm_call_history.jsonl"
    if history.exists():
        _add_calls(db, job.id, row.created_at, (json.loads(l) for l in history.read_text().splitlines() if l.strip()),
                   row.strong_model.spec)
    if (out / files["conversation_log"]).exists() and article_store.storm_has_research(out):
        article_store.import_research(db, sid, out, job.id)
        if (out / files["outline"]).exists():
            article_store.import_outline(db, sid, out, job.id)
        if (out / files["article"]).exists() and (out / files["references"]).exists():
            article_store.import_article(db, sid, out, job.id)
            if finished:
                article_store.import_polished(db, sid, out, job.id)


def import_legacy_sessions(database: Database, root: Path) -> int:
    imported = 0
    archive = root.parent / f"{root.name}.imported"
    for folder in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        meta_path = folder / "meta.json"
        meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
        mode = meta.get("mode") or ("costorm" if (folder / "session.json").exists() else None)
        if mode is None:
            continue
        with database.read() as db:
            if db.get(ResearchSession, folder.name) is not None:
                continue
        try:
            with database.write() as db:
                if mode == "costorm":
                    _import_round_table(db, folder, meta)
                else:
                    _import_article(db, folder, meta)
        except Exception:  # noqa: BLE001 - one bad folder must not stop the others or the server
            log.exception("Could not import %s; it stays where it is", folder)
            continue
        archive.mkdir(exist_ok=True)
        shutil.move(str(folder), str(archive / folder.name))
        imported += 1
    return imported
