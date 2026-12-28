# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Getting repositories into a sandbox and finished work out, with real git: the
"sandbox" runs its commands in a local folder and "GitHub" is a bare repository."""
import os
import subprocess
import tempfile
from unittest.mock import MagicMock, patch

import pytest

from llms.code_development_service import CodeDevelopmentService
from llms.poc_sandbox_service import PocSandboxService
from llms.sandbox import git_access
from llms.sandbox.base import CommandResult, SandboxInstance
from llms.sandbox.e2b_strategy import E2BSandboxInstance
from llms.sandbox.git_access import GitAccessError, clone, commit_all, head_sha, publish_branch

TOKEN = "ghs_secret_token_123"
BRANCH = "haiven/work"


class LocalSandbox(SandboxInstance):
    """Runs commands in a local shell with its own home and /tmp."""

    def __init__(self, root):
        self.root = root
        self.home = root / "home"
        self.home.mkdir(parents=True)
        self.calls = []

    sandbox_id = "local"

    def run_command(self, command, timeout=60, envs=None, on_stdout=None, on_stderr=None, background=False):
        self.calls.append((command, envs))
        env = {
            "PATH": os.environ["PATH"], "HOME": str(self.home),
            "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@a", "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@a",
            **(envs or {}),
        }  # fmt: skip
        command = command.replace("/tmp/havre-work.bundle", str(self.root / "work.bundle"))
        done = subprocess.run(["bash", "-c", command], env=env, capture_output=True, text=True, timeout=timeout)
        return CommandResult(exit_code=done.returncode, stdout=done.stdout, stderr=done.stderr)

    def write_file(self, path, content):
        raise NotImplementedError

    def get_preview_url(self, port):
        return "host", "https://host"

    def kill(self):
        pass


@pytest.fixture
def temporary(tmp_path, monkeypatch):
    """Where the server puts its temporary folders."""
    folder = tmp_path / "server-tmp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


class Setup:
    def __init__(self, root):
        self.sandbox = LocalSandbox(root / "sandbox")
        self.remote = str(root / "github.git")
        self.app = str(root / "sandbox" / "app")
        self.git("init", "-q", "--bare", "-b", "main", self.remote)
        seed = str(root / "seed")
        self.shell(
            f"git init -q -b main {seed} && cd {seed} && echo one > file && git add . && git commit -qm one "
            f"&& echo two > file && git commit -qam two && git push -q {self.remote} main"
        )
        clone(self.sandbox, self.remote, TOKEN, self.app)
        self.base = head_sha(self.sandbox, self.app)
        self.shell(f"cd {self.app} && git checkout -q -b {BRANCH}")

    def shell(self, command):
        result = self.sandbox.run_command(command)
        assert result.exit_code == 0, result.stderr
        return result.stdout.strip()

    def git(self, *args):
        return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()

    def work(self, command="echo new > new"):
        self.shell(f"cd {self.app} && {command}")
        commit_all(self.sandbox, self.app, "it's work")

    def publish(self, branch=BRANCH, base="", **options):
        base = self.base if base == "" else base
        publish_branch(self.sandbox, self.app, self.remote, TOKEN, branch, base, "main", **options)

    def branches(self):
        return self.git("--git-dir", self.remote, "for-each-ref", "--format=%(refname)").split()


@pytest.fixture
def setup(tmp_path, temporary):
    created = Setup(tmp_path)
    yield created
    assert list(temporary.iterdir()) == [], "the server's temporary folder was left behind"


ONLY_MAIN = ["refs/heads/main"]


def test_a_clone_leaves_no_token(setup):
    assert all(TOKEN not in command for command, _ in setup.sandbox.calls)
    assert all("clone" in command for command, envs in setup.sandbox.calls if envs)
    assert setup.shell(f"cd {setup.app} && git remote get-url origin") == setup.remote
    found = subprocess.run(["grep", "-rl", TOKEN, str(setup.sandbox.root)], capture_output=True, text=True)
    assert found.stdout == ""


def test_a_failed_clone_names_the_repository_but_not_the_token(setup, tmp_path):
    with pytest.raises(GitAccessError) as error:
        clone(setup.sandbox, str(tmp_path / f"missing-{TOKEN}"), TOKEN, setup.app)
    assert "missing-" in str(error.value) and TOKEN not in str(error.value)


def test_only_the_runs_branch_is_pushed(setup):
    setup.work("git tag a-tag && git branch haiven/other && echo new > new")
    setup.publish()
    assert setup.branches() == [f"refs/heads/{BRANCH}", "refs/heads/main"]
    assert setup.git("--git-dir", setup.remote, "show", f"{BRANCH}:new") == "new"
    assert setup.git("--git-dir", setup.remote, "log", "-1", "--format=%s", BRANCH) == "it's work"


def test_work_the_agent_committed_itself_is_pushed(setup):
    setup.work("echo new > new && git add . && git commit -qm mine")
    setup.publish()
    assert setup.git("--git-dir", setup.remote, "log", "-1", "--format=%s", BRANCH) == "mine"


def test_binary_files_survive(setup):
    setup.work("head -c 100000 /dev/urandom > blob")
    setup.publish()
    expected = setup.shell(f"cd {setup.app} && git rev-parse HEAD:blob")
    assert setup.git("--git-dir", setup.remote, "rev-parse", f"{BRANCH}:blob") == expected


def test_hooks_and_configuration_of_the_working_copy_do_not_run_on_the_server(setup, tmp_path):
    marker = tmp_path / "ran"
    setup.work("echo new > new")
    for hook in ("pre-push", "post-checkout", "reference-transaction"):
        setup.shell(
            f"cd {setup.app} && printf '#!/bin/sh\\ntouch {marker}-{hook}\\n' > .git/hooks/{hook} && chmod +x .git/hooks/{hook}"
        )
    setup.shell(f"cd {setup.app} && git config core.sshCommand 'touch {marker}' && git config filter.x.smudge 'touch {marker}'")
    for leftover in tmp_path.glob("ran*"):
        leftover.unlink()
    setup.publish()
    assert f"refs/heads/{BRANCH}" in setup.branches()
    assert not list(tmp_path.glob("ran*"))


def test_the_servers_own_git_configuration_is_not_used(setup, tmp_path, monkeypatch):
    home = tmp_path / "server-home"
    home.mkdir()
    (home / ".gitconfig").write_text("[broken")
    monkeypatch.setenv("HOME", str(home))
    setup.work()
    setup.publish()
    monkeypatch.undo()
    assert f"refs/heads/{BRANCH}" in setup.branches()


def test_oversized_work_is_refused(setup, monkeypatch):
    monkeypatch.setattr(git_access, "MAX_BUNDLE_BYTES", 1000)
    setup.work("head -c 5000 /dev/urandom > blob")
    with pytest.raises(GitAccessError, match="exceeds the limit"):
        setup.publish()
    assert setup.branches() == ONLY_MAIN


def test_a_size_the_sandbox_lied_about_is_refused(setup, monkeypatch):
    monkeypatch.setattr(git_access, "MAX_BUNDLE_BYTES", 1000)
    setup.work("head -c 5000 /dev/urandom > blob")
    real = setup.sandbox.run_command

    def lying(command, **options):
        result = real(command, **options)
        return CommandResult(0, "10", "") if "wc -c" in command else result

    setup.sandbox.run_command = lying
    with pytest.raises(GitAccessError, match="exceeds the limit"):
        setup.publish()
    assert setup.branches() == ONLY_MAIN


@pytest.mark.parametrize(
    "rewrite",
    ["git commit -q --amend -m rewritten", "git checkout -q --orphan x && git commit -qm x && git branch -M x haiven/work"],
)
def test_a_rewritten_base_is_refused(setup, rewrite):
    setup.shell(f"cd {setup.app} && {rewrite}")
    with pytest.raises(GitAccessError, match="original commit"):
        setup.publish()
    assert setup.branches() == ONLY_MAIN


def test_an_unknown_starting_commit_is_refused(setup):
    setup.work()
    with pytest.raises(GitAccessError, match="unknown"):
        setup.publish(base=None)
    assert setup.branches() == ONLY_MAIN


@pytest.mark.parametrize("branch", ["main", "feature/x", "haiven/../main", "haiven/", "+haiven/x", "haiven/a:main"])
def test_other_branches_are_refused(setup, branch):
    setup.work()
    with pytest.raises(GitAccessError, match="Refusing"):
        setup.publish(branch=branch)
    assert setup.branches() == ONLY_MAIN


def test_a_default_branch_under_our_prefix_is_refused():
    with pytest.raises(GitAccessError, match="Refusing"):
        git_access.check_branch("haiven/main", "haiven/main")


def test_nothing_to_push_is_reported(setup):
    commit_all(setup.sandbox, setup.app, "nothing")
    with pytest.raises(GitAccessError, match="no changes"):
        setup.publish()


def test_a_rerun_replaces_its_branch_only_when_forced(setup):
    setup.work("echo first > new")
    setup.publish()
    setup.shell(f"cd {setup.app} && git reset -q --hard {setup.base}")
    setup.work("echo second > new")
    with pytest.raises(GitAccessError, match="Could not push"):
        setup.publish()
    setup.publish(force=True)
    assert setup.git("--git-dir", setup.remote, "show", f"{BRANCH}:new") == "second"


def test_a_shallow_clone_can_be_published(setup):
    clone(setup.sandbox, f"file://{setup.remote}", TOKEN, setup.app, branch="main", depth=1)
    setup.shell(f"cd {setup.app} && git checkout -q -b {BRANCH}")
    setup.work()
    setup.publish()
    assert setup.git("--git-dir", setup.remote, "rev-list", "--count", BRANCH) == "3"


def test_a_failing_server_git_does_not_reveal_the_token(setup, tmp_path):
    setup.work()
    with pytest.raises(GitAccessError) as error:
        publish_branch(setup.sandbox, setup.app, str(tmp_path / TOKEN), TOKEN, BRANCH, setup.base, "main")
    assert TOKEN not in str(error.value) and git_access.REDACTED in str(error.value)


# --- the E2B adapter -----------------------------------------------------------


def e2b(result=None, error=None):
    raw = MagicMock()
    raw.commands.run.side_effect = error
    raw.commands.run.return_value = result
    return E2BSandboxInstance(raw)


def test_e2b_reports_a_failing_command_as_a_result():
    from e2b import CommandExitException

    result = e2b(error=CommandExitException(stderr="bad", stdout="out", exit_code=3, error=None)).run_command("x")
    assert (result.exit_code, result.stdout, result.stderr) == (3, "out", "bad")


def test_e2b_still_raises_when_the_sandbox_itself_fails():
    from e2b import TimeoutException

    with pytest.raises(TimeoutException):
        e2b(error=TimeoutException("too slow")).run_command("x")
    with pytest.raises(ConnectionError):
        e2b(error=ConnectionError()).run_command("x")


# --- the services, on E2B's real behaviour --------------------------------------


GITHUB = {"repoUrl": "https://github.com/org/repo", "token": TOKEN, "defaultBranch": "main"}
SERVICES = ["llms.code_development_service", "llms.poc_sandbox_service"]


def run_service(module, outcomes, github=GITHUB):
    """Run a service on an E2B sandbox whose commands fail as outcomes says:
    (text in the command, error output, how many times). Result, commands, server log."""
    from e2b import CommandExitException

    remaining = [list(outcome) for outcome in outcomes]
    commands = []

    def run(command, **options):
        commands.append(command)
        for outcome in remaining:
            if outcome[0] in command and outcome[2] > 0:
                outcome[2] -= 1
                raise CommandExitException(stderr=outcome[1], stdout="", exit_code=1, error=None)
        return MagicMock(exit_code=0, stdout="", stderr="")

    raw = MagicMock(sandbox_id="sb")
    raw.commands.run.side_effect = run
    raw.get_host.return_value = "host"
    strategy = MagicMock(provider_name="e2b", **{"is_configured.return_value": True})
    strategy.create_sandbox.return_value = E2BSandboxInstance(raw)
    with patch(f"{module}.GitHubService") as gh, patch(f"{module}.HaivenLogger") as logger:
        gh.parse_repo_url.return_value = ("org", "repo")
        gh.return_value.create_issue.return_value = {"number": 1, "html_url": "u"}
        if module == SERVICES[0]:
            service = CodeDevelopmentService(gemini_api_key="k", sandbox_strategy=strategy)
            result = service.execute_task(wbs_code="1", title="API", github_config=github, max_test_retries=2)
        else:
            service = PocSandboxService(gemini_api_key="k", sandbox_strategy=strategy)
            result = service.execute_poc(adr_title="ADR", github_config=github)
    return result, commands, str(logger.mock_calls)


def agents(commands):
    return [command for command in commands if "pi --provider" in command]


@pytest.mark.parametrize("module", SERVICES)
def test_no_agent_starts_after_a_failed_clone(module):
    result, commands, server_log = run_service(module, [("clone", f"denied for {TOKEN}", 9)])
    assert result["success"] is False
    assert "org/repo" in result["error"]
    assert agents(commands) == []
    assert TOKEN not in str(result) + server_log
    assert not any(TOKEN in command for command in commands)


@pytest.mark.parametrize("module", SERVICES)
@pytest.mark.parametrize("step", ["checkout -b", "pi-coding-agent"])
def test_a_failed_setup_fails_the_run(module, step):
    result, commands, _ = run_service(module, [(step, "boom", 9)])
    assert result["success"] is False and "boom" in result["error"]
    assert agents(commands) == []


@pytest.mark.parametrize("module", SERVICES)
def test_a_failed_agent_fails_the_run(module):
    result, _, _ = run_service(module, [("pi --provider", "boom", 9)])
    assert result["success"] is False and "boom" in result["error"]


def test_failing_tests_are_retried_with_their_output():
    result, commands, _ = run_service(SERVICES[0], [("elif [ -f pytest.ini ]", "AssertionError: 1 != 2", 1)], github=None)
    assert result["success"] is True
    assert len(agents(commands)) == 2 and "AssertionError: 1 != 2" in agents(commands)[1]


def test_tests_that_keep_failing_stop_at_the_retry_limit():
    result, commands, _ = run_service(SERVICES[0], [("elif [ -f pytest.ini ]", "still broken", 9)], github=None)
    assert result["success"] is False and len(agents(commands)) == 3


@pytest.mark.parametrize("module", SERVICES)
def test_a_failed_export_is_reported(module):
    result, _, _ = run_service(module, [("bundle create", "disk full", 9)])
    assert "disk full" in result["publish_error"]
