# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""How repositories get into a sandbox and how finished work gets out.

A GitHub token enters a sandbox only as the environment of the single command
that fetches a repository, before any agent or project code runs there. Work
leaves as a git bundle, which the server checks and pushes itself. See
openspec/changes/add-discord-factory-loop/design.md, D9 and D10."""
import base64
import binascii
import os
import re
import shlex
import subprocess
import tempfile
from typing import Optional

from llms.sandbox.base import SandboxInstance

TOKEN_ENV = "HAVRE_REF_TOKEN"
CREDENTIAL_HELPER = (
    "!f() { echo username=x-access-token; echo \"password=$" + TOKEN_ENV + "\"; }; f"
)
ENSURE_GIT = "git --version 2>/dev/null || (apt-get update && apt-get install -y git)"
REDACTED = "[REDACTED_GITHUB_TOKEN]"

BRANCH_PREFIX = "haiven/"
MAX_BUNDLE_BYTES = 50 * 1024 * 1024
GIT_TIMEOUT_SECONDS = 180

_BUNDLE_PATH = "/tmp/havre-work.bundle"
_SHA = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
_BASE_REF = "refs/havre/base"
# What server-side git may see of the server's environment: how to reach GitHub.
_PASSED_ENV = (
    "PATH",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "GIT_SSL_CAINFO",
)  # fmt: skip


class GitAccessError(RuntimeError):
    """A clone, export or push that did not happen; the message holds no token."""


def redact(text, token: Optional[str]) -> str:
    text = str(text)
    return text.replace(token, REDACTED) if token else text


def git_with_token(args: str) -> str:
    """A sandbox git command that reads the token from its own environment."""
    return (
        "git -c credential.helper= -c credential.helper="
        + shlex.quote(CREDENTIAL_HELPER)
        + " "
        + args
    )


def token_env(token: Optional[str]) -> Optional[dict]:
    return {TOKEN_ENV: token} if token else None


def github_url(owner: str, repo: str) -> str:
    return f"https://github.com/{owner}/{repo}.git"


def clone(
    sandbox: SandboxInstance,
    repo_url: str,
    token: Optional[str],
    target_dir: str,
    branch: Optional[str] = None,
    depth: Optional[int] = None,
) -> None:
    """Clone into target_dir (replaced), leaving no credential behind."""
    target = shlex.quote(target_dir)
    sandbox.run_command(ENSURE_GIT, timeout=90)
    sandbox.run_command(f"rm -rf {target}", timeout=30)
    options = (f"--depth {depth} " if depth else "") + (
        f"--branch {shlex.quote(branch)} " if branch else ""
    )
    result = sandbox.run_command(
        git_with_token(f"clone {options}{shlex.quote(repo_url)} {target}"),
        timeout=120,
        envs=token_env(token),
    )
    if result.exit_code != 0:
        reason = (result.stderr or result.stdout or "").strip()
        raise GitAccessError(redact(f"Could not clone {repo_url}: {reason}", token))


def head_sha(sandbox: SandboxInstance, directory: str) -> Optional[str]:
    """The commit checked out in directory; None in a repository without commits.
    Read it before an agent runs: afterwards the answer cannot be trusted."""
    result = sandbox.run_command(
        f"git -C {shlex.quote(directory)} rev-parse --verify HEAD", timeout=30
    )
    sha = (result.stdout or "").strip()
    return sha if result.exit_code == 0 and _SHA.fullmatch(sha) else None


def commit_all(sandbox: SandboxInstance, directory: str, message: str) -> None:
    """Commit what is uncommitted; nothing to commit is fine (the agent may have
    committed its work itself)."""
    result = sandbox.run_command(
        f"cd {shlex.quote(directory)} && git add -A && "
        f"(git diff --cached --quiet || git commit -m {shlex.quote(message)})",
        timeout=60,
    )
    if result.exit_code != 0:
        raise GitAccessError(
            f"Could not commit the changes: {(result.stderr or result.stdout or '').strip()}"
        )


def publish_branch(
    sandbox: SandboxInstance,
    directory: str,
    repo_url: str,
    token: Optional[str],
    branch: str,
    base_sha: Optional[str],
    default_branch: str,
    force: bool = False,
) -> None:
    """Take the branch's commits since base_sha out of the sandbox and push them
    from the server. Raises GitAccessError, having pushed nothing, otherwise."""
    check_branch(branch, default_branch)
    push_bundle(export_bundle(sandbox, directory, branch, base_sha), repo_url, token, branch, base_sha, force)


def check_branch(branch: str, default_branch: str) -> None:
    valid = re.fullmatch(r"haiven/[A-Za-z0-9][A-Za-z0-9._/-]*", branch or "")
    if not valid or ".." in branch or branch == default_branch:
        raise GitAccessError(
            f"Refusing to push '{branch}': only {BRANCH_PREFIX} branches other than the default branch are pushed"
        )


def export_bundle(
    sandbox: SandboxInstance, directory: str, branch: str, base_sha: Optional[str]
) -> bytes:
    ref = shlex.quote(f"refs/heads/{branch}")
    exclude = f" ^{base_sha}" if base_sha else ""
    created = sandbox.run_command(
        f"cd {shlex.quote(directory)} && git bundle create -q {_BUNDLE_PATH} {ref}{exclude} "
        f"&& wc -c < {_BUNDLE_PATH}",
        timeout=120,
    )
    if created.exit_code != 0:
        reason = (created.stderr or created.stdout or "").strip()
        if "empty bundle" in reason:
            raise GitAccessError("There are no changes to push")
        raise GitAccessError(f"Could not export the work: {reason}")
    size = (created.stdout or "").strip()
    if not size.isdigit():
        raise GitAccessError("Could not export the work: the sandbox reported no size")
    if int(size) > MAX_BUNDLE_BYTES:
        raise _too_large()

    encoded = sandbox.run_command(f"base64 < {_BUNDLE_PATH}", timeout=120)
    if encoded.exit_code != 0:
        raise GitAccessError(f"Could not export the work: {(encoded.stderr or '').strip()}")
    # The size above is the sandbox's word; this is what actually arrived.
    if len(encoded.stdout) > MAX_BUNDLE_BYTES * 3 // 2:
        raise _too_large()
    try:
        bundle = base64.b64decode("".join(encoded.stdout.split()), validate=True)
    except (binascii.Error, ValueError) as error:
        raise GitAccessError("Could not export the work: it arrived damaged") from error
    if len(bundle) > MAX_BUNDLE_BYTES:
        raise _too_large()
    return bundle


def _too_large() -> GitAccessError:
    return GitAccessError(
        f"The work exceeds the limit of {MAX_BUNDLE_BYTES // (1024 * 1024)} MB; nothing was pushed"
    )


def push_bundle(
    bundle: bytes,
    repo_url: str,
    token: Optional[str],
    branch: str,
    base_sha: Optional[str],
    force: bool = False,
) -> None:
    """Push the bundle's branch through a temporary bare repository. Nothing is
    checked out and only this server's settings apply, so no hook, filter or
    configuration from the sandbox can run."""
    ref = f"refs/heads/{branch}"
    with tempfile.TemporaryDirectory(prefix="havre-push-") as folder:
        repository = os.path.join(folder, "repository.git")
        bundle_path = os.path.join(folder, "work.bundle")
        with open(bundle_path, "wb") as file:
            file.write(bundle)

        def git(*args: str, action: str, with_token: bool = False) -> str:
            return _server_git(folder, repository, args, action, token if with_token else None, token)

        _server_git(folder, None, ("init", "-q", "--bare", repository), "prepare the push", None, token)
        if base_sha:
            git(
                "fetch", "-q", "--no-tags", "--depth", "1", repo_url, f"{base_sha}:{_BASE_REF}",
                action="read the starting commit from GitHub",
                with_token=True,
            )  # fmt: skip
        elif git("ls-remote", "--heads", repo_url, action="read the repository", with_token=True).strip():
            # Only an empty repository has no starting commit to check against.
            raise GitAccessError(f"Refusing to push {branch}: its starting commit is unknown")
        git(
            "-c", "fetch.fsckObjects=true", "fetch", "-q", "--no-tags", bundle_path, f"{ref}:{ref}",
            action="read the work (does the branch still start from the original commit?)",
        )  # fmt: skip
        if base_sha:
            git(
                "merge-base", "--is-ancestor", _BASE_REF, ref,
                action="push: the branch no longer starts from the original commit",
            )  # fmt: skip
        git(
            "push", "-q", "--no-verify", "--no-follow-tags", *(["--force"] if force else []),
            repo_url, f"{ref}:{ref}",
            action=f"push {branch}",
            with_token=True,
        )  # fmt: skip


def _server_git(folder, repository, args, action, use_token, secret) -> str:
    env = {name: os.environ[name] for name in _PASSED_ENV if name in os.environ}
    env.update(
        HOME=folder,
        LC_ALL="C",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_ATTR_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        **(token_env(use_token) or {}),
    )
    command = ["git", "-c", f"core.hooksPath={os.devnull}", "-c", "credential.helper="]
    if use_token:
        command += ["-c", f"credential.helper={CREDENTIAL_HELPER}"]
    if repository:
        command += ["--git-dir", repository]
    try:
        result = subprocess.run(
            command + list(args),
            env=env,
            cwd=folder,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        raise GitAccessError(f"Could not {action}: git took too long") from None
    except FileNotFoundError:
        raise GitAccessError(f"Could not {action}: git is not installed on the server") from None
    if result.returncode != 0:
        raise GitAccessError(redact(f"Could not {action}: {result.stderr.strip()}", secret))
    return result.stdout
