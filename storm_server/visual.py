"""The visual version of a document: one model call per section, then validation.

A cited article or report is cut into sections (`# heading`) and subsections (`## heading`).
For each section the model picks, per subsection, the format that fits its content and
fills that format's JSON. The model never draws: the web UI draws each format from a fixed
set of renderers, so everything it returns is checked here before it is stored.

  * every subsection is covered, in order; one the model skipped or botched is shown as
    its own text;
  * citations are numbers the subsection itself uses and the document has a source for;
  * numbers in an evidence chart must appear in the text, and are marked as found (or not)
    in the cited source's stored passages;
  * text fields are short plain text.
"""

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

log = logging.getLogger("storm")

HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
FENCE = re.compile(r"^\s*(```|~~~)")
CITATION = re.compile(r"\[(\d+)\]")

INTRODUCTION = "Introduction"
ATTEMPTS = 3
MAX_TEXT = 300
CALLOUT_KINDS = ("caution", "open_question", "key_point")
#: Formats the model may choose; "text" is only ever our own fallback.
CHOOSABLE = ("lead", "flowchart", "tree", "concept_map", "comparison", "evidence", "bullets", "hub", "callout")


# --------------------------------------------------------------------------- cutting a document up


@dataclass
class Subsection:
    title: str
    text: str


@dataclass
class Unit:
    """A section: the text before its first subsection, then its subsections."""

    title: str
    intro: str
    subsections: List[Subsection] = field(default_factory=list)

    @property
    def markdown(self) -> str:
        parts = [self.intro.strip()] if self.intro.strip() else []
        parts += [f"## {s.title}\n{s.text.strip()}" for s in self.subsections]
        return "\n\n".join(parts)

    @property
    def cites(self) -> List[int]:
        return sorted({int(n) for n in CITATION.findall(self.markdown)})

    def parts(self) -> List[Subsection]:
        """What gets one block each, in order. A section with no subsections is one part."""
        if not self.subsections:
            return [Subsection(INTRODUCTION, self.intro.strip())]
        parts = [Subsection(INTRODUCTION, self.intro.strip())] if self.intro.strip() else []
        return parts + [Subsection(s.title, s.text.strip()) for s in self.subsections]


def _headings(lines: List[str]) -> List[tuple]:
    """(line number, level, title) of every heading outside code fences."""
    out, fenced = [], False
    for i, line in enumerate(lines):
        if FENCE.match(line):
            fenced = not fenced
            continue
        match = None if fenced else HEADING.match(line)
        if match:
            out.append((i, len(match.group(1)), match.group(2).strip()))
    return out


def split_document(markdown: str) -> List[Unit]:
    """Sections at the document's top heading level, subsections one level below.

    Text before the first section becomes a "summary" section. Deeper headings stay inside
    their subsection. A lone top-level heading is the document's title, not a section.
    """
    lines = markdown.splitlines()
    found = _headings(lines)
    whole = [Unit("summary", markdown.strip())] if markdown.strip() else []
    if not found:
        return whole
    top = min(level for _, level, _ in found)
    tops = [h for h in found if h[1] == top]
    title = tops[0][0] if len(tops) == 1 and any(level > top for _, level, _ in found) else None
    if title is not None:
        top += 1
    sections = [h for h in found if h[1] == top]
    if not sections:
        return whole
    subs = top + 1

    def body(start: int, stop: int) -> str:
        return "\n".join(l for i, l in enumerate(lines[start:stop], start) if i != title).strip()

    units: List[Unit] = []
    lead = body(0, sections[0][0])
    if lead:
        units.append(Unit("summary", lead))
    for i, (line_no, _, name) in enumerate(sections):
        end = sections[i + 1][0] if i + 1 < len(sections) else len(lines)
        inner = [h for h in found if line_no < h[0] < end and h[1] == subs]
        unit = Unit(name, body(line_no + 1, inner[0][0] if inner else end))
        for j, (sub_line, _, sub_name) in enumerate(inner):
            sub_end = inner[j + 1][0] if j + 1 < len(inner) else end
            unit.subsections.append(Subsection(sub_name, body(sub_line + 1, sub_end)))
        units.append(unit)
    return units


# --------------------------------------------------------------------------- the model's side

FORMATS = """
You render each subsection in exactly one of these formats. Pick by the shape of the content:

- "lead": the document's opening summary. {"answer": str (one sentence), "takeaways": [{"text": str, "cites": [int]}]} (4-7 takeaways)
- "flowchart": a procedure or sequence of steps. {"steps": [{"title": str, "text": str, "cites": [int], "decision": bool}]}
- "tree": parts of a whole, categories, a hierarchy. {"root": str, "branches": [{"label": str, "children": [{"label": str, "note": str, "cites": [int]}]}]}
- "concept_map": ideas that depend on or cause each other. {"nodes": [{"id": str, "label": str}], "edges": [{"from": id, "to": id, "label": str (a verb phrase), "cite": int}]} (5-12 nodes)
- "comparison": alternatives compared on the same attributes. {"columns": [str], "rows": [{"label": str, "cells": [str], "cites": [int]}]}
- "evidence": findings with numbers from studies. {"findings": [{"title": str, "series": [{"label": str, "value": number, "unit": str}], "note": str, "cite": int}]} Copy every number exactly as it appears in the text; never compute or round.
- "bullets": several parallel items of the same kind (principles, options, recommendations), shown as a bulleted list with a short paragraph under each bullet. {"items": [{"title": str, "text": str, "cites": [int]}]}
- "hub": one central idea with the factors around it. {"center": str, "spokes": [{"label": str, "text": str, "cites": [int]}]}
- "callout": a caution, limitation or open question. {"kind": "caution" | "open_question" | "key_point", "title": str, "text": str, "cites": [int]}
""".strip()

RULES = """
Rules:
- Return one block per title in the list of blocks, in that order, with "subsection" set to the title exactly as written. "Introduction" means the section's own text before its first subsection (or the whole section when it has none).
- Use only facts stated in the section text. Do not add knowledge of your own.
- Cite with the [n] numbers the text uses for that fact, and only numbers from this list: {cites}. Leave "cites" empty rather than guessing.
- Keep every text field short: at most 30 words. Plain language for someone new to the topic. No markdown and no [n] markers inside text fields.
- "why" says in one sentence why this format fits this content.
- Answer with JSON only, no prose and no code fences:
  {{"section_gist": str (one sentence), "blocks": [{{"subsection": str, "format": str, "why": str, "data": {{...}}}}]}}
""".strip()


TITLE_RULE = (
    '- This is the first section, so also give "document_title": a plain title for the whole document, at most 8 words, '
    "no quotes, no colon-subtitle, written as a noun phrase."
)


def prompt_for(topic: str, unit: Unit, first: bool = False) -> str:
    titles = [p.title for p in unit.parts()]
    rules = RULES.format(cites=unit.cites)
    if first:
        rules = rules.replace("- Answer with JSON only", TITLE_RULE + "\n- Answer with JSON only", 1).replace(
            '{{"section_gist"', '{{"document_title": str, "section_gist"'
        ).replace('{"section_gist"', '{"document_title": str, "section_gist"')
    return (
        "You turn one section of a long research document into visuals for visual learners who are new to the topic.\n\n"
        f"{FORMATS}\n\n{rules}\n\n"
        f"The document's topic: {topic}\n"
        f"Section title: {unit.title}\n"
        f"Blocks to return, in order: {json.dumps(titles)}\n\n"
        f"Section text:\n{unit.markdown}"
    )


def parse_json(text: str) -> dict:
    text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in the reply")
    data = json.loads(text[start : end + 1])
    if not isinstance(data, dict) or not isinstance(data.get("blocks"), list):
        raise ValueError("the reply has no list of blocks")
    return data


# --------------------------------------------------------------------------- checking what came back


def clip(value, limit: int = MAX_TEXT) -> str:
    """Short plain text: no markdown emphasis, no [n] markers, one line, cut at a word."""
    text = value if isinstance(value, str) else ("" if value is None else str(value))
    text = CITATION.sub("", text)
    text = re.sub(r"\*\*|__|`", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def number_forms(value: float) -> set:
    """The ways a number is written in running text."""
    forms = {str(value), f"{value:g}"}
    if float(value).is_integer():
        forms |= {str(int(value)), f"{int(value):,}"}
    if 0 < abs(value) < 1:
        forms.add(f"{value:g}".replace("0.", ".", 1))
    return forms


def contains_number(text: str, value: float) -> bool:
    return any(
        re.search(rf"(?<![\w.]){re.escape(form)}(?!\w|\.\d)", text) for form in number_forms(value)
    )


class Checker:
    """Normalizes one block's data against one section. Each method returns the cleaned
    data, or None when the block cannot be shown in that format."""

    def __init__(self, unit: Unit, sources: Dict[int, dict]):
        self.text = unit.markdown
        self.allowed = {n for n in unit.cites if n in sources}
        self.sources = sources

    def cites(self, value) -> List[int]:
        out: List[int] = []
        for n in value if isinstance(value, list) else []:
            try:
                n = int(n)
            except (TypeError, ValueError):
                continue
            if n in self.allowed and n not in out:
                out.append(n)
        return out

    def cite(self, value) -> int:
        found = self.cites([value])
        return found[0] if found else 0

    @staticmethod
    def items(value, limit: int) -> List[dict]:
        return [v for v in value if isinstance(v, dict)][:limit] if isinstance(value, list) else []

    def lead(self, d: dict):
        takeaways = [
            {"text": clip(t.get("text")), "cites": self.cites(t.get("cites"))}
            for t in self.items(d.get("takeaways"), 8)
            if clip(t.get("text"))
        ]
        answer = clip(d.get("answer"))
        return {"answer": answer, "takeaways": takeaways} if answer or takeaways else None

    def flowchart(self, d: dict):
        steps = [
            {
                "title": clip(s.get("title"), 80),
                "text": clip(s.get("text")),
                "cites": self.cites(s.get("cites")),
                "decision": s.get("decision") is True,
            }
            for s in self.items(d.get("steps"), 12)
            if clip(s.get("title")) or clip(s.get("text"))
        ]
        return {"steps": steps} if len(steps) >= 2 else None

    def tree(self, d: dict):
        branches = []
        for b in self.items(d.get("branches"), 12):
            if not clip(b.get("label"), 80):
                continue
            children = [
                {"label": clip(c.get("label"), 80), "note": clip(c.get("note")), "cites": self.cites(c.get("cites"))}
                for c in self.items(b.get("children"), 12)
                if clip(c.get("label"), 80)
            ]
            branches.append({"label": clip(b.get("label"), 80), "children": children})
        root = clip(d.get("root"), 80)
        return {"root": root, "branches": branches} if root and branches else None

    def concept_map(self, d: dict):
        nodes, seen = [], set()
        for n in self.items(d.get("nodes"), 16):
            node_id, label = str(n.get("id", "")).strip(), clip(n.get("label"), 80)
            if node_id and label and node_id not in seen:
                seen.add(node_id)
                nodes.append({"id": node_id, "label": label})
        edges = []
        for e in self.items(d.get("edges"), 30):
            source, target = str(e.get("from", "")).strip(), str(e.get("to", "")).strip()
            if source in seen and target in seen and source != target:
                edges.append({"from": source, "to": target, "label": clip(e.get("label"), 60), "cite": self.cite(e.get("cite"))})
        return {"nodes": nodes, "edges": edges} if len(nodes) >= 2 and edges else None

    def comparison(self, d: dict):
        columns = [clip(c, 60) for c in d.get("columns", []) if clip(c, 60)] if isinstance(d.get("columns"), list) else []
        rows = []
        for r in self.items(d.get("rows"), 16):
            cells = [clip(c) for c in r.get("cells", [])] if isinstance(r.get("cells"), list) else []
            cells = (cells + [""] * len(columns))[: len(columns)]
            if clip(r.get("label"), 80):
                rows.append({"label": clip(r.get("label"), 80), "cells": cells, "cites": self.cites(r.get("cites"))})
        return {"columns": columns, "rows": rows} if columns and rows else None

    def evidence(self, d: dict):
        findings = []
        for f in self.items(d.get("findings"), 8):
            cite = self.cite(f.get("cite"))
            series = []
            for s in self.items(f.get("series"), 8):
                try:
                    value = float(s.get("value"))
                except (TypeError, ValueError):
                    continue
                # A number the model computed or misremembered is dropped, not shown.
                if clip(s.get("label"), 60) and contains_number(self.text, value):
                    series.append({"label": clip(s.get("label"), 60), "value": value, "unit": clip(s.get("unit"), 20)})
            if not series or not clip(f.get("title"), 120):
                continue
            passages = " ".join(self.sources.get(cite, {}).get("snippets", [])) if cite else ""
            findings.append(
                {
                    "title": clip(f.get("title"), 120),
                    "series": series,
                    "note": clip(f.get("note")),
                    "cite": cite,
                    "verified": bool(passages) and all(contains_number(passages, s["value"]) for s in series),
                }
            )
        return {"findings": findings} if findings else None

    def bullets(self, d: dict):
        items = [
            {"title": clip(i.get("title"), 120), "text": clip(i.get("text")), "cites": self.cites(i.get("cites"))}
            for i in self.items(d.get("items"), 16)
            if clip(i.get("title"), 120) or clip(i.get("text"))
        ]
        return {"items": items} if items else None

    def hub(self, d: dict):
        spokes = [
            {"label": clip(s.get("label"), 80), "text": clip(s.get("text")), "cites": self.cites(s.get("cites"))}
            for s in self.items(d.get("spokes"), 10)
            if clip(s.get("label"), 80)
        ]
        center = clip(d.get("center"), 80)
        return {"center": center, "spokes": spokes} if center and spokes else None

    def callout(self, d: dict):
        kind = d.get("kind") if d.get("kind") in CALLOUT_KINDS else "key_point"
        title, text = clip(d.get("title"), 120), clip(d.get("text"))
        return {"kind": kind, "title": title, "text": text, "cites": self.cites(d.get("cites"))} if title or text else None


def text_block(part: Subsection) -> dict:
    return {"subsection": part.title, "format": "text", "why": "", "data": {}, "original": part.text}


def normalize_section(unit: Unit, result: Optional[dict], sources: Dict[int, dict]) -> dict:
    """The stored shape of one section: one validated block per part, in order."""
    checker = Checker(unit, sources)
    listed = [b for b in (result or {}).get("blocks", []) if isinstance(b, dict)]
    chosen: Dict[str, dict] = {}
    for block in listed:
        if isinstance(block.get("subsection"), str):
            chosen.setdefault(block["subsection"].strip().lower(), block)
    parts = unit.parts()
    blocks = []
    for i, part in enumerate(parts):
        # A block under another name still belongs to its place when the model returned one block per part.
        block = chosen.get(part.title.strip().lower()) or (listed[i] if len(listed) == len(parts) else None)
        data, fmt = None, block.get("format") if block else None
        if fmt in CHOOSABLE and isinstance(block.get("data"), dict):
            data = getattr(checker, fmt)(block["data"])
        if data is None:
            blocks.append(text_block(part))
        else:
            blocks.append(
                {"subsection": part.title, "format": fmt, "why": clip(block.get("why")), "data": data, "original": part.text}
            )
    title = "Summary" if unit.title.strip().lower() == "summary" else unit.title
    return {"title": title, "gist": clip((result or {}).get("section_gist")), "blocks": blocks}


# --------------------------------------------------------------------------- the pass


def ask(lm: Callable, topic: str, unit: Unit, first: bool = False) -> Optional[dict]:
    """One section's reply as parsed JSON. None if the model never produced usable JSON."""
    for attempt in range(1, ATTEMPTS + 1):
        reply = lm(prompt_for(topic, unit, first))
        text = reply[0] if isinstance(reply, list) else reply
        try:
            return parse_json(text if isinstance(text, str) else str(text))
        except (ValueError, json.JSONDecodeError) as e:
            log.warning("Visual pass, section %r: unusable reply (%s), attempt %d of %d", unit.title, e, attempt, ATTEMPTS)
    return None


@dataclass
class Drawing:
    """What the pass made: validated sections, and the model's title for the document (empty if it gave none)."""

    sections: List[dict]
    title: str = ""


def make_visual(
    lm: Callable,
    topic: str,
    markdown: str,
    sources: Dict[int, dict],
    progress: Optional[Callable[[int, int], None]] = None,
    check_stop: Optional[Callable[[], None]] = None,
    workers: int = 4,
) -> Drawing:
    """Sections of validated blocks for a document, and a title for it.

    `sources`: number -> {"snippets": [...]}, for the numbers the document cites. A failure
    of the model call itself (limit, sign-in, network) is raised; a reply that cannot be
    used leaves that section as text.
    """
    units = split_document(markdown)
    if not units:
        return Drawing([])
    done, title = 0, ""

    def one(indexed) -> dict:
        nonlocal done, title
        index, unit = indexed
        if check_stop:
            check_stop()
        result = ask(lm, topic, unit, first=index == 0)
        if index == 0:
            title = clip((result or {}).get("document_title"), 90).strip(" .\"'")
        section = normalize_section(unit, result, sources)
        done += 1
        if progress:
            progress(done, len(units))
        return section

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return Drawing(list(pool.map(one, enumerate(units))), title)
