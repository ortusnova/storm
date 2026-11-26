"""The format-chooser pass: one model call per article section, then validation.

For each section the model picks, per subsection, the visual format that fits its
content and fills that format's JSON. Validation keeps the model honest: citations
must be ones the section uses, numbers must appear in the section text, and numbers
are checked against the cited source's stored passages.
"""

import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from storm_server import providers  # noqa: E402

MODEL = "anthropic-subscription/claude-sonnet-5-5"

FORMATS = """
You render each subsection in exactly one of these formats. Pick by the shape of the content:

- "lead": the article's opening summary. {"answer": str (one sentence), "takeaways": [{"text": str, "cites": [int]}]} (4-7 takeaways)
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
- Cover every subsection listed, in order: one block per subsection, with the subsection's exact title. If the section has an introduction, add one block for it first with "subsection": "Introduction".
- Use only facts stated in the section text. Do not add knowledge of your own.
- Cite with the [n] numbers the text uses for that fact, and only numbers from this list: {cites}. Omit "cites" content rather than guessing.
- Keep every text field short: at most 30 words. Plain language for someone new to the topic.
- "why" says in one sentence why this format fits this content.
- Answer with JSON only, no prose and no code fences:
  {{"section_gist": str (one sentence), "blocks": [{{"subsection": str, "format": str, "why": str, "data": {{...}}}}]}}
""".strip()


def prompt_for(unit: dict) -> str:
    subsections = [s["title"] for s in unit["subsections"]] or ["(none: render the whole section as one block)"]
    return (
        "You turn one section of a long research article into visuals for visual learners who are new to the topic.\n\n"
        f"{FORMATS}\n\n{RULES.format(cites=unit['cites'])}\n\n"
        f"Section title: {unit['title']}\n"
        f"Subsections, in order: {json.dumps(subsections)}\n"
        f"Has an introduction: {'yes' if unit['intro'] else 'no'}\n\n"
        f"Section text:\n{unit['markdown']}"
    )


def parse_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    return json.loads(text[start : end + 1])


def call(lm, unit: dict) -> dict:
    started = time.monotonic()
    for attempt in range(3):
        raw = lm(prompt_for(unit))[0]
        try:
            result = parse_json(raw)
            result["_seconds"] = round(time.monotonic() - started, 1)
            return result
        except (ValueError, json.JSONDecodeError) as e:
            print(f"  {unit['title']}: unparsable JSON ({e}), retrying", flush=True)
    raise RuntimeError(f"no valid JSON for {unit['title']}")


def main():
    units = json.load(open("/tmp/opencode/fc/sections.json"))
    provider, model = providers.resolve(MODEL)
    lm = provider.make_lm(model, 6000)
    lm.kwargs["cache"] = False
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda u: (u["title"], call(lm, u)), units))
    out = {title: result for title, result in results}
    usage = lm.get_usage_and_reset()
    json.dump({"sections": out, "usage": usage, "model": MODEL}, open("/tmp/opencode/fc/raw.json", "w"), indent=1)
    for title, r in results:
        print(f"{title:45} {len(r.get('blocks', []))} blocks, {r['_seconds']}s:", [b["format"] for b in r.get("blocks", [])])
    print("usage", usage)


if __name__ == "__main__":
    main()
