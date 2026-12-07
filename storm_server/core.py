"""Engine setup shared by every session: models, search, embeddings, credentials, storage.

Upstream Co-STORM hard-codes OpenAI/Azure embeddings and STORM loads its own
sentence-transformers model. This module swaps in:
  * models from the providers in providers.py: a Claude Pro/Max subscription
    (`./storm login`), an Anthropic API key, or an OpenAI API key
  * web search through the search providers in search.py (Keenable or SearXNG)
  * one local sentence-transformers encoder for both engines (Anthropic has no
    embeddings API)
"""

import logging
import os
import re
import threading
import warnings
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Union

warnings.filterwarnings("ignore")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

# STORM_* names are accepted alongside the COSTORM_* ones the credential code reads.
for _name in ("OAUTH_DIR", "OPENCODE_DB", "LM_CACHE", "EMBEDDER", "AUTH", "STRONG_MODEL", "FAST_MODEL"):
    if f"STORM_{_name}" in os.environ and f"COSTORM_{_name}" not in os.environ:
        os.environ[f"COSTORM_{_name}"] = os.environ[f"STORM_{_name}"]

import numpy as np
import toml
from sentence_transformers import SentenceTransformer

import knowledge_storm.collaborative_storm.engine as costorm_engine
import knowledge_storm.storm_wiki.modules.storm_dataclass as storm_dataclass
from knowledge_storm.collaborative_storm.engine import (
    CollaborativeStormLMConfigs,
    CoStormRunner,
    RunnerArgument,
)
from knowledge_storm.dataclass import ConversationTurn, KnowledgeBase
from knowledge_storm.logging_wrapper import LoggingWrapper
from knowledge_storm.storm_wiki.engine import STORMWikiLMConfigs

from . import anthropic_oauth, providers
from .providers import CredentialError
from .search import WebSearchRM, search_provider

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STRONG = "agy-acp/gemini-4-neon-high"
DEFAULT_FAST = "agy-acp/gemini-4-hydrogen-medium"
DEFAULT_EMBEDDER = "BAAI/bge-small-en-v1.5"

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
for noisy in ("sentence_transformers", "httpx", "LiteLLM", "litellm", "trafilatura"):
    logging.getLogger(noisy).setLevel(logging.ERROR)
log = logging.getLogger("storm")


def load_secrets(path: Path = ROOT / "secrets.toml"):
    if path.exists():
        for k, v in toml.load(path).items():
            os.environ.setdefault(k, str(v))


load_secrets()


@dataclass
class Settings:
    """Defaults for new sessions; every field can be overridden per session."""

    strong_model: str = field(default_factory=lambda: os.getenv("COSTORM_STRONG_MODEL", DEFAULT_STRONG))
    fast_model: str = field(default_factory=lambda: os.getenv("COSTORM_FAST_MODEL", DEFAULT_FAST))
    auth: str = field(default_factory=lambda: os.getenv("COSTORM_AUTH", "auto"))
    #: Session folders of earlier versions, imported into the database on start.
    legacy_sessions_dir: Path = field(default_factory=lambda: Path(os.getenv("STORM_SESSIONS_DIR", ROOT / "sessions")))
    #: None: the XDG location (store.db.default_db_path).
    db_path: Optional[Path] = None


# --------------------------------------------------------------------------- embeddings


class LocalEncoder:
    """Drop-in replacement for knowledge_storm.encoder.Encoder backed by sentence-transformers."""

    _model = None
    _lock = threading.Lock()

    def __init__(self, *_, **__):
        with LocalEncoder._lock:
            if LocalEncoder._model is None:
                name = os.getenv("COSTORM_EMBEDDER", DEFAULT_EMBEDDER)
                LocalEncoder._model = SentenceTransformer(name, device="cpu")
        self.model = LocalEncoder._model
        self.total_token_usage = 0

    def get_total_token_usage(self, reset: bool = False) -> int:
        return 0

    def encode(self, texts: Union[str, List[str]], max_workers: int = 5) -> np.ndarray:
        if isinstance(texts, str):
            return self.model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
        if len(texts) == 0:
            return np.zeros((0, self.model.get_sentence_embedding_dimension()))
        return self.model.encode(
            list(texts), normalize_embeddings=True, batch_size=32, show_progress_bar=False
        )


# Co-STORM constructs Encoder() internally with no arguments, and STORM's information
# table loads paraphrase-MiniLM-L6-v2 by name; both get the one local encoder.
costorm_engine.Encoder = LocalEncoder
storm_dataclass.SentenceTransformer = LocalEncoder


# --------------------------------------------------------------------------- retrieval


def make_retriever(search_id: Optional[str], k: int, on_problem=None) -> WebSearchRM:
    return WebSearchRM(search_provider(search_id), LocalEncoder(), k=k, on_problem=on_problem)


# --------------------------------------------------------------------------- credentials


def auth_status() -> dict:
    """The Claude credential in detail, for `./storm auth-status`."""
    store = anthropic_oauth.current_store()
    token = store.read()
    status = {
        "subscription": token is not None,
        "store": store.describe(),
        "tokenMinutesLeft": None,
        "apiKey": bool(os.getenv("ANTHROPIC_API_KEY")),
    }
    if token is not None:
        status["tokenMinutesLeft"] = round((token.expires - datetime.now().timestamp()) / 60)
    try:
        status["using"] = providers.resolve("claude-sonnet-5-5")[0].label
    except CredentialError as e:
        status["using"] = None
        status["problem"] = str(e)
    return status


# --------------------------------------------------------------------------- models


def _lm_factory(strong: str, fast: str, recorder, auth: Optional[str] = None):
    """Both models resolved up front, so a missing credential fails before any work."""
    resolved = {"strong": providers.resolve(strong, auth), "fast": providers.resolve(fast, auth)}

    def lm(which: str, max_tokens: int, purpose: str):
        provider, model = resolved[which]
        client = provider.make_lm(model, max_tokens)
        return recorder.attach(client, purpose, f"{provider.id}/{model}") if recorder else client

    return lm


def build_costorm_lm_config(strong: str, fast: str, recorder=None, auth: Optional[str] = None) -> CollaborativeStormLMConfigs:
    lm = _lm_factory(strong, fast, recorder, auth)
    cfg = CollaborativeStormLMConfigs()
    cfg.set_question_answering_lm(lm("strong", 1000, "question_answering_lm"))
    cfg.set_discourse_manage_lm(lm("fast", 500, "discourse_manage_lm"))
    cfg.set_utterance_polishing_lm(lm("strong", 2000, "utterance_polishing_lm"))
    cfg.set_warmstart_outline_gen_lm(lm("strong", 500, "warmstart_outline_gen_lm"))
    cfg.set_question_asking_lm(lm("strong", 300, "question_asking_lm"))
    cfg.set_knowledge_base_lm(lm("fast", 1000, "knowledge_base_lm"))
    return cfg


def build_storm_lm_config(strong: str, fast: str, recorder=None, auth: Optional[str] = None) -> STORMWikiLMConfigs:
    """The same split as upstream's example: a cheap model converses, a strong one writes.

    Upstream's token limits (500/500/400/700/4000) suit its GPT example; Claude writes
    longer and was cut off mid-sentence in answers, perspective lists, outlines,
    sections and the lead (written by article_gen_lm), so the limits are raised.
    """
    lm = _lm_factory(strong, fast, recorder, auth)
    cfg = STORMWikiLMConfigs()
    cfg.set_conv_simulator_lm(lm("fast", 1200, "conv_simulator_lm"))
    cfg.set_question_asker_lm(lm("fast", 1000, "question_asker_lm"))
    cfg.set_outline_gen_lm(lm("strong", 3000, "outline_gen_lm"))
    cfg.set_article_gen_lm(lm("strong", 2500, "article_gen_lm"))
    cfg.set_article_polish_lm(lm("strong", 6000, "article_polish_lm"))
    return cfg


# --------------------------------------------------------------------------- Co-STORM runners


def costorm_argument(topic: str, results_per_query: int, experts: int) -> RunnerArgument:
    return RunnerArgument(
        topic=topic,
        retrieve_top_k=results_per_query,
        warmstart_max_num_experts=experts,
        max_thread_num=4,
        max_search_thread=3,
    )


def build_costorm_runner(argument: RunnerArgument, lm_config, rm, callback, state: Optional[dict] = None) -> CoStormRunner:
    """A runner, continuing from `state` (store.round_table.load_round_table) if given."""
    runner = CoStormRunner(
        lm_config=lm_config,
        runner_argument=argument,
        logging_wrapper=LoggingWrapper(lm_config),
        rm=rm,
        callback_handler=callback,
    )
    if state:
        runner.conversation_history = [ConversationTurn.from_dict(t) for t in state["conversation_history"]]
        runner.warmstart_conv_archive = [ConversationTurn.from_dict(t) for t in state["warmstart_conv_archive"]]
        runner.discourse_manager.deserialize_experts(state["experts"])
        runner.knowledge_base = KnowledgeBase.from_dict(
            data=state["knowledge_base"],
            knowledge_base_lm=lm_config.knowledge_base_lm,
            node_expansion_trigger_count=argument.node_expansion_trigger_count,
            encoder=runner.encoder,
        )
        runner.knowledge_base.update_all_info_path()
    return runner


def slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60] or "session"
