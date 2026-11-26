"""Stand-ins for CoStormRunner and STORMWikiRunner: same callbacks and outputs, no models.

They record their "model calls" through the session's real recorder, so token use and
prompts go through the same path as in a real run.
"""

import json
import re
import threading
from pathlib import Path

#: Clear to make the next fake turn wait, to observe a job while it runs.
GATE = threading.Event()
GATE.set()

STRONG = "anthropic-subscription/claude-sonnet-5-5"


def info(n: int, question: str = "") -> dict:
    return {
        "url": f"https://example.org/{n}?utm_source=x#top",
        "title": f"Source {n}",
        "description": f"About {n}",
        "snippets": [f"snippet {n}", "shared passage"],
        "meta": {"question": question, "query": f"query {n}"} if question else {},
        "citation_uuid": -1,
    }


def call(session, prompt: str, output: str, prompt_tokens: int, completion_tokens: int, purpose: str = "fake_lm"):
    session.recorder.record(
        purpose=purpose,
        model_spec=STRONG,
        messages=[{"role": "user", "content": prompt}],
        outputs=[output],
        usage={"input_tokens": prompt_tokens, "output_tokens": completion_tokens},
        started="2026-01-01T00:00:00+00:00",
        duration_ms=5,
        error=None,
    )


class FakeTurn:
    def __init__(self, role, utterance, utterance_type="Potential Answer", queries=(), retrieved=()):
        self.role = role
        self.role_description = "Knows things" if role == "Fake expert" else ""
        self.utterance = utterance
        self.raw_utterance = utterance
        self.utterance_type = utterance_type
        self.queries = list(queries)
        self.retrieved = list(retrieved)

    def to_dict(self):
        return {
            "utterance": self.utterance,
            "raw_utterance": self.raw_utterance,
            "role": self.role,
            "role_description": self.role_description,
            "queries": self.queries,
            "utterance_type": self.utterance_type,
            "claim_to_make": "",
            "raw_retrieved_info": self.retrieved,
            "cited_info": None,
        }


class FakeKnowledgeBase:
    def __init__(self):
        self.infos = {}
        self.tree = {"name": "root", "content": [], "children": [], "parent": None}
        self.reorganized = 0

    def add(self, section: str, n: int):
        self.infos[str(n)] = {**info(n), "citation_uuid": n}
        for child in self.tree["children"]:
            if child["name"] == section:
                child["content"].append(n)
                return
        self.tree["children"].append({"name": section, "content": [n], "children": [], "parent": "root"})

    def reorganize(self):
        self.reorganized += 1

    def to_dict(self):
        return {"topic": "t", "tree": self.tree, "info_uuid_to_info_dict": self.infos, "info_hash_to_uuid_dict": {}}


class FakeCoStormRunner:
    def __init__(self, session):
        from storm_server.costorm_session import ProgressEvents

        self.session = session
        self.callback = ProgressEvents(session)
        self.conversation_history = []
        self.knowledge_base = FakeKnowledgeBase()
        self.next_source = 1

    def _cite(self, section: str) -> int:
        n = self.next_source
        self.next_source += 1
        self.knowledge_base.add(section, n)
        return n

    def warm_start(self):
        self.callback.on_warmstart_update(message="Finding experts")
        a, b = self._cite("Background"), self._cite("History")
        self.conversation_history = [
            FakeTurn("Background discussion moderator", "What is it?", "Original Question"),
            FakeTurn("Background discussion expert", f"It is old [{a}] and new [{b}]."),
        ]
        call(self.session, "warm start prompt", "warm start answer", 100, 10)

    def step(self, user_utterance: str = ""):
        if user_utterance:
            turn = FakeTurn("Guest", user_utterance, "Original Question")
            self.conversation_history.append(turn)
            return turn
        GATE.wait(10)
        self.callback.on_turn_policy_planning_start()
        self.callback.on_expert_information_collection_start()
        self.callback.on_expert_information_collection_end(info=[1, 2, 3])
        n = self._cite("Discussion")
        turn = FakeTurn(
            "Moderator", f"Turn {len(self.conversation_history)} [{n}]", queries=["q", "  q "], retrieved=[info(n), info(n)]
        )
        self.conversation_history.append(turn)
        call(self.session, f"step prompt {n}", turn.utterance, 50, 5)
        return turn

    def generate_report(self):
        return "# Report\n\nBased on [1] and [99]."

    def to_dict(self):
        return {
            "runner_argument": {},
            "lm_config": {},
            "conversation_history": [t.to_dict() for t in self.conversation_history],
            "warmstart_conv_archive": [],
            "experts": [{"topic": "t", "role_name": "Fake expert", "role_description": "Knows things"}],
            "knowledge_base": self.knowledge_base.to_dict(),
        }

    def dump_logging_and_reset(self):
        return {"conv turn: 1 stage": {"total_wall_time": 0.1, "lm_history": ["left out of the log"]}}


class FakeDialogueTurn:
    def __init__(self, q, a, results):
        self.q, self.a, self.results = q, a, results

    def log(self):
        return {"user_utterance": self.q, "agent_utterance": self.a, "search_queries": ["q"], "search_results": self.results}


class PolishedArticle:
    def __init__(self, index):
        self.reference = {"url_to_unified_index": index, "url_to_info": {}}


class FakeStormRunner:
    def __init__(self, session, scratch: Path, fail_at=None, no_sources=False):
        self.session = session
        self.out = scratch / "fake_topic"
        self.out.mkdir(parents=True, exist_ok=True)
        self.article_output_dir = str(self.out)
        self.fail_at = fail_at
        self.no_sources = no_sources
        self.calls = []

    def _maybe_fail(self, stage):
        self.calls.append(stage)
        if self.fail_at == stage:
            raise RuntimeError(f"boom in {stage}")

    def run_knowledge_curation_module(self, callback_handler=None):
        self._maybe_fail("research")
        callback_handler.on_identify_perspective_start()
        callback_handler.on_identify_perspective_end(perspectives=["Basic fact writer: covers the basics", "Historian"])
        callback_handler.on_information_gathering_start()
        results = [] if self.no_sources else [info(1, "Who?")]
        callback_handler.on_dialogue_turn_end(dlg_turn=FakeDialogueTurn("Who?", "Them [1]", results))
        log = [
            {"perspective": "Basic fact writer: covers the basics", "dlg_turns": [FakeDialogueTurn("Who?", "Them [1]", results).log()]},
            {"perspective": "Historian", "dlg_turns": []},
        ]
        (self.out / "conversation_log.json").write_text(json.dumps(log))
        (self.out / "raw_search_results.json").write_text("{}")
        call(self.session, "research prompt", "Them", 30, 3)
        return "table"

    def _load_information_table_from_local_fs(self, path):
        assert json.loads(Path(path).read_text())[0]["perspective"] == "Basic fact writer: covers the basics"
        return "table"

    def run_outline_generation_module(self, information_table=None, callback_handler=None):
        self._maybe_fail("outline")
        callback_handler.on_information_organization_start()
        callback_handler.on_direct_outline_generation_end(outline="# Draft")
        callback_handler.on_outline_refinement_end(outline="# History\n## Early")
        (self.out / "storm_gen_outline.txt").write_text("# History\n## Early")
        (self.out / "direct_gen_outline.txt").write_text("# Draft")
        return "outline"

    def _load_outline_from_local_fs(self, topic, path):
        assert Path(path).read_text().startswith("# History")
        return "outline"

    def run_article_generation_module(self, outline=None, information_table=None, callback_handler=None):
        self._maybe_fail("article")
        (self.out / "storm_gen_article.txt").write_text("# History\n\nIt began [1]. Later [2].")
        refs = {
            "url_to_unified_index": {"https://example.org/1": 1, "https://example.org/2": 2},
            "url_to_info": {"https://example.org/1": info(1), "https://example.org/2": info(2)},
        }
        (self.out / "url_to_info.json").write_text(json.dumps(refs))
        return "draft"

    def _load_draft_article_from_local_fs(self, topic, article_path, refs_path):
        assert json.loads(Path(refs_path).read_text())["url_to_unified_index"]
        return "draft"

    def run_article_polishing_module(self, draft_article=None, remove_duplicate=False):
        self._maybe_fail("polish")
        # Like STORM: the lead cites source 2 first, so polishing renumbers 2→1 and 1→2,
        # and only the returned article knows it.
        (self.out / "storm_gen_article_polished.txt").write_text(
            "# summary\n\nAbout what came later [1].\n\n# History\n\nIt began [2]. Later [1]."
        )
        call(self.session, "polish prompt", "Lead", 7, 3)
        return PolishedArticle({"https://example.org/2": 1, "https://example.org/1": 2})

    def post_run(self):
        self.calls.append("post_run")


class FakeVisualLM:
    """The model of the visual pass: answers each section's prompt as a well-behaved model would.

    `options["visual"]`: None answers properly; "garbage" fails the first reply of every call
    with text that is not JSON; "boom" raises, as a plan limit or a lost connection does.
    """

    def __init__(self, options):
        self.options = options
        self.fumbled = set()

    def log_usage(self, usage):
        pass

    def __call__(self, prompt=None, messages=None, **kwargs):
        self.log_usage({"input_tokens": 40, "output_tokens": 10})
        self.options["visual_prompts"].append(prompt)
        mode = self.options.get("visual")
        if mode == "boom":
            raise RuntimeError("the connection dropped")
        key = prompt.split("Section text:")[0]
        if mode == "garbage" and key not in self.fumbled:
            self.fumbled.add(key)
            return ["Sorry, here is a visual: (none)"]
        return [json.dumps(self.answer(prompt))]

    @staticmethod
    def answer(prompt: str) -> dict:
        cites = json.loads(re.search(r"only numbers from this list: (\[.*?\])", prompt).group(1))
        titles = json.loads(re.search(r"Subsections, in order: (\[.*\])", prompt).group(1))
        title = re.search(r"Section title: (.*)", prompt).group(1)
        if titles[0].startswith("(none"):
            titles = ["Introduction"]
        elif "Has an introduction: yes" in prompt:
            titles = ["Introduction"] + titles
        blocks = []
        for name in titles:
            if title == "summary":
                data = {"answer": "It is a thing.", "takeaways": [{"text": "**Bold** point [1]", "cites": cites[:1] + [999]}]}
                blocks.append({"subsection": name, "format": "lead", "why": "An opening.", "data": data})
            else:
                data = {"items": [{"title": name, "text": "Something happened.", "cites": cites[:1] + [999]}]}
                blocks.append({"subsection": name, "format": "bullets", "why": "Parallel points.", "data": data})
        return {"section_gist": f"About {title}.", "blocks": blocks}
