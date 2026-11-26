"""Builds the published-page example from a real session's visual version.

What goes in: the public title, the question, the visual blocks (with each subsection's own
text) and, per cited source, only its title and URL. What stays out: prompts, search queries,
model calls and tokens, page excerpts, local paths, session ids.
"""

import json
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from storm_server.store import read  # noqa: E402
from storm_server.store.db import Database  # noqa: E402

SESSION = "20261124-1754-we-are-using-a-program-by-stanford-called-storm-it-outputs-a"
TITLE = "Better ways to present STORM's output to visual learners"

def model_name(spec: str) -> str:
    """claude-sonnet-5-5 -> Claude Sonnet 5.5"""
    words = spec.split("/")[-1].split("-")
    version = ".".join(w for w in words if w.isdigit())
    return " ".join([w.capitalize() for w in words if not w.isdigit()] + ([version] if version else []))


db = Database(migrate=False)
with db.read() as s:
    document = read.article_document(s, SESSION)
    article = read.article(s, SESSION)
    topic = read.topic_of(s, SESSION)
    visual = read.visual(s, document.id)

sections = [
    {"title": sec["title"], "gist": sec["gist"],
     "blocks": [{k: b[k] for k in ("subsection", "format", "why", "data", "original")} for b in sec["blocks"]]}
    for sec in visual["sections"]
]
# The deck is the opening section's one-sentence gist; its lead block says the same thing at more length.
deck = sections[0]["gist"]
data = {
    "title": TITLE,
    "topic": topic,
    "deck": deck,
    "published": datetime.now().strftime("%B %-d, %Y"),
    "model": model_name(visual["model"]),
    "sources": {str(n): {"title": src["title"], "url": src["url"]} for n, src in article["sources"].items()},
    "sections": sections,
}

dagre = (ROOT / "web/node_modules/@dagrejs/dagre/dist/dagre.min.js").read_text()
dagre = re.sub(r"//# sourceMappingURL=.*", "", dagre)
legal = (ROOT / "web/node_modules/@dagrejs/dagre/dist/dagre.js.LEGAL.txt").read_text().strip().replace("*/", "* /")
description = (deck if len(deck) <= 200 else deck[:197].rsplit(" ", 1)[0] + "…").replace('"', "&quot;")

html = (Path(__file__).parent / "template.html").read_text()
html = (html.replace("__TITLE__", TITLE.replace("&", "&amp;")).replace("__DESCRIPTION__", description)
        .replace("__DAGRE__", f"/* dagre {json.load(open(ROOT / 'web/node_modules/@dagrejs/dagre/package.json'))['version']}, MIT\n{legal}\n*/\n{dagre}")
        .replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/")))
out = ROOT / "docs" / "published-example.html"
out.write_text(html)
print(f"{out} {len(html) / 1024:.0f} KB; {len(sections)} sections, {sum(len(s['blocks']) for s in sections)} blocks, {len(data['sources'])} sources; model {data['model']!r}")
