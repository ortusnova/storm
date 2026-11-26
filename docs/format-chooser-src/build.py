"""Builds format-chooser.html: the model pass's blocks, validated, rendered per section."""

import json
import re
from pathlib import Path

raw = json.load(open("/tmp/opencode/fc/raw.json"))
units = json.load(open("/tmp/opencode/fc/sections.json"))
snap = json.load(open("/tmp/opencode/s.json"))
sources = snap["article"]["sources"]


def num_forms(v):
    v = float(v)
    forms = {str(v), f"{v:g}"}
    if v < 1:
        forms.add(f"{v:g}".lstrip("0"))
    return forms


sections = []
for unit in units:
    result = raw["sections"][unit["title"]]
    originals = {"Introduction": unit["intro"]}
    originals.update({s["title"]: s["text"] for s in unit["subsections"]})
    blocks = []
    for block in result["blocks"]:
        if block["format"] == "cards":
            block = {**block, "format": "bullets", "data": {"items": block["data"]["cards"]},
                     "why": block["why"].replace("so cards fit", "so a bulleted list fits")}
        name = block["subsection"]
        original = originals.get(name) or (unit["intro"] if not unit["subsections"] else "")
        if block["format"] == "evidence":
            for finding in block["data"]["findings"]:
                passages = " ".join(sources.get(str(finding.get("cite")), {}).get("snippets", []))
                finding["verified"] = all(any(f in passages for f in num_forms(s["value"])) for s in finding["series"])
        blocks.append({**block, "original": original})
    title = "Summary" if unit["title"] == "summary" else unit["title"]
    sections.append({"title": title, "gist": result.get("section_gist", ""), "blocks": blocks})

usage = raw["usage"]["claude-sonnet-5-5"]
formats = {}
for section in sections:
    for block in section["blocks"]:
        formats[block["format"]] = formats.get(block["format"], 0) + 1
data = {
    "topic": snap["topic"],
    "sources": {n: {"title": v["title"], "url": v["url"]} for n, v in sources.items()},
    "flagged": ["5"],
    "sections": sections,
    "meta": {
        "model": raw["model"],
        "calls": len(sections),
        "prompt_tokens": usage["prompt_tokens"],
        "completion_tokens": usage["completion_tokens"],
        "blocks": sum(len(s["blocks"]) for s in sections),
        "formats": formats,
    },
}
template = open("/tmp/opencode/fc/template.html").read()
html = template.replace("__DATA__", json.dumps(data))
open(Path(__file__).resolve().parents[1] / "format-chooser.html", "w").write(html)
print(len(html), "bytes;", data["meta"])
