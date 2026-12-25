# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import os
from typing import Callable, Dict, List, Optional, Tuple
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.api_features import ApiFeatures
from api.api_persistence import ApiPersistence
from llms.code_development_service import CodeDevelopmentService
from llms.poc_sandbox_service import PocSandboxService
from llms.sandbox.base import CommandResult, SandboxInstance
from llms.sandbox.reference_apps import (
    ANCHOR,
    SEED,
    ReferenceApp,
    ReferenceAppResolver,
    ReferenceInstaller,
    normalize_runtime,
)
from persistence.json_data_repository import JsonDataRepository

TOKEN = "ghp_reference_secret_999"
SHA = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"


class FakeSandbox(SandboxInstance):
    """Records commands and files; answers commands through substring rules."""

    def __init__(self, rules: Optional[List[Tuple[str, CommandResult]]] = None):
        self.rules = rules or []
        self.commands: List[Tuple[str, Optional[Dict[str, str]]]] = []
        self.files: Dict[str, str] = {}

    @property
    def sandbox_id(self) -> str:
        return "fake-sbx"

    def write_file(self, path: str, content: str) -> None:
        self.files[path] = content

    def run_command(self, command, timeout=60, envs=None, on_stdout=None, on_stderr=None, background=False):
        self.commands.append((command, envs))
        for needle, result in self.rules:
            if needle in command:
                return result
        return CommandResult(exit_code=0, stdout="", stderr="")

    def get_preview_url(self, port):
        return "host", "https://host"

    def kill(self):
        pass

    def ran(self, needle: str) -> bool:
        return any(needle in c for c, _ in self.commands)


def ok(stdout=""):
    return CommandResult(exit_code=0, stdout=stdout, stderr="")


def fail(stderr="boom"):
    return CommandResult(exit_code=1, stdout="", stderr=stderr)


def strategy_for(sandbox):
    strategy = MagicMock()
    strategy.provider_name = "fake"
    strategy.is_configured.return_value = True
    strategy.create_sandbox.return_value = sandbox
    return strategy


def repo_with(reference_apps, github=None):
    repo = MagicMock()
    repo.get_active_project_id.return_value = "p1"
    project = {"id": "p1", "referenceApps": reference_apps}
    if github:
        project["github"] = github
    repo.get_projects.return_value = [project]
    repo.get_tasks.return_value = []
    return repo


NODE_REF = {"name": "api-ref", "repoUrl": "https://github.com/acme/api-ref", "runtime": "node", "ref": SHA}
PY_REF = {"name": "py-ref", "repoUrl": "https://github.com/acme/py-ref", "runtime": "python"}


@pytest.fixture
def defaults_dir(tmp_path):
    node = tmp_path / "node-api"
    (node / "src").mkdir(parents=True)
    (node / "reference.yaml").write_text("runtime: node\ntags: [node-api]\nconventions: CONVENTIONS.md\n")
    (node / "CONVENTIONS.md").write_text("Use pino for logging.")
    (node / "src" / "index.js").write_text("console.log('hi')")
    (node / "big.txt").write_text("x" * (ReferenceInstaller.MAX_FILE_BYTES + 1))
    (node / "logo.png").write_bytes(b"\x89PNG\xff\xfe\x00")
    (node / "node_modules").mkdir()
    (node / "node_modules" / "dep.js").write_text("x")
    py = tmp_path / "py-svc"
    py.mkdir()
    (py / "reference.yaml").write_text("runtime: python\n")
    (py / "main.py").write_text("print('hi')")
    (tmp_path / "no-manifest").mkdir()
    (tmp_path / "no-manifest" / "a.txt").write_text("a")
    return str(tmp_path)


def resolver(reference_apps=None, defaults=None, enabled=True, github=None):
    return ReferenceAppResolver(
        enabled=lambda: enabled,
        data_repository=repo_with(reference_apps or [], github),
        defaults_dir=defaults,
    )


# --- resolver ---------------------------------------------------------------


def test_runtime_normalisation():
    assert {normalize_runtime(r) for r in ["node", "React", "typescript", "javascript"]} == {"node"}
    assert normalize_runtime("python") == "python"


def test_disabled_resolves_nothing(defaults_dir):
    res = resolver([NODE_REF], defaults_dir, enabled=False).resolve("p1", "node", SEED)
    assert res.candidates == []


def test_project_reference_before_default(defaults_dir):
    res = resolver([NODE_REF], defaults_dir).resolve("p1", "react", SEED)
    assert [c.name for c in res.candidates] == ["api-ref", "node-api"]
    assert res.candidates[0].source == "project-reference"


def test_defaults_are_seed_only(defaults_dir):
    assert resolver([], defaults_dir).resolve("p1", "node", ANCHOR).candidates == []
    assert [c.name for c in resolver([], defaults_dir).resolve("p1", "python", SEED).candidates] == ["py-svc"]


def test_folder_without_manifest_ignored(defaults_dir):
    names = [r.name for r in resolver([], defaults_dir).default_references()]
    assert names == ["node-api", "py-svc"]


def test_missing_defaults_folder(tmp_path):
    assert resolver([], str(tmp_path / "nope")).default_references() == []


def test_tag_match():
    tagged = {"name": "ui", "repoUrl": "https://github.com/acme/ui", "runtime": "other", "tags": ["react"]}
    assert [c.name for c in resolver([tagged]).resolve("p1", "node", ANCHOR).candidates] == ["ui"]


def test_named_reference_wins():
    second = dict(NODE_REF, name="second", repoUrl="https://github.com/acme/second")
    res = resolver([NODE_REF, second]).resolve("p1", "node", ANCHOR, name="second")
    assert [c.name for c in res.candidates] == ["second", "api-ref"]


def test_unknown_name_falls_back_with_notice():
    res = resolver([NODE_REF]).resolve("p1", "node", ANCHOR, name="ghost")
    assert [c.name for c in res.candidates] == ["api-ref"]
    assert "ghost" in res.notices[0]


def test_named_reference_sets_runtime_in_seed_mode():
    res = resolver([NODE_REF, PY_REF]).resolve("p1", "node", SEED, name="py-ref")
    assert res.runtime == "python"
    assert res.candidates[0].name == "py-ref"
    assert "python" in res.notices[0]


def test_mismatched_named_reference_rejected_in_anchor_mode():
    res = resolver([NODE_REF, PY_REF]).resolve("p1", "node", ANCHOR, name="py-ref")
    assert res.runtime == "node"
    assert [c.name for c in res.candidates] == ["api-ref"]
    assert "py-ref" in res.notices[0]


def test_project_token_used_when_entry_has_none():
    res = resolver([PY_REF], github={"token": TOKEN}).resolve("p1", "python", ANCHOR)
    assert res.candidates[0].token == TOKEN


# --- installer --------------------------------------------------------------


def git_ref(**kw):
    base = dict(name="api-ref", source="project-reference", runtime="node",
                repo_url="https://github.com/acme/api-ref", token=TOKEN)
    base.update(kw)
    return ReferenceApp(**base)


def test_clone_by_sha_keeps_token_out_of_commands():
    sbx = FakeSandbox([("rev-parse HEAD", ok(SHA + "\n")), ("for f in", ok("CONVENTIONS.md\n"))])
    logs = []
    installed = ReferenceInstaller().install(
        sbx, git_ref(ref=SHA, conventions_path="CONVENTIONS.md"),
        "/home/user/reference", keep_git=True, read_only=True, log=logs.append,
    )
    assert installed.sha == SHA
    assert installed.conventions_path == "/home/user/reference/CONVENTIONS.md"
    assert sbx.ran("clone --depth 1 https://github.com/acme/api-ref")
    assert sbx.ran(f"fetch -q --depth 1 origin {SHA}")
    assert sbx.ran("chmod -R a-w /home/user/reference")
    assert all(TOKEN not in cmd for cmd, _ in sbx.commands)
    assert any(envs and envs.get("HAVRE_REF_TOKEN") == TOKEN for _, envs in sbx.commands)
    assert TOKEN not in "\n".join(logs)


def test_clone_by_branch_and_seed_reinit():
    sbx = FakeSandbox([("rev-parse HEAD", ok(SHA))])
    installed = ReferenceInstaller().install(
        sbx, git_ref(ref="main", token=None), "/home/user/app", keep_git=False, read_only=False
    )
    assert installed.sha == SHA
    assert sbx.ran("--branch main")
    assert sbx.ran("rm -rf /home/user/app/.git && git -C /home/user/app init -q")
    assert not sbx.ran("chmod")
    assert all(envs is None for _, envs in sbx.commands)


def test_clone_failure_returns_none_and_redacts():
    sbx = FakeSandbox([("clone", fail(f"auth failed for {TOKEN}"))])
    logs = []
    assert ReferenceInstaller().install(sbx, git_ref(), "/r", True, True, log=logs.append) is None
    assert "Notice" in logs[0] and TOKEN not in logs[0]


def test_local_upload_skips_binaries_large_and_vendor(defaults_dir):
    sbx = FakeSandbox()
    ref = resolver([], defaults_dir).default_references()[0]
    installed = ReferenceInstaller().install(sbx, ref, "/home/user/app", keep_git=False, read_only=False)
    assert installed.sha is None and installed.source == "default-reference"
    assert sorted(sbx.files) == ["/home/user/app/CONVENTIONS.md", "/home/user/app/src/index.js"]


# --- PoC spikes -------------------------------------------------------------


def poc_service(sbx, res):
    return PocSandboxService(
        gemini_api_key="g", sandbox_strategy=strategy_for(sbx), reference_resolver=res
    )


def run_poc(service, **kw):
    args = dict(adr_title="Cache", adr_content="Use a cache", runtime="node", keep_alive_for_preview=False)
    args.update(kw)
    return service.execute_poc(**args)


def pi_prompt(sbx):
    return next(c for c, _ in sbx.commands if c.startswith("export PATH") and " pi " in c)


def test_poc_seed_from_project_reference():
    sbx = FakeSandbox([("rev-parse HEAD", ok(SHA))])
    res = run_poc(poc_service(sbx, resolver([NODE_REF])))
    assert res["success"] is True
    assert (res["templateSource"], res["referenceName"], res["referenceSha"]) == ("project-reference", "api-ref", SHA)
    assert not any(p.endswith("index.test.js") for p in sbx.files)
    assert "was started from the reference application" in pi_prompt(sbx)
    assert "api-ref" in pi_prompt(sbx)


def test_poc_seed_from_default(defaults_dir):
    sbx = FakeSandbox()
    res = run_poc(poc_service(sbx, resolver([], defaults_dir)), runtime="python")
    assert res["templateSource"] == "default-reference"
    assert "/home/user/app/main.py" in sbx.files


def test_poc_clone_failure_falls_back_to_default(defaults_dir):
    sbx = FakeSandbox([("clone", fail())])
    res = run_poc(poc_service(sbx, resolver([NODE_REF], defaults_dir)))
    assert res["templateSource"] == "default-reference"
    assert res["referenceName"] == "node-api"


def test_poc_static_when_nothing_resolves():
    sbx = FakeSandbox()
    service = poc_service(sbx, resolver([], None))
    res = run_poc(service)
    assert (res["templateSource"], res["referenceName"], res["referenceSha"]) == ("static", None, None)
    assert "/home/user/app/index.test.js" in sbx.files
    assert "REFERENCE APPLICATION" not in pi_prompt(sbx)


def test_poc_toggle_off_matches_previous_prompt():
    sbx_off, sbx_plain = FakeSandbox(), FakeSandbox()
    run_poc(poc_service(sbx_off, resolver([NODE_REF], enabled=False)))
    run_poc(PocSandboxService(gemini_api_key="g", sandbox_strategy=strategy_for(sbx_plain)))
    assert pi_prompt(sbx_off) == pi_prompt(sbx_plain)
    assert sbx_off.files == sbx_plain.files


def test_poc_with_files_is_anchored():
    sbx = FakeSandbox([("rev-parse HEAD", ok(SHA))])
    res = run_poc(poc_service(sbx, resolver([NODE_REF])), files={"a.js": "x"})
    assert res["templateSource"] == "project-reference"
    assert sbx.ran("chmod -R a-w /home/user/reference")
    assert "checked out read-only at /home/user/reference" in pi_prompt(sbx)


def test_poc_named_python_reference_makes_python_spike():
    sbx = FakeSandbox([("rev-parse HEAD", ok(SHA))])
    res = run_poc(poc_service(sbx, resolver([NODE_REF, PY_REF])), reference_app="py-ref")
    assert res["runtime"] == "python"
    assert res["referenceName"] == "py-ref"


def test_poc_not_configured_reports_provenance():
    service = PocSandboxService(sandbox_strategy=strategy_for(FakeSandbox()), reference_resolver=resolver([NODE_REF]))
    with patch.object(service, "get_gemini_api_key", return_value=None):
        res = run_poc(service)
    assert res["success"] is False and res["templateSource"] == "static"


# --- WBS tasks --------------------------------------------------------------

GH = {"repoUrl": "https://github.com/acme/target", "token": "ghp_target", "defaultBranch": "main"}


def run_wbs(sbx, res, github=None, **kw):
    service = CodeDevelopmentService(
        gemini_api_key="g", sandbox_strategy=strategy_for(sbx), reference_resolver=res
    )
    with patch("llms.code_development_service.GitHubService") as gh_cls:
        gh_cls.parse_repo_url.return_value = ("acme", "target")
        gh_cls.return_value.create_issue.return_value = {"number": 1, "html_url": "u"}
        gh_cls.return_value.create_draft_pr.return_value = {"number": 2, "html_url": "p"}
        result = service.execute_task(wbs_code="1.1", title="Add logging", github_config=github, **kw)
    return result, sbx.files["/home/user/pi_prompt.txt"]


def test_wbs_anchored_to_project_reference(defaults_dir):
    sbx = FakeSandbox([("rev-parse HEAD", ok(SHA)), ("for f in", ok("CONVENTIONS.md\n"))])
    result, prompt = run_wbs(sbx, resolver([NODE_REF], defaults_dir))
    assert (result["templateSource"], result["referenceSha"]) == ("project-reference", SHA)
    assert sbx.ran("chmod -R a-w /home/user/reference")
    assert "/home/user/reference/CONVENTIONS.md" in prompt
    assert SHA[:12] in prompt


def test_wbs_never_anchored_to_defaults(defaults_dir):
    sbx = FakeSandbox()
    result, prompt = run_wbs(sbx, resolver([], defaults_dir))
    assert result["templateSource"] == "none"
    assert not any(p.startswith("/home/user/reference") for p in sbx.files)
    assert not sbx.ran("/home/user/reference")


def test_wbs_detects_python_target():
    sbx = FakeSandbox([
        ("for f in package.json", ok("pyproject.toml\n")),
        ("rev-parse HEAD", ok(SHA)),
    ])
    result, prompt = run_wbs(sbx, resolver([NODE_REF, PY_REF]), github=GH)
    assert result["referenceName"] == "py-ref"
    assert "Target Runtime / Ecosystem**: python" in prompt


def test_wbs_points_to_target_conventions_without_reference():
    sbx = FakeSandbox([("for f in AGENTS.md", ok("AGENTS.md\n"))])
    result, prompt = run_wbs(sbx, resolver([]))
    assert prompt.endswith("Follow the conventions in /home/user/app/AGENTS.md.")
    assert result["templateSource"] == "none"


def test_wbs_prompt_unchanged_with_nothing_to_anchor():
    sbx_on, sbx_off = FakeSandbox(), FakeSandbox()
    _, prompt_on = run_wbs(sbx_on, resolver([]))
    _, prompt_off = run_wbs(sbx_off, resolver([NODE_REF], enabled=False))
    plain = CodeDevelopmentService(gemini_api_key="g", sandbox_strategy=strategy_for(FakeSandbox()))
    expected = plain.generate_wbs_prompt(wbs_code="1.1", title="Add logging", runtime="node", dependencies=[])
    assert prompt_on == prompt_off == expected


def test_wbs_clone_failure_runs_without_reference():
    sbx = FakeSandbox([("clone --depth 1 https://github.com/acme/api-ref", fail())])
    result, prompt = run_wbs(sbx, resolver([NODE_REF]))
    assert result["success"] is True
    assert result["templateSource"] == "none"
    assert "REFERENCE APPLICATION" not in prompt


# --- API and features -------------------------------------------------------


@pytest.fixture
def client(tmp_path):
    app = FastAPI()
    ApiPersistence(app, JsonDataRepository(str(tmp_path / "data.json")))
    ApiFeatures(app)
    return TestClient(app)


def test_reference_apps_saved_and_kept(client):
    pid = client.post("/api/projects", json={"name": "P", "referenceApps": [NODE_REF]}).json()["project"]["id"]
    client.put(f"/api/projects/{pid}", json={"name": "Renamed"})
    project = next(p for p in client.get("/api/projects").json()["projects"] if p["id"] == pid)
    assert project["referenceApps"] == [NODE_REF]


@pytest.mark.parametrize(
    "apps",
    [[NODE_REF, NODE_REF], [{"name": "x", "runtime": "node"}], [{"name": "x", "repoUrl": "u"}]],
)
def test_invalid_reference_apps_rejected(client, apps):
    pid = client.post("/api/projects", json={"name": "P"}).json()["project"]["id"]
    assert client.put(f"/api/projects/{pid}", json={"referenceApps": apps}).status_code == 400


def test_features_flag(client, monkeypatch):
    monkeypatch.setenv("REFERENCE_APPS_ENABLED", "true")
    assert client.get("/api/features").json()["REFERENCE_APPS_ENABLED"] is True
    monkeypatch.delenv("REFERENCE_APPS_ENABLED")
    assert client.get("/api/features").json()["REFERENCE_APPS_ENABLED"] is False
