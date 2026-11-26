"""A stand-in for Cloudflare's API and the sites it serves, faithful in the ways that matter:
a file is served only if it was uploaded under the hash Pages derives from its content
(a wrong key is accepted and then 404s), a deleted deployment stops being reachable, and, as measured
against the real service, a path that merely disappears from the newest deployment keeps being served
as it last was, while a path whose file is replaced serves the new file at once."""

import base64
import json
import os
import re
from urllib.parse import parse_qs, urlparse

from blake3 import blake3

ACCOUNT, TOKEN, PROJECT = "acct123", "test-token", "storm-shares"
SUBDOMAIN = "storm-shares-x1.pages.dev"


class Response:
    def __init__(self, status_code=200, body=None, text=None):
        self.status_code = status_code
        self._body = body
        self.text = text if text is not None else json.dumps(body or {})

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body


def ok(result):
    return Response(200, {"success": True, "errors": [], "result": result})


def failure(status, code, message):
    return Response(status, {"success": False, "errors": [{"code": code, "message": message}], "result": None})


class FakeCloudflare:
    def __init__(self):
        self.projects = {}
        self.assets = {}  # hash -> base64 value
        self.deployments = []  # {id, manifest, deleted, files}
        self.last_seen = {}  # path -> the hash it last had in any deployment: what the edge keeps serving
        self.log = []
        self.fail = {}  # "METHOD path-prefix" -> Response to return

    # -- what the client calls --------------------------------------------

    def request(self, method, url, headers=None, json=None, files=None, timeout=None, **_):
        path = urlparse(url).path.replace("/client/v4", "")
        query = parse_qs(urlparse(url).query)
        self.log.append((method, path))
        for key, response in self.fail.items():
            m, prefix = key.split(" ", 1)
            if m == method and path.startswith(prefix):
                return response
        token = (headers or {}).get("Authorization", "").removeprefix("Bearer ")
        base = f"/accounts/{ACCOUNT}/pages/projects"
        if path.startswith("/pages/assets/"):
            if token != "jwt-1":
                return failure(401, 8000013, "Invalid JWT")
            return self.assets_api(path, json)
        if token != TOKEN:
            return failure(403, 10000, "Authentication error")
        if method == "POST" and path == base:
            self.projects[json["name"]] = {"name": json["name"], "subdomain": SUBDOMAIN}
            return ok(self.projects[json["name"]])
        if not path.startswith(f"{base}/{PROJECT}"):
            return failure(404, 8000007, "Project not found")
        rest = path[len(f"{base}/{PROJECT}"):]
        if PROJECT not in self.projects:
            return failure(404, 8000007, "Project not found. The specified project name does not match any of your existing projects.")
        if rest == "" and method == "GET":
            return ok(self.projects[PROJECT])
        if rest == "/upload-token":
            return ok({"jwt": "jwt-1"})
        if rest == "/deployments" and method == "POST":
            return self.create_deployment(files)
        if rest == "/deployments" and method == "GET":
            live = [d for d in self.deployments if not d["deleted"]][::-1]
            page, per = int(query.get("page", ["1"])[0]), int(query.get("per_page", ["25"])[0])
            return ok([{"id": d["id"], "url": f"https://{d['id']}.{SUBDOMAIN}"} for d in live[(page - 1) * per : page * per]])
        match = re.fullmatch(r"/deployments/(\w+)", rest)
        if match and method == "GET":
            return ok({"id": match[1], "latest_stage": {"name": "deploy", "status": "success"}})
        if match and method == "DELETE":
            for d in self.deployments:
                if d["id"] == match[1]:
                    d["deleted"] = True
            return ok(None)
        return failure(404, 7003, f"No route for {method} {path}")

    def assets_api(self, path, payload):
        if path.endswith("/check-missing"):
            return ok([h for h in payload["hashes"] if h not in self.assets])
        if path.endswith("/upload"):
            for item in payload:
                assert item["base64"] is True
                self.assets[item["key"]] = item["value"]
            return ok({"successful_key_count": len(payload)})
        if path.endswith("/upsert-hashes"):
            return ok(None)
        return failure(404, 7003, path)

    def create_deployment(self, files):
        manifest = json.loads(files["manifest"][1])
        assert files["branch"][1] == "main"
        deployment = {
            "id": f"d{len(self.deployments) + 1:03d}",
            "manifest": manifest,
            "deleted": False,
            "headers": files["_headers"][1].decode() if "_headers" in files else None,
        }
        self.deployments.append(deployment)
        self.last_seen.update(manifest)
        return ok({"id": deployment["id"], "url": f"https://{deployment['id']}.{SUBDOMAIN}"})

    # -- what a visitor gets ----------------------------------------------

    def get(self, url, timeout=None, headers=None):
        parts = urlparse(url)
        host, path = parts.hostname, parts.path
        live = [d for d in self.deployments if not d["deleted"]]
        if host == SUBDOMAIN:
            deployment = live[-1] if live else None
            key = path if not path.endswith("/") else path + "index.html"
            if deployment is not None and key not in deployment["manifest"] and key in self.last_seen:
                return self.serve({"manifest": {key: self.last_seen[key]}}, path)
        else:
            deployment = next((d for d in live if host == f"{d['id']}.{SUBDOMAIN}"), None)
        if deployment is None:
            return Response(404, text="not found")
        return self.serve(deployment, path)

    def serve(self, deployment, path):
        key = path if not path.endswith("/") else path + "index.html"
        digest = deployment["manifest"].get(key)
        value = self.assets.get(digest)
        if value is None:
            return Response(404, text="not found")
        # Pages looks a file up by the hash it derives from the content, not by the key it was given.
        derived = blake3(value.encode() + os.path.splitext(key)[1][1:].encode()).hexdigest()[:32]
        if derived != digest:
            return Response(404, text="not found")
        return Response(200, text=base64.b64decode(value).decode())
