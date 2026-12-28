# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Signing in as a GitHub App and working with issues, against a local HTTP
server that stands in for GitHub and checks signatures and tokens."""
import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from factory.github_app import PERMISSIONS, GitHubApp, GitHubAppError
from llms.github_service import GitHubApiError, GitHubService

REPO = "acme/shop"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def pem(key):
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()
    )


class Clock:
    now = 1_800_000_000.0

    def __call__(self):
        return self.now


class FakeGitHub:
    """GitHub's side of the calls."""

    def __init__(self, clock):
        self.clock = clock
        self.installation = 77
        self.issues = []
        self.repository = {"private": True}
        self.fail = {}  # path -> (status, message)
        self.requests = []
        self.tokens = {}

    def answer(self, method, url, authorization, body):
        parts = urlparse(url)
        path, query = parts.path, {name: values[0] for name, values in parse_qs(parts.query).items()}
        self.requests.append((method, path, query, body))
        credential = authorization.removeprefix("Bearer ")
        failure = self.fail.get(path) or self.fail.get(f"{path}?{query.get('page')}")
        if failure:
            return failure[0], {"message": failure[1]}

        if path == f"/repos/{REPO}/installation" or path.startswith("/app/"):
            if not self.signed(credential):
                return 401, {"message": "A JSON web token could not be decoded"}
            if self.installation is None:
                return 404, {"message": "Not Found"}
            if method == "GET":
                return 200, {"id": self.installation}
            if path != f"/app/installations/{self.installation}/access_tokens":
                return 404, {"message": "Not Found"}
            token = f"ghs_{len(self.tokens) + 1}"
            expires = self.clock() + 3600
            self.tokens[token] = expires
            return 201, {"token": token, "expires_at": f"{datetime.fromtimestamp(expires, timezone.utc):%Y-%m-%dT%H:%M:%SZ}"}

        if self.tokens.get(credential, 0) <= self.clock():
            return 401, {"message": "Bad credentials"}
        if path == f"/repos/{REPO}":
            return 200, self.repository
        if path == f"/repos/{REPO}/issues":
            size, page = int(query["per_page"]), int(query["page"])
            return 200, self.issues[(page - 1) * size : page * size]
        number = int(path.rsplit("/", 1)[1])
        issue = next((issue for issue in self.issues if issue["number"] == number), None)
        if issue is None:
            return 404, {"message": "Not Found"}
        issue.update(body or {})
        return 200, issue

    def signed(self, credential):
        try:
            claims = jwt.decode(
                credential, KEY.public_key(), algorithms=["RS256"], issuer="42",
                options={"verify_exp": False, "verify_iat": False},
            )  # fmt: skip
        except jwt.PyJWTError:
            return False
        return claims["iat"] <= self.clock() < claims["exp"] <= self.clock() + 600 and claims["exp"] - claims["iat"] <= 600

    def count(self, method, path):
        return sum(1 for request in self.requests if request[:2] == (method, path))


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def github(clock, monkeypatch):
    fake = FakeGitHub(clock)

    class Handler(BaseHTTPRequestHandler):
        def handle_request(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            status, content = fake.answer(self.command, self.path, self.headers.get("Authorization", ""), body)
            data = json.dumps(content).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PATCH = handle_request

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    monkeypatch.setattr(GitHubService, "BASE_API_URL", f"http://127.0.0.1:{server.server_port}")
    yield fake
    server.shutdown()
    thread.join()
    server.server_close()


@pytest.fixture
def make_app(clock, tmp_path):
    def make(content=pem(KEY), app_id="42"):
        path = tmp_path / "app.pem"
        path.write_bytes(content)
        return GitHubApp(app_id, str(path), REPO, clock=clock)

    return make


TOKENS = "/app/installations/77/access_tokens"


# --- signing in -----------------------------------------------------------------


def test_a_token_is_limited_to_the_repository_and_permissions(github, make_app):
    assert make_app().token() == "ghs_1"
    [body] = [body for method, path, _, body in github.requests if path == TOKENS]
    assert body == {"repositories": ["shop"], "permissions": PERMISSIONS}
    assert "workflows" not in PERMISSIONS


def test_a_token_is_reused_until_ten_minutes_remain(github, make_app, clock):
    app = make_app()
    app.token()
    clock.now += 50 * 60
    assert app.token() == "ghs_1"
    clock.now += 1
    assert app.token() == "ghs_2"
    assert github.count("GET", f"/repos/{REPO}/installation") == 1


def test_threads_share_one_token(github, make_app):
    app = make_app()
    seen = []
    threads = [threading.Thread(target=lambda: seen.append(app.token())) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert seen == ["ghs_1"] * 8


def test_a_reinstalled_app_is_found_again(github, make_app, clock):
    app = make_app()
    app.token()
    github.installation = 78
    clock.now += 3600
    assert app.token() == "ghs_2"


def test_a_missing_installation_is_explained(github, make_app):
    github.installation = None
    with pytest.raises(GitHubAppError, match="not installed on acme/shop"):
        make_app().token()


def test_a_removed_installation_is_explained(github, make_app, clock):
    app = make_app()
    app.token()
    github.installation = None
    clock.now += 3600
    with pytest.raises(GitHubAppError, match="not installed on acme/shop"):
        app.token()


def test_missing_permissions_are_explained(github, make_app):
    github.fail[TOKENS] = (422, "The permissions requested are not granted to this installation.")
    with pytest.raises(GitHubAppError, match="contents, issues and pull requests"):
        make_app().token()


@pytest.mark.parametrize("options", [{"content": pem(OTHER_KEY)}, {"app_id": "43"}])
def test_a_key_of_another_app_is_explained(github, make_app, options):
    with pytest.raises(GitHubAppError, match="belong to the same App"):
        make_app(**options).token()


@pytest.mark.parametrize("content", [b"", b"not a key", pem(ec.generate_private_key(ec.SECP256R1()))])
def test_an_unusable_key_is_refused(make_app, content):
    with pytest.raises(GitHubAppError, match="GITHUB_APP_PRIVATE_KEY_PATH"):
        make_app(content)


@pytest.mark.parametrize("status", [401, 403, 404, 422, 500])
def test_errors_and_logs_contain_no_key_or_token(github, make_app, clock, status):
    app = make_app()
    old_token = app.token()
    clock.now += 3600
    github.fail[TOKENS] = (status, "no")
    signed = []
    original = app._jwt
    app._jwt = lambda: signed.append(original()) or signed[-1]
    with patch("llms.github_service.HaivenLogger") as logger, pytest.raises(GitHubAppError) as error:
        app.token()
    written = f"{error.value} {error.value!r} {app!r} {logger.mock_calls}"
    assert signed and not any(secret in written for secret in [old_token, *signed, "PRIVATE KEY"])


def test_an_unreachable_github_is_an_error_without_a_status(monkeypatch):
    monkeypatch.setattr(GitHubService, "BASE_API_URL", "http://127.0.0.1:1")
    with pytest.raises(GitHubApiError) as error:
        GitHubService().get_issue(REPO, "ghs_secret", 1)
    assert error.value.status is None and "ghs_secret" not in str(error.value)


# --- issues ---------------------------------------------------------------------


def issue(number, **fields):
    return {"number": number, "title": f"Issue {number}", "body": None, "state": "open", "html_url": f"u{number}", **fields}


@pytest.fixture
def service(github, make_app):
    """GitHubService with the repository and a token filled in."""
    token = make_app().token()

    class Bound:
        def __getattr__(self, name):
            return lambda *args, **options: getattr(GitHubService(), name)(REPO, token, *args, **options)

    return Bound()


def test_an_issue_is_read_as_it_is_now(github, service):
    github.issues = [issue(5, body="Steps", performed_via_github_app={"id": 42})]
    assert service.get_issue(5) == {
        "number": 5, "html_url": "u5", "title": "Issue 5", "body": "Steps", "state": "open", "created_by_app": 42,
    }  # fmt: skip
    github.issues[0].update(body="Corrected", state="closed")
    assert (service.get_issue(5)["body"], service.get_issue(5)["state"]) == ("Corrected", "closed")


def test_a_missing_issue_has_its_status(service):
    with pytest.raises(GitHubApiError) as error:
        service.get_issue(9)
    assert error.value.status == 404


def test_a_pull_request_is_not_an_issue(github, service):
    github.issues = [issue(5, pull_request={})]
    with pytest.raises(ValueError, match="pull request"):
        service.get_issue(5)


@pytest.mark.parametrize("count, pages", [(0, 1), (99, 1), (100, 2), (250, 3)])
def test_every_page_is_read(github, service, count, pages):
    github.issues = [issue(number) for number in range(count, 0, -1)]
    assert [found["number"] for found in service.list_issues()] == list(range(count, 0, -1))
    assert github.count("GET", f"/repos/{REPO}/issues") == pages


def test_pull_requests_are_left_out_and_do_not_end_the_list(github, service):
    github.issues = [issue(number, pull_request={}) for number in range(300, 100, -1)] + [issue(1)]
    assert [found["number"] for found in service.list_issues()] == [1]


def test_a_limit_stops_early(github, service):
    github.issues = [issue(number) for number in range(500, 0, -1)]
    assert len(service.list_issues(limit=120)) == 120
    assert github.count("GET", f"/repos/{REPO}/issues") == 2


def test_an_issue_that_moved_to_the_next_page_is_listed_once(github, service):
    github.issues = [issue(number) for number in range(150, 0, -1)]
    github.issues.insert(100, issue(51))
    numbers = [found["number"] for found in service.list_issues()]
    assert numbers == list(range(150, 0, -1))


def test_a_failing_page_fails_the_list(github, service):
    github.issues = [issue(number) for number in range(150, 0, -1)]
    github.fail[f"/repos/{REPO}/issues?2"] = (502, "Bad gateway")
    with pytest.raises(GitHubApiError):
        service.list_issues()


def test_the_filters_are_sent(github, service):
    service.list_issues(state="all", sort="updated", since="2026-12-01T00:00:00Z")
    query = github.requests[-1][2]
    assert query == {
        "state": "all", "sort": "updated", "direction": "desc", "per_page": "100", "page": "1",
        "since": "2026-12-01T00:00:00Z",
    }  # fmt: skip


def test_an_issue_is_closed_as_not_planned(github, service):
    github.issues = [issue(5)]
    assert service.close_issue(5)["state"] == "closed"
    assert github.requests[-1][0] == "PATCH"
    assert github.requests[-1][3] == {"state": "closed", "state_reason": "not_planned"}


@pytest.mark.parametrize("repository, public", [({"private": True}, False), ({"private": False}, True), ({}, True)])
def test_visibility(github, service, repository, public):
    github.repository = repository
    assert service.is_public() is public
