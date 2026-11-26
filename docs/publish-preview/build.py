"""Rebuilds docs/published-example.html from a real session, with the same renderer that publishing uses.

    .venv/bin/python docs/publish-preview/build.py [session-id]
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from storm_server import publish  # noqa: E402
from storm_server.store import read  # noqa: E402
from storm_server.store.db import Database  # noqa: E402

SESSION = sys.argv[1] if len(sys.argv) > 1 else "20261124-1754-we-are-using-a-program-by-stanford-called-storm-it-outputs-a"
TITLE = "Better ways to present STORM's output to visual learners"

with Database(migrate=False).read() as db:
    document = read.article_document(db, SESSION)
    visual = read.visual(db, document.id)
    sources = read.article(db, SESSION)["sources"]
    topic = read.topic_of(db, SESSION)

html = publish.render_page(title=TITLE, topic=topic, show_question=False, visual=visual, sources=sources)
out = ROOT / "docs" / "published-example.html"
out.write_text(html)
print(f"{out} {len(html) / 1024:.0f} KB")
