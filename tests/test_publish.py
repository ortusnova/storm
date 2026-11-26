import json
import re

import pytest
from sqlalchemy import func, select

from storm_server import publish
from storm_server.store.models import Publication

from . import fake_cloudflare as cf
from .conftest import wait_idle
from .test_visual import start


@pytest.fixture
def cloudflare(monkeypatch):
    """Cloudflare configured, and a fake in place of its API; returns the fake."""
    fake = cf.FakeCloudflare()
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", cf.ACCOUNT)
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", cf.TOKEN)
    monkeypatch.delenv("STORM_PAGES_PROJECT", raising=False)
    monkeypatch.delenv("STORM_PUBLISH_BASE_URL", raising=False)
    monkeypatch.setattr(publish, "make_client", lambda: publish.CloudflarePages(publish.PagesConfig.from_env(), http=fake, sleep=lambda s: None))
    return fake


def drawn_article(client, topic="Cornish"):
    sid = start(client, "storm", "visual")
    wait_idle(client, sid)
    return sid


def publish_it(client, sid, **body):
    r = client.post(f"/api/sessions/{sid}/publish", json=body)
    assert r.status_code == 202, r.text
    return wait_idle(client, sid)


def page_of(snapshot):
    return snapshot["article"]["publication"]


# --------------------------------------------------------------------------- the pieces


def test_file_hash_is_blake3_of_base64_text_and_the_extension():
    import base64

    from blake3 import blake3

    data = b"<html>hi</html>"
    assert publish.file_hash(data, "r/abc/index.html") == blake3(base64.b64encode(data) + b"html").hexdigest()[:32]
    assert publish.file_hash(data, "robots.txt") != publish.file_hash(data, "index.html")
    assert len(publish.file_hash(data, "x.html")) == 32


def test_titles_come_from_a_short_topic_the_models_title_or_the_gist():
    drawn = {"title": "Why Diagrams Help", "sections": [{"gist": "Visual formats help. They also need design."}]}
    assert publish.suggest_title("The Cornish language revival?", drawn) == "The Cornish language revival"
    long = "We are using a program by stanford called storm. It outputs a wall of text. What are better options " * 2
    assert publish.suggest_title(long, drawn) == "Why Diagrams Help"
    # a visual made before titles were asked for: the gist, cut at a clause rather than mid-thought
    old = {"title": None, "sections": [{"gist": "STORM's dense text can be restructured into diagrams, maps, comics or slides, which usually help learners a lot."}]}
    assert publish.suggest_title(long, old) == "STORM's dense text can be restructured into diagrams, maps, comics or slides"
    assert publish.suggest_title(long, {"title": None, "sections": [{"gist": "Short one."}]}) == "Short one"
    assert publish.suggest_title(long, {"title": None, "sections": []}) == "Research article"


def test_the_token_may_be_named_cloudflare_pages_api_key(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "a")
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    monkeypatch.setenv("CLOUDFLARE_PAGES_API_KEY", "from-the-other-name")
    assert publish.PagesConfig.from_env().token == "from-the-other-name"
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "preferred")
    assert publish.PagesConfig.from_env().token == "preferred"


def test_the_status_says_what_is_missing(monkeypatch):
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    assert publish.status()["configured"] is False and "CLOUDFLARE_API_TOKEN" in publish.status()["setup"]
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "a")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "t")
    assert publish.status() == {**publish.status(), "configured": True, "project": "storm-shares"}


# --------------------------------------------------------------------------- publishing


def test_publishing_without_a_cloudflare_account_explains_what_to_do(client, fake_engines, monkeypatch):
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    sid = drawn_article(client)
    r = client.post(f"/api/sessions/{sid}/publish", json={})
    assert r.status_code == 400 and "CLOUDFLARE_ACCOUNT_ID" in r.json()["detail"]
    assert client.get("/api/publishing").json()["configured"] is False


def test_only_a_drawn_visual_can_be_published(client, fake_engines, cloudflare):
    sid = start(client, "storm")  # article style: no visual yet
    wait_idle(client, sid)
    assert "visual version first" in client.post(f"/api/sessions/{sid}/publish", json={}).json()["detail"]
    assert client.get(f"/api/sessions/{sid}/publish-preview").status_code == 400
    assert cloudflare.log == []


def test_a_page_is_published_at_an_unguessable_path_and_loads(client, fake_engines, cloudflare):
    sid = drawn_article(client)
    snap = publish_it(client, sid, title="The Cornish revival", showQuestion=False)
    assert snap["status"] == "done" and snap["published"] is True
    published = page_of(snap)
    assert re.fullmatch(rf"https://{re.escape(cf.SUBDOMAIN)}/r/[0-9a-f]{{20}}/", published["url"])
    assert published["title"] == "The Cornish revival" and published["outdated"] is False

    # It is what a visitor gets, and the site around it is private by default.
    html = cloudflare.get(published["url"]).text
    assert "<title>The Cornish revival</title>" in html and 'name="robots" content="noindex' in html
    assert cloudflare.get(f"https://{cf.SUBDOMAIN}/robots.txt").text == publish.ROBOTS
    assert "X-Robots-Tag: noindex" in cloudflare.deployments[-1]["headers"]
    assert "listed" in cloudflare.get(f"https://{cf.SUBDOMAIN}/").text
    # The project was created the first time, and old deployments are cleaned up.
    assert cf.PROJECT in cloudflare.projects
    assert [d["deleted"] for d in cloudflare.deployments] == [False]


def test_the_site_has_a_404_page_so_an_unpublished_address_is_not_a_single_page_app_fallback():
    files = publish.build_site({"abc": "<html></html>"})
    assert "404.html" in files and b"does not exist" in files["404.html"]
    assert set(files) == {"index.html", "404.html", "robots.txt", "_headers", "r/abc/index.html"}
    assert "Cache-Control: no-store" in publish.HEADERS


def test_what_is_published_and_what_is_not(client, fake_engines, cloudflare):
    sid = drawn_article(client)
    url = page_of(publish_it(client, sid, title="T", showQuestion=False))["url"]
    html = cloudflare.get(url).text
    data = json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S).group(1))
    assert data["topic"] == ""
    assert data["sections"][1]["title"] == "History"
    assert set(data["sources"]) == {"1", "2"}
    assert data["sources"]["1"] == {"title": "Source 2", "url": "https://example.org/2"}
    # nothing that belongs to the owner
    for private in (sid, "visual_lm", "snippet", "shared passage", "query 1", "claude-sonnet-5-5", "anthropic-subscription", "prompt"):
        assert private not in html, private

    # the question is only there when the owner shows it
    url = page_of(publish_it(client, sid, title="T", showQuestion=True))["url"]
    data = json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', cloudflare.get(url).text, re.S).group(1))
    assert data["topic"] == "Cornish"


def test_republishing_keeps_the_address_and_says_when_it_was_redrawn(client, fake_engines, cloudflare):
    sid = drawn_article(client)
    first = page_of(publish_it(client, sid, title="One"))
    again = page_of(publish_it(client, sid, title="Two"))
    assert again["url"] == first["url"] and again["title"] == "Two"
    assert "<title>Two</title>" in cloudflare.get(again["url"]).text
    assert [d["deleted"] for d in cloudflare.deployments] == [True, False]
    assert again["outdated"] is False

    client.post(f"/api/sessions/{sid}/visual")
    snap = wait_idle(client, sid)
    assert page_of(snap)["outdated"] is True  # drawn again since it was published


def test_pages_are_deployed_together_because_a_deploy_replaces_the_site(client, fake_engines, cloudflare):
    a, b = drawn_article(client), drawn_article(client)
    url_a = page_of(publish_it(client, a, title="A"))["url"]
    url_b = page_of(publish_it(client, b, title="B"))["url"]
    assert url_a != url_b
    assert "<title>A</title>" in cloudflare.get(url_a).text
    assert "<title>B</title>" in cloudflare.get(url_b).text
    # The second deploy re-sent nothing that Cloudflare already had.
    uploads = [e for e in cloudflare.log if e[1] == "/pages/assets/upload"]
    assert len(uploads) == 2


def test_unpublishing_replaces_the_page_with_a_notice_and_deletes_every_older_copy(client, fake_engines, cloudflare):
    a, b = drawn_article(client), drawn_article(client)
    url_a = page_of(publish_it(client, a, title="A"))["url"]
    url_b = page_of(publish_it(client, b, title="B"))["url"]
    slug_a = url_a.rstrip("/").split("/")[-1]
    old = [f"https://{d['id']}.{cf.SUBDOMAIN}/r/{slug_a}/" for d in cloudflare.deployments]

    r = client.delete(f"/api/sessions/{a}/publish")
    assert r.status_code == 202
    snap = wait_idle(client, a)
    assert snap["status"] == "done" and page_of(snap) is None and snap["published"] is False
    # The address answers with the notice, and none of the page.
    gone = cloudflare.get(url_a)
    assert gone.status_code == 200 and "taken this page down" in gone.text and 'id="data"' not in gone.text and "<title>A</title>" not in gone.text
    assert all(cloudflare.get(u).status_code == 404 for u in old), "older deployments still serve it"
    assert "<title>B</title>" in cloudflare.get(url_b).text  # the other page is untouched
    # The notice stays in every later deployment, so the address can never fall back to the page.
    publish_it(client, b, title="B again")
    assert "taken this page down" in cloudflare.get(url_a).text and 'id="data"' not in cloudflare.get(url_a).text
    with client.app.state.manager.database.read() as db:
        rows = {p.slug: (p.live, p.html == publish.TOMBSTONE) for p in db.scalars(select(Publication))}
    assert rows[slug_a] == (False, True)  # the page itself is not kept once it is taken down
    assert client.delete(f"/api/sessions/{a}/publish").status_code == 400  # not published any more


def test_publishing_again_after_unpublishing_revives_the_same_address(client, fake_engines, cloudflare):
    sid = drawn_article(client)
    first = page_of(publish_it(client, sid, title="One"))["url"]
    client.delete(f"/api/sessions/{sid}/publish")
    wait_idle(client, sid)
    assert "<title>One</title>" not in cloudflare.get(first).text
    again = page_of(publish_it(client, sid, title="Two"))
    assert again["url"] == first and "<title>Two</title>" in cloudflare.get(first).text


def test_a_path_that_just_disappears_keeps_being_served_by_the_edge():
    """What Cloudflare does (measured live): why unpublishing replaces the page rather than removing it."""
    fake = cf.FakeCloudflare()
    client = publish.CloudflarePages(publish.PagesConfig(cf.ACCOUNT, cf.TOKEN), http=fake, sleep=lambda s: None)
    client.ensure_project()
    page = "<html><script id=\"data\"></script>the page</html>"
    url = f"https://{cf.SUBDOMAIN}/r/abc/"
    client.deploy(publish.build_site({"abc": page}))
    assert "the page" in fake.get(url).text
    client.deploy(publish.build_site({}))  # the naive way: leave it out
    assert "the page" in fake.get(url).text  # still served
    with pytest.raises(publish.PublishError, match="still serves it"):
        client.verify_gone(url, marker='id="data"')
    client.deploy(publish.build_site({"abc": publish.TOMBSTONE}))  # replace it
    assert "taken this page down" in fake.get(url).text
    client.verify_gone(url, marker='id="data"')


def test_a_published_session_cannot_be_deleted_until_it_is_unpublished(client, fake_engines, cloudflare):
    sid = drawn_article(client)
    publish_it(client, sid)
    r = client.delete(f"/api/sessions/{sid}")
    assert r.status_code == 400 and "Unpublish" in r.json()["detail"]
    client.delete(f"/api/sessions/{sid}/publish")
    wait_idle(client, sid)
    assert client.delete(f"/api/sessions/{sid}").status_code == 204


def test_a_round_table_report_can_be_published(client, cloudflare):
    sid = start(client, "costorm", "visual")
    wait_idle(client, sid)
    client.post(f"/api/sessions/{sid}/report")
    snap = wait_idle(client, sid)
    snap = publish_it(client, sid, title="Report")
    assert snap["status"] == "idle"
    url = snap["report"]["publication"]["url"]
    assert "<title>Report</title>" in cloudflare.get(url).text


def test_the_preview_is_the_page_as_it_would_be_published(client, fake_engines, cloudflare):
    sid = drawn_article(client)
    html = client.get(f"/api/sessions/{sid}/publish-preview", params={"title": "Preview me", "showQuestion": "true"}).text
    assert "<title>Preview me</title>" in html and "Cornish" in html
    assert cloudflare.log == []  # nothing was sent anywhere


# --------------------------------------------------------------------------- when things go wrong


def test_a_deploy_that_serves_404s_is_reported_not_trusted(client, fake_engines, cloudflare, monkeypatch):
    """Pages accepts a file under a wrong hash and then never serves it."""
    monkeypatch.setattr(publish, "file_hash", lambda data, path: publish.blake3(data).hexdigest()[:32])
    sid = drawn_article(client)
    snap = publish_it(client, sid)
    assert snap["status"] == "error" and "does not load" in snap["error"]


def test_a_refused_token_says_which_permission_it_needs(client, fake_engines, cloudflare):
    cloudflare.fail["GET /accounts"] = cf.failure(403, 10000, "Authentication error")
    sid = drawn_article(client)
    snap = publish_it(client, sid)
    assert snap["status"] == "error" and "Cloudflare Pages → Edit" in snap["error"]
    assert page_of(snap) is None and snap["published"] is False


def test_bad_credentials_come_back_as_a_400_and_still_get_the_hint(client, fake_engines, cloudflare):
    """Cloudflare answers a bogus token with HTTP 400 and code 9106, not a 401."""
    cloudflare.fail["GET /accounts"] = cf.failure(400, 9106, "Authentication failed")
    snap = publish_it(client, drawn_article(client))
    assert snap["status"] == "error" and "CLOUDFLARE_API_TOKEN" in snap["error"] and "code 9106" in snap["error"]


def test_a_failed_deploy_leaves_what_was_published_published(client, fake_engines, cloudflare):
    sid = drawn_article(client)
    first = page_of(publish_it(client, sid, title="Good"))
    cloudflare.fail["POST /accounts"] = cf.failure(500, 1000, "boom")
    snap = publish_it(client, sid, title="Broken")
    assert snap["status"] == "error"
    assert page_of(snap)["title"] == "Good" and page_of(snap)["url"] == first["url"]
    assert "<title>Good</title>" in cloudflare.get(first["url"]).text


def test_an_expired_upload_token_is_replaced(client, fake_engines, cloudflare, monkeypatch):
    """The upload token is short-lived; one rejection fetches a new one."""
    calls = {"n": 0}
    real = cloudflare.assets_api

    def flaky(path, payload):
        calls["n"] += 1
        return cf.failure(401, 8000013, "expired") if calls["n"] == 1 else real(path, payload)

    monkeypatch.setattr(cloudflare, "assets_api", flaky)
    sid = drawn_article(client)
    assert page_of(publish_it(client, sid))["url"]


# --------------------------------------------------------------------------- safety of what model text becomes


EVIL = '</script><img src=x onerror=alert(1)><!-- "quote" & <b>'


def evil_visual():
    block = lambda fmt, data, original="x": {"subsection": "Intro", "format": fmt, "why": EVIL, "data": data, "original": original}
    return {
        "id": 1,
        "created": "t",
        "model": "p/claude-sonnet-5-5",
        "sections": [{"title": EVIL, "gist": EVIL, "blocks": [block("bullets", {"items": [{"title": EVIL, "text": EVIL, "cites": [1, 2]}]}, EVIL + " [1]")]}],
    }


def test_nothing_in_the_text_can_break_out_of_the_page():
    sources = {1: {"title": EVIL, "url": "javascript:alert(1)"}, 2: {"title": "ok", "url": "https://example.org/a?b=1&c=2"}}
    html = publish.render_page(title=EVIL, topic=EVIL, show_question=True, visual=evil_visual(), sources=sources)
    # Only the page's own script elements exist: the model's text cannot open a new one or end ours.
    assert html.count("<script") == 3 and html.count("</script>") == 3
    assert "<img src=x" not in html and "onerror=alert(1)><!--" not in html
    data = json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S).group(1))
    assert data["title"] == " ".join(EVIL.split()) and data["sections"][0]["title"] == EVIL  # intact once parsed
    assert data["sources"]["1"]["url"] == ""  # a javascript: link is not a link
    assert data["sources"]["2"]["url"] == "https://example.org/a?b=1&c=2"
    assert "<title>&lt;/script&gt;" in html
    # and the page tells the browser not to talk to anyone
    assert "default-src 'none'" in html and "connect-src" not in html


def test_a_placeholder_inside_the_text_is_not_expanded():
    visual = evil_visual()
    visual["sections"][0]["gist"] = "__DAGRE__ and __DATA__ and __TITLE__"
    html = publish.render_page(title="__DATA__", topic="", show_question=False, visual=visual, sources={})
    assert "<title>__DATA__</title>" in html  # the title is the title, not the page's data
    assert html.count("var dagre=") == 1  # the library was put in once, not again for the text
    data = json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S).group(1))
    assert data["sections"][0]["gist"] == "__DAGRE__ and __DATA__ and __TITLE__"
