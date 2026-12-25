# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Reference apps: real codebases the in-sandbox coding agent follows.

A run is either *seeded* from a reference (greenfield PoC: the reference becomes
the starting code in /home/user/app) or *anchored* to one (existing codebase:
the reference sits read-only in /home/user/reference). See
openspec/changes/add-reference-app-anchoring/design.md.
"""
import os
import re
import shlex
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import yaml

from logger import HaivenLogger
from llms.sandbox.base import SandboxInstance

SEED = "seed"
ANCHOR = "anchor"

PROJECT_REFERENCE = "project-reference"
DEFAULT_REFERENCE = "default-reference"
STATIC = "static"
NONE = "none"

APP_DIR = "/home/user/app"
REFERENCE_DIR = "/home/user/reference"

REFERENCE_CONVENTION_FILES = ("AGENTS.md", "CONVENTIONS.md", "CONTRIBUTING.md")
TARGET_CONVENTION_FILES = ("AGENTS.md", "CONVENTIONS.md")

_NODE_RUNTIMES = {"node", "nodejs", "javascript", "typescript", "react", "js", "ts"}
_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
_TOKEN_ENV = "HAVRE_REF_TOKEN"
_CREDENTIAL_HELPER = (
    "!f() { echo username=x-access-token; echo \"password=$" + _TOKEN_ENV + "\"; }; f"
)
_ENSURE_GIT = "git --version 2>/dev/null || (apt-get update && apt-get install -y git)"


def normalize_runtime(runtime: Optional[str]) -> str:
    value = (runtime or "").strip().lower()
    return "node" if value in _NODE_RUNTIMES else value


@dataclass
class ReferenceApp:
    name: str
    source: str
    runtime: str
    tags: List[str] = field(default_factory=list)
    conventions_path: Optional[str] = None
    repo_url: Optional[str] = None
    ref: Optional[str] = None
    token: Optional[str] = None
    local_path: Optional[str] = None

    def matches(self, runtime: str) -> bool:
        return self.runtime == runtime

    def tagged(self, runtime: str) -> bool:
        return runtime in [normalize_runtime(t) for t in self.tags]


@dataclass
class Resolution:
    """References to try in order (the first that installs wins), the run's
    effective runtime, and notices for the run log."""

    candidates: List[ReferenceApp]
    runtime: str
    notices: List[str] = field(default_factory=list)


@dataclass
class InstalledReference:
    name: str
    source: str
    root: str
    sha: Optional[str]
    conventions_path: Optional[str]  # absolute path in the sandbox


def provenance(installed: Optional[InstalledReference], fallback_source: str) -> Dict[str, Any]:
    """The templateSource / referenceName / referenceSha fields of a run's result."""
    if installed is None:
        return {"templateSource": fallback_source, "referenceName": None, "referenceSha": None}
    return {
        "templateSource": installed.source,
        "referenceName": installed.name,
        "referenceSha": installed.sha,
    }


def _first(refs: List[ReferenceApp], runtime: str) -> Optional[ReferenceApp]:
    return next((r for r in refs if r.matches(runtime)), None) or next(
        (r for r in refs if r.tagged(runtime)), None
    )


class ReferenceAppResolver:
    """Decides which reference apps a run may use (design D1)."""

    def __init__(
        self,
        enabled: Callable[[], bool] = lambda: False,
        data_repository: Optional[Any] = None,
        defaults_dir: Optional[str] = None,
    ):
        self._enabled = enabled
        self.data_repository = data_repository
        self.defaults_dir = defaults_dir

    def is_enabled(self) -> bool:
        try:
            return bool(self._enabled())
        except Exception:
            return False

    def resolve(
        self,
        project_id: Optional[str],
        runtime: Optional[str],
        mode: str,
        name: Optional[str] = None,
    ) -> Resolution:
        effective = normalize_runtime(runtime)
        if not self.is_enabled():
            return Resolution(candidates=[], runtime=effective)

        project_refs = self.project_references(project_id)
        notices: List[str] = []
        candidates: List[ReferenceApp] = []

        if name:
            named = next((r for r in project_refs if r.name == name), None)
            if named is None:
                notices.append(
                    f"Notice: reference app '{name}' not found in the project; choosing by runtime."
                )
            elif mode == SEED:
                if named.runtime != effective:
                    notices.append(
                        f"Reference app '{named.name}' is {named.runtime}: the spike runs as {named.runtime} instead of {effective}."
                    )
                effective = named.runtime
                candidates.append(named)
            elif named.runtime != effective:
                notices.append(
                    f"Notice: reference app '{named.name}' is {named.runtime} but this run is {effective}; choosing by runtime."
                )
            else:
                candidates.append(named)

        project_match = _first(project_refs, effective)
        if project_match is not None and project_match not in candidates:
            candidates.append(project_match)

        if mode == SEED:
            default_match = _first(self.default_references(), effective)
            if default_match is not None:
                candidates.append(default_match)

        return Resolution(candidates=candidates, runtime=effective, notices=notices)

    def _project(self, project_id: Optional[str]) -> Optional[Dict[str, Any]]:
        if not self.data_repository:
            return None
        try:
            target_id = project_id or self.data_repository.get_active_project_id()
            return next(
                (p for p in self.data_repository.get_projects() if p.get("id") == target_id),
                None,
            )
        except Exception as ex:
            HaivenLogger.get().warning(f"Could not read project reference apps: {ex}")
            return None

    def project_references(self, project_id: Optional[str]) -> List[ReferenceApp]:
        project = self._project(project_id)
        if not project:
            return []
        project_token = (project.get("github") or {}).get("token")
        refs = []
        for entry in project.get("referenceApps") or []:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            repo_url = str(entry.get("repoUrl") or "").strip()
            if not name or not repo_url:
                continue
            refs.append(
                ReferenceApp(
                    name=name,
                    source=PROJECT_REFERENCE,
                    runtime=normalize_runtime(entry.get("runtime")),
                    tags=list(entry.get("tags") or []),
                    conventions_path=(entry.get("conventionsPath") or None),
                    repo_url=repo_url,
                    ref=(str(entry.get("ref")).strip() or None) if entry.get("ref") else None,
                    token=entry.get("token") or project_token or None,
                )
            )
        return refs

    def default_references(self) -> List[ReferenceApp]:
        """Folders under <knowledge pack>/reference-apps with a reference.yaml (design D5)."""
        if not self.defaults_dir or not os.path.isdir(self.defaults_dir):
            return []
        refs = []
        for name in sorted(os.listdir(self.defaults_dir)):
            folder = os.path.join(self.defaults_dir, name)
            manifest = os.path.join(folder, "reference.yaml")
            if not os.path.isfile(manifest):
                continue
            try:
                with open(manifest, encoding="utf-8") as fh:
                    data = yaml.safe_load(fh) or {}
            except Exception as ex:
                HaivenLogger.get().warning(f"Ignoring reference app '{name}': {ex}")
                continue
            if not isinstance(data, dict) or not data.get("runtime"):
                HaivenLogger.get().warning(
                    f"Ignoring reference app '{name}': reference.yaml has no runtime"
                )
                continue
            refs.append(
                ReferenceApp(
                    name=name,
                    source=DEFAULT_REFERENCE,
                    runtime=normalize_runtime(data.get("runtime")),
                    tags=list(data.get("tags") or []),
                    conventions_path=data.get("conventions") or None,
                    local_path=folder,
                )
            )
        return refs


class ReferenceInstaller:
    """Places a reference app in the sandbox (design D2)."""

    MAX_FILE_BYTES = 256 * 1024
    SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv"}

    def install(
        self,
        sandbox: SandboxInstance,
        ref_app: ReferenceApp,
        target_dir: str,
        keep_git: bool,
        read_only: bool,
        log: Callable[[str], None] = lambda _msg: None,
    ) -> Optional[InstalledReference]:
        """Returns None (after logging a notice) when the reference cannot be placed."""
        token = ref_app.token

        def safe_log(msg: str):
            log(msg.replace(token, "[REDACTED_TOKEN]") if token and token in msg else msg)

        try:
            if ref_app.repo_url:
                sha = self._clone(sandbox, ref_app, target_dir, safe_log)
                if sha is None:
                    return None
                if not keep_git:
                    sandbox.run_command(
                        f"rm -rf {shlex.quote(target_dir)}/.git && git -C {shlex.quote(target_dir)} init -q",
                        timeout=30,
                    )
            elif ref_app.local_path:
                if not self._upload(sandbox, ref_app.local_path, target_dir, safe_log):
                    return None
                sha = None
            else:
                return None

            conventions = find_first_file(
                sandbox,
                target_dir,
                ([ref_app.conventions_path] if ref_app.conventions_path else [])
                + list(REFERENCE_CONVENTION_FILES),
            )
            if read_only:
                sandbox.run_command(f"chmod -R a-w {shlex.quote(target_dir)}", timeout=30)
            safe_log(
                f"📐 Reference app '{ref_app.name}' ({ref_app.source}"
                f"{', ' + sha[:12] if sha else ''}) placed at {target_dir}"
            )
            return InstalledReference(
                name=ref_app.name,
                source=ref_app.source,
                root=target_dir,
                sha=sha,
                conventions_path=f"{target_dir}/{conventions}" if conventions else None,
            )
        except Exception as ex:
            safe_log(f"Notice: could not place reference app '{ref_app.name}': {ex}")
            return None

    def _git(self, args: str) -> str:
        return (
            "git -c credential.helper= -c credential.helper="
            + shlex.quote(_CREDENTIAL_HELPER)
            + " "
            + args
        )

    def _clone(
        self, sandbox: SandboxInstance, ref_app: ReferenceApp, target_dir: str, log
    ) -> Optional[str]:
        envs = {_TOKEN_ENV: ref_app.token} if ref_app.token else None
        target = shlex.quote(target_dir)
        url = shlex.quote(ref_app.repo_url)
        ref = ref_app.ref
        is_sha = bool(ref and _SHA_RE.match(ref.lower()))

        sandbox.run_command(_ENSURE_GIT, timeout=90)
        sandbox.run_command(f"rm -rf {target}", timeout=30)
        branch = f"--branch {shlex.quote(ref)} " if ref and not is_sha else ""
        res = sandbox.run_command(
            self._git(f"clone --depth 1 {branch}{url} {target}"), timeout=120, envs=envs
        )
        if res.exit_code != 0:
            log(
                f"Notice: could not clone reference app '{ref_app.name}': "
                f"{(res.stderr or res.stdout).strip()}"
            )
            return None

        if is_sha:
            fetch = sandbox.run_command(
                f"cd {target} && "
                + self._git(f"fetch -q --depth 1 origin {shlex.quote(ref)}")
                + f" && git checkout -q {shlex.quote(ref)}",
                timeout=120,
                envs=envs,
            )
            if fetch.exit_code != 0:
                fetch = sandbox.run_command(
                    f"cd {target} && "
                    + self._git("fetch -q --unshallow")
                    + f" && git checkout -q {shlex.quote(ref)}",
                    timeout=180,
                    envs=envs,
                )
            if fetch.exit_code != 0:
                log(
                    f"Notice: reference app '{ref_app.name}' has no commit {ref}: "
                    f"{(fetch.stderr or fetch.stdout).strip()}"
                )
                return None

        rev = sandbox.run_command(f"git -C {target} rev-parse HEAD", timeout=30)
        return (rev.stdout or "").strip() or None

    def _upload(self, sandbox: SandboxInstance, local_path: str, target_dir: str, log) -> bool:
        if not os.path.isdir(local_path):
            log(f"Notice: reference app folder {local_path} does not exist")
            return False
        sandbox.run_command(f"mkdir -p {shlex.quote(target_dir)}", timeout=30)
        written = 0
        for root, dirs, files in os.walk(local_path):
            dirs[:] = sorted(d for d in dirs if d not in self.SKIP_DIRS)
            for fname in sorted(files):
                path = os.path.join(root, fname)
                rel = os.path.relpath(path, local_path)
                if rel == "reference.yaml":
                    continue
                if os.path.getsize(path) > self.MAX_FILE_BYTES:
                    continue
                try:
                    with open(path, encoding="utf-8") as fh:
                        content = fh.read()
                except (UnicodeDecodeError, OSError):
                    continue
                sandbox.write_file(f"{target_dir}/{rel.replace(os.sep, '/')}", content)
                written += 1
        return written > 0


def find_first_file(sandbox: SandboxInstance, directory: str, candidates: List[str]) -> Optional[str]:
    """The first of candidates (relative paths) that exists under directory."""
    names = [c for c in candidates if c]
    if not names:
        return None
    checks = " ".join(shlex.quote(n) for n in names)
    res = sandbox.run_command(
        f'cd {shlex.quote(directory)} 2>/dev/null && for f in {checks}; do [ -f "$f" ] && echo "$f"; done; true',
        timeout=30,
    )
    found = [line.strip() for line in (res.stdout or "").splitlines() if line.strip()]
    return next((n for n in names if n in found), None)


def detect_runtime(sandbox: SandboxInstance, directory: str) -> Optional[str]:
    """node for package.json, python for pyproject.toml / requirements.txt / setup.py."""
    found = find_first_file(
        sandbox, directory, ["package.json", "pyproject.toml", "requirements.txt", "setup.py"]
    )
    if found == "package.json":
        return "node"
    if found:
        return "python"
    return None


def anchor_prompt_section(installed: InstalledReference) -> str:
    version = installed.sha[:12] if installed.sha else "local copy"
    conventions = (
        f" and its conventions file {installed.conventions_path}"
        if installed.conventions_path
        else ""
    )
    return (
        "\n\n### REFERENCE APPLICATION\n"
        f"A reference application is checked out read-only at {installed.root} "
        f"('{installed.name}', {version}). It is the example of how this team builds software.\n"
        f"Before writing code, read it{conventions}. Follow its structure, naming, logging, "
        "error handling, configuration and test style.\n"
        f"Do not copy its business logic and do not modify files under {installed.root}."
    )


def seed_prompt_section(installed: InstalledReference) -> str:
    conventions = (
        f" Its conventions are in {installed.conventions_path}."
        if installed.conventions_path
        else ""
    )
    return (
        "\n\n### REFERENCE APPLICATION\n"
        f"The project in {APP_DIR} was started from the reference application '{installed.name}'. "
        "Extend it: keep its structure, naming, logging, error handling, configuration and test style, "
        f"and remove example code the spike does not need.{conventions}"
    )


def target_conventions_section(path: str) -> str:
    return f"\n\nFollow the conventions in {path}."
