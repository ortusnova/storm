import json
import pytest
from sqlalchemy import func, select

from storm_server import visual
from storm_server.store.models import Document, Job, LlmCall, Visual, VisualBlock, VisualSection

from .conftest import wait_idle
from .test_api import new_session

ARTICLE = """# summary

The whole thing in brief [1].

# Overview

How it works [1][2].

## Steps
First, then second [2].

### A detail
Kept inside its subsection.

## Numbers
Learners scored 80% versus 56% [2]. The study had 1,200 people [1].

# Closing
No subsections here [1].
"""

SOURCES = {
    1: {"snippets": ["In all, 1,200 people took part."]},
    2: {"snippets": ["Diagram learners answered 80% of questions correctly."]},
}


# --------------------------------------------------------------------------- cutting a document up


def test_sections_and_subsections():
    units = visual.split_document(ARTICLE)
    assert [u.title for u in units] == ["summary", "Overview", "Closing"]
    overview = units[1]
    assert overview.intro == "How it works [1][2]."
    assert [s.title for s in overview.subsections] == ["Steps", "Numbers"]
    assert "### A detail" in overview.subsections[0].text  # deeper headings stay in their subsection
    assert [p.title for p in overview.parts()] == ["Introduction", "Steps", "Numbers"]
    assert [p.title for p in units[2].parts()] == ["Introduction"]
    assert overview.cites == [1, 2]


def test_a_lone_top_heading_is_the_title_not_a_section():
    units = visual.split_document("# The Title\nLead [1].\n## A\nx [2]\n## B\ny")
    assert [u.title for u in units] == ["summary", "A", "B"]
    assert units[0].intro == "Lead [1]."


def test_text_before_the_first_heading_is_the_summary():
    units = visual.split_document("Opening [1].\n\n# A\nbody\n\n# B\n## b\nq")
    assert [u.title for u in units] == ["summary", "A", "B"]
    assert units[0].intro == "Opening [1]."


def test_headings_in_code_fences_are_not_headings():
    units = visual.split_document("```\n# not a heading\n```\n# Real\nx")
    assert [u.title for u in units] == ["summary", "Real"]
    assert "# not a heading" in units[0].intro


def test_no_headings_is_one_section_and_nothing_is_nothing():
    assert [u.title for u in visual.split_document("just text [1]")] == ["summary"]
    assert visual.split_document("  \n") == []


# --------------------------------------------------------------------------- checking what came back


def section(result, text=ARTICLE, which=1):
    unit = visual.split_document(text)[which]
    return visual.normalize_section(unit, result, SOURCES)


def reply(*blocks, gist="Gist."):
    return {"section_gist": gist, "blocks": list(blocks)}


def block(name, fmt, data, why="Because."):
    return {"subsection": name, "format": fmt, "why": why, "data": data}


def test_every_subsection_is_covered_in_order_even_when_the_model_skips_or_reorders():
    result = reply(
        block("Numbers", "bullets", {"items": [{"title": "n", "text": "t", "cites": [2]}]}),
        block("Invented", "bullets", {"items": [{"title": "x", "text": "y"}]}),
    )
    out = section(result)
    assert [b["subsection"] for b in out["blocks"]] == ["Introduction", "Steps", "Numbers"]
    assert [b["format"] for b in out["blocks"]] == ["text", "text", "bullets"]
    assert out["blocks"][1]["original"].startswith("First, then second")
    assert out["gist"] == "Gist."


def test_a_block_under_the_wrong_name_still_takes_its_place_when_the_count_matches():
    sole = section(reply(block("(none: render the whole section as one block)", "bullets", {"items": [{"title": "t", "text": "x"}]})), which=2)
    assert [(b["subsection"], b["format"]) for b in sole["blocks"]] == [("Introduction", "bullets")]
    # Three blocks for three parts, named badly: matched by position. Two for three: not guessed.
    named = [block(f"made up {i}", "bullets", {"items": [{"title": "t", "text": "x"}]}) for i in range(3)]
    assert [b["format"] for b in section(reply(*named))["blocks"]] == ["bullets"] * 3
    assert [b["format"] for b in section(reply(*named[:2]))["blocks"]] == ["text"] * 3


def test_the_prompt_lists_the_exact_blocks_to_return():
    units = visual.split_document(ARTICLE)
    assert 'Blocks to return, in order: ["Introduction", "Steps", "Numbers"]' in visual.prompt_for("t", units[1])
    assert 'Blocks to return, in order: ["Introduction"]' in visual.prompt_for("t", units[2])
    assert "(none" not in visual.prompt_for("t", units[2])


def test_an_unknown_or_malformed_format_falls_back_to_the_text():
    out = section(reply(block("Steps", "pie_chart", {"x": 1}), block("Numbers", "flowchart", {"steps": [{"title": "only one"}]})))
    assert [b["format"] for b in out["blocks"]] == ["text", "text", "text"]


def test_citations_must_be_ones_the_section_uses_and_the_document_has():
    data = {"items": [{"title": "a", "text": "b", "cites": [2, 99, "1", "x", 2, 3]}]}
    # 3 is a real source of the document but this section never cites it
    sources = {**SOURCES, 3: {"snippets": []}}
    unit = visual.split_document(ARTICLE)[1]
    out = visual.normalize_section(unit, reply(block("Steps", "bullets", data)), sources)
    assert out["blocks"][1]["data"]["items"][0]["cites"] == [2, 1]


def test_text_fields_are_short_plain_text():
    long = "word " * 200
    data = {"items": [{"title": "**Bold** `code` [1]", "text": long, "cites": []}]}
    item = section(reply(block("Steps", "bullets", data)))["blocks"][1]["data"]["items"][0]
    assert item["title"] == "Bold code"
    assert len(item["text"]) <= visual.MAX_TEXT + 1 and item["text"].endswith("…")


def test_evidence_numbers_must_be_in_the_text_and_are_checked_against_the_source():
    data = {
        "findings": [
            {
                "title": "Learning",
                "cite": 2,
                "note": "n",
                "series": [
                    {"label": "diagrams", "value": 80, "unit": "%"},
                    {"label": "text", "value": 56, "unit": "%"},
                    {"label": "invented", "value": 12, "unit": "%"},  # not in the text: dropped
                    {"label": "word", "value": "lots", "unit": ""},  # not a number: dropped
                ],
            },
            {"title": "People", "cite": 1, "series": [{"label": "n", "value": 1200, "unit": ""}]},
            {"title": "Nothing true", "cite": 1, "series": [{"label": "n", "value": 7, "unit": ""}]},
        ]
    }
    findings = section(reply(block("Numbers", "evidence", data)))["blocks"][2]["data"]["findings"]
    assert [f["title"] for f in findings] == ["Learning", "People"]
    learning, people = findings
    assert [s["value"] for s in learning["series"]] == [80, 56]
    # 80 is in source 2's passage but 56 is not: not verified. 1,200 is in source 1's.
    assert learning["verified"] is False and people["verified"] is True


@pytest.mark.parametrize("text, value, found", [
    ("scored 80% here", 80, True),
    ("scored 180 here", 80, False),
    ("scored 80.5 here", 80, False),
    ("about 1,200 people", 1200, True),
    ("a rate of .5 per hour", 0.5, True),
    ("a rate of 0.5 per hour", 0.5, True),
    ("in 2024", 20, False),
])
def test_numbers_are_found_as_they_are_written(text, value, found):
    assert visual.contains_number(text, value) is found


def test_concept_maps_drop_edges_to_unknown_nodes_and_need_an_edge():
    data = {
        "nodes": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}, {"id": "a", "label": "dup"}],
        "edges": [{"from": "a", "to": "b", "label": "causes", "cite": 2}, {"from": "a", "to": "z", "label": "?"}, {"from": "a", "to": "a"}],
    }
    out = section(reply(block("Steps", "concept_map", data)))["blocks"][1]
    assert out["format"] == "concept_map"
    assert out["data"] == {"nodes": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}], "edges": [{"from": "a", "to": "b", "label": "causes", "cite": 2}]}
    none = section(reply(block("Steps", "concept_map", {"nodes": data["nodes"], "edges": data["edges"][1:]})))["blocks"][1]
    assert none["format"] == "text"


def test_comparison_rows_are_made_as_wide_as_the_columns():
    data = {"columns": ["X", "Y"], "rows": [{"label": "r", "cells": ["only"]}, {"label": "s", "cells": ["1", "2", "3"]}]}
    rows = section(reply(block("Steps", "comparison", data)))["blocks"][1]["data"]["rows"]
    assert [r["cells"] for r in rows] == [["only", ""], ["1", "2"]]


def test_a_callout_kind_is_one_of_three():
    out = section(reply(block("Steps", "callout", {"kind": "whatever", "title": "T", "text": "x"})))["blocks"][1]
    assert out["data"]["kind"] == "key_point"


def test_the_summary_section_is_titled_summary_with_a_capital():
    assert section(None, which=0)["title"] == "Summary"


# --------------------------------------------------------------------------- the pass


def test_the_model_is_retried_on_unusable_json_and_a_hopeless_section_is_left_as_text():
    replies = iter(["no json", "```json\n{\"blocks\": [], \"section_gist\": \"ok\"}\n```"])
    assert visual.ask(lambda prompt: [next(replies)], "t", visual.split_document(ARTICLE)[1])["section_gist"] == "ok"
    out = visual.make_visual(lambda prompt: ["never json"], "t", ARTICLE, SOURCES)
    assert [s["title"] for s in out.sections] == ["Summary", "Overview", "Closing"]
    assert all(b["format"] == "text" for s in out.sections for b in s["blocks"])
    assert out.title == ""


def test_a_failing_model_call_is_raised_not_swallowed():
    def boom(prompt):
        raise RuntimeError("plan limit")

    with pytest.raises(RuntimeError, match="plan limit"):
        visual.make_visual(boom, "t", ARTICLE, SOURCES)


# --------------------------------------------------------------------------- through the server


def visual_of(client, sid):
    snap = client.get(f"/api/sessions/{sid}").json()
    return snap, (snap["article"] if snap["mode"] == "storm" else snap["report"])["visual"]


def start(client, mode, style=None):
    options = {"outputStyle": style} if style else {}
    r = client.post("/api/sessions", json={"mode": mode, "topic": "Cornish", "options": options})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_an_article_in_the_visual_style_is_drawn_after_it_is_written(client, fake_engines):
    sid = start(client, "storm", "visual")
    snap, drawn = visual_of(client, wait_idle(client, sid)["id"])
    assert snap["status"] == "done" and snap["outputStyle"] == "visual"
    assert [s["title"] for s in drawn["sections"]] == ["Summary", "History"]
    summary, history = drawn["sections"]
    assert summary["blocks"][0]["format"] == "lead"
    # the model's [1] in text and the unknown source 999 are gone; real sources stay
    assert summary["blocks"][0]["data"]["takeaways"][0] == {"text": "Bold point", "cites": [1]}
    assert history["blocks"][0]["format"] == "bullets"
    assert history["blocks"][0]["original"].startswith("It began [2]")
    assert drawn["model"] == "anthropic-subscription/claude-sonnet-5-5"
    # the prompts were made from the polished article, one call per section
    assert len(fake_engines["options"]["visual_prompts"]) == 2
    with client.app.state.manager.database.read() as db:
        purposes = set(db.scalars(select(LlmCall.purpose).join(Job).where(Job.session_id == sid)))
        assert "visual_lm" in purposes
        # the visual shares the article's job: one run, article then drawing
        assert db.scalar(select(func.count(Job.id)).where(Job.session_id == sid)) == 1


def test_an_article_in_the_article_style_has_no_visual_until_one_is_asked_for(client, fake_engines):
    sid = start(client, "storm")
    snap, drawn = visual_of(client, wait_idle(client, sid)["id"])
    assert snap["outputStyle"] == "article" and drawn is None
    assert fake_engines["options"]["visual_prompts"] == []

    assert client.post(f"/api/sessions/{sid}/visual").status_code == 202
    snap, drawn = visual_of(client, wait_idle(client, sid)["id"])
    assert snap["status"] == "done" and drawn["sections"][1]["title"] == "History"

    # asking again replaces it
    assert client.post(f"/api/sessions/{sid}/visual").status_code == 202
    wait_idle(client, sid)
    with client.app.state.manager.database.read() as db:
        assert db.scalar(select(func.count(Visual.id))) == 1


def test_a_failed_drawing_leaves_the_article_and_can_be_retried(client, fake_engines):
    fake_engines["options"]["visual"] = "boom"
    sid = start(client, "storm", "visual")
    snap, drawn = visual_of(client, wait_idle(client, sid)["id"])
    assert snap["status"] == "error" and "the connection dropped" in snap["error"]
    assert snap["article"]["polished"] and drawn is None

    fake_engines["options"]["visual"] = None
    # "Resume" on a finished article whose visual is missing only draws it
    assert client.post(f"/api/sessions/{sid}/resume").status_code == 202
    snap, drawn = visual_of(client, wait_idle(client, sid)["id"])
    assert snap["status"] == "done" and drawn is not None
    assert fake_engines["storm_runners"][-1].calls == ["research", "outline", "article", "polish"]  # nothing was redone


def test_unusable_replies_are_retried_per_section(client, fake_engines):
    fake_engines["options"]["visual"] = "garbage"
    sid = start(client, "storm", "visual")
    _, drawn = visual_of(client, wait_idle(client, sid)["id"])
    assert drawn["sections"][1]["blocks"][0]["format"] == "bullets"
    assert len(fake_engines["options"]["visual_prompts"]) == 4  # two sections, each asked twice


def test_a_round_table_report_in_the_visual_style(client):
    sid = start(client, "costorm", "visual")
    wait_idle(client, sid)
    assert client.get(f"/api/sessions/{sid}").json()["report"] is None
    assert client.post(f"/api/sessions/{sid}/visual").status_code == 400  # no report yet

    assert client.post(f"/api/sessions/{sid}/report").status_code == 202
    snap, drawn = visual_of(client, wait_idle(client, sid)["id"])
    assert snap["status"] == "idle" and snap["report"]["markdown"].startswith("# Report")
    assert drawn["sections"][0]["title"] == "Report"
    assert drawn["sections"][0]["blocks"][0]["original"] == "Based on [1] and [99]."
    # [99] is no source of the round table, so it cannot be cited
    assert drawn["sections"][0]["blocks"][0]["data"]["items"][0]["cites"] == [1]


def test_a_round_table_report_in_the_article_style_can_be_drawn_later(client):
    sid = start(client, "costorm")
    wait_idle(client, sid)
    client.post(f"/api/sessions/{sid}/report")
    _, drawn = visual_of(client, wait_idle(client, sid)["id"])
    assert drawn is None
    assert client.post(f"/api/sessions/{sid}/visual").status_code == 202
    _, drawn = visual_of(client, wait_idle(client, sid)["id"])
    assert drawn["sections"][0]["title"] == "Report"


def test_an_unfinished_article_cannot_be_drawn_and_the_style_is_checked(client, fake_engines):
    fake_engines["options"]["fail_at"] = "research"
    sid = start(client, "storm")
    wait_idle(client, sid)
    assert client.post(f"/api/sessions/{sid}/visual").status_code == 400
    r = client.post("/api/sessions", json={"mode": "storm", "topic": "x", "options": {"outputStyle": "comic"}})
    assert r.status_code == 400 and "output style" in r.json()["detail"]


def test_deleting_a_session_deletes_its_visual(client, fake_engines):
    sid = start(client, "storm", "visual")
    wait_idle(client, sid)
    assert client.delete(f"/api/sessions/{sid}").status_code == 204
    with client.app.state.manager.database.read() as db:
        assert [db.scalar(select(func.count()).select_from(t)) for t in (Visual, VisualSection, VisualBlock, Document)] == [0, 0, 0, 0]


def test_the_first_section_is_asked_for_a_title_for_the_whole_document():
    seen = []

    def lm(prompt):
        seen.append(prompt)
        return [json.dumps({"document_title": '"Why Diagrams Help."', "section_gist": "g", "blocks": []})]

    drawing = visual.make_visual(lm, "a long prompt", ARTICLE, SOURCES)
    assert drawing.title == "Why Diagrams Help"
    asked = [p for p in seen if "document_title" in p]
    assert len(asked) == 1 and "Section title: summary" in asked[0]  # only the first section
    assert "plain title for the whole document" in asked[0]


def test_the_title_is_stored_with_the_visual_and_cleaned(client, fake_engines):
    sid = start(client, "storm", "visual")
    _, drawn = visual_of(client, wait_idle(client, sid)["id"])
    assert drawn["title"] == "A Short Title"
