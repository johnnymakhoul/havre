# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple
from logger import HaivenLogger

ISSUES_PER_PAGE = 100


class GitHubApiError(ValueError):
    """GitHub answered with an error, or (status None) could not be reached."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


class GitHubService:
    """Service to interact with GitHub REST API for repository verification and PR creation."""

    BASE_API_URL = "https://api.github.com"

    @staticmethod
    def parse_repo_url(repo_url: str) -> Tuple[str, str]:
        """Extract owner and repo name from various GitHub URL formats.
        
        Examples:
            - https://github.com/octocat/Hello-World
            - https://github.com/octocat/Hello-World.git
            - git@github.com:octocat/Hello-World.git
            - octocat/Hello-World
        """
        clean_url = repo_url.strip()
        if clean_url.endswith(".git"):
            clean_url = clean_url[:-4]

        # Match github.com/owner/repo or github.com:owner/repo
        match = re.search(r"github\.com[/:]([\w.-]+)/([\w.-]+)", clean_url)
        if match:
            return match.group(1), match.group(2)

        # Match plain owner/repo
        match_simple = re.match(r"^([\w.-]+)/([\w.-]+)$", clean_url)
        if match_simple:
            return match_simple.group(1), match_simple.group(2)

        raise ValueError(
            f"Invalid GitHub repository URL: '{repo_url}'. Expected format 'https://github.com/owner/repo' or 'owner/repo'."
        )

    def _make_request(
        self,
        endpoint: str,
        token: Optional[str] = None,
        method: str = "GET",
        payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Make an authenticated HTTP request to GitHub REST API."""
        url = f"{self.BASE_API_URL}{endpoint}"
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "Haiven-Agent/1.0",
        }
        if token:
            headers["Authorization"] = f"Bearer {token.strip()}"

        data_bytes = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data_bytes = json.dumps(payload).encode("utf-8")

        req = urllib.request.Request(
            url=url, data=data_bytes, headers=headers, method=method
        )

        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                resp_body = resp.read().decode("utf-8")
                return json.loads(resp_body) if resp_body else {}
        except urllib.error.HTTPError as e:
            error_msg = f"GitHub API error ({e.code})"
            try:
                body = e.read().decode("utf-8")
                details = json.loads(body)
                if "message" in details:
                    error_msg = f"{error_msg}: {details['message']}"
            except Exception:
                pass
            HaivenLogger.get().error(f"GitHub API HTTP error: {error_msg}")
            raise GitHubApiError(error_msg, e.code) from e
        except Exception as e:
            HaivenLogger.get().error(f"GitHub API connection error: {str(e)}")
            raise GitHubApiError(f"Could not connect to GitHub API: {str(e)}") from e

    def verify_connection(self, repo_url: str, token: str) -> Dict[str, Any]:
        """Verify token and repository access.
        
        Returns repo metadata, default branch, and permissions.
        """
        owner, repo = self.parse_repo_url(repo_url)
        HaivenLogger.get().info(f"Verifying GitHub repository access for {owner}/{repo}")

        repo_data = self._make_request(f"/repos/{owner}/{repo}", token=token)

        permissions = repo_data.get("permissions", {})
        has_push = permissions.get("push", False)
        default_branch = repo_data.get("default_branch", "main")
        is_private = repo_data.get("private", False)

        return {
            "valid": True,
            "owner": owner,
            "repo": repo,
            "full_name": repo_data.get("full_name", f"{owner}/{repo}"),
            "default_branch": default_branch,
            "is_private": is_private,
            "can_push": has_push,
            "html_url": repo_data.get("html_url", f"https://github.com/{owner}/{repo}"),
        }

    def create_issue(
        self,
        repo_url: str,
        token: str,
        title: str,
        body: Optional[str] = None,
        labels: Optional[list] = None,
    ) -> Dict[str, Any]:
        """Create an Issue on GitHub."""
        owner, repo = self.parse_repo_url(repo_url)

        payload: Dict[str, Any] = {
            "title": title,
            "body": body or "### WBS Task Implementation Baseline\n\nGenerated by Havre Agent (<agent@havre.local>).",
        }
        if labels:
            payload["labels"] = labels

        # Not the title: it can come from a private chat.
        HaivenLogger.get().info(f"Creating GitHub Issue on {owner}/{repo}")
        issue_data = self._make_request(
            f"/repos/{owner}/{repo}/issues",
            token=token,
            method="POST",
            payload=payload,
        )

        return {
            "id": issue_data.get("id"),
            "number": issue_data.get("number"),
            "html_url": issue_data.get("html_url"),
            "title": issue_data.get("title"),
            "state": issue_data.get("state"),
        }

    def get_issue(self, repo_url: str, token: str, number: int) -> Dict[str, Any]:
        """One issue as it is on GitHub now."""
        owner, repo = self.parse_repo_url(repo_url)
        issue = self._make_request(f"/repos/{owner}/{repo}/issues/{int(number)}", token=token)
        if "pull_request" in issue:
            raise ValueError(f"#{number} in {owner}/{repo} is a pull request, not an issue")
        return self._issue(issue)

    def list_issues(
        self,
        repo_url: str,
        token: str,
        state: str = "open",
        sort: str = "created",
        since: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Issues without pull requests, newest first by sort (created or updated);
        since (ISO 8601, UTC) keeps those updated after it. Reads every page unless
        limit is reached; a page that fails raises, so a list is never cut short."""
        owner, repo = self.parse_repo_url(repo_url)
        query = {"state": state, "sort": sort, "direction": "desc", "per_page": ISSUES_PER_PAGE}
        if since:
            query["since"] = since
        # By number: an issue created while reading moves others to the next page.
        found: Dict[int, Dict[str, Any]] = {}
        page = 1
        while True:
            items = self._make_request(
                f"/repos/{owner}/{repo}/issues?{urllib.parse.urlencode({**query, 'page': page})}", token=token
            )
            for item in items:
                if "pull_request" not in item:
                    found.setdefault(item["number"], self._issue(item))
            if len(items) < ISSUES_PER_PAGE or (limit is not None and len(found) >= limit):
                return list(found.values())[:limit]
            page += 1

    def close_issue(self, repo_url: str, token: str, number: int, reason: str = "not_planned") -> Dict[str, Any]:
        """Close an issue as not_planned or completed."""
        owner, repo = self.parse_repo_url(repo_url)
        return self._issue(
            self._make_request(
                f"/repos/{owner}/{repo}/issues/{int(number)}",
                token=token,
                method="PATCH",
                payload={"state": "closed", "state_reason": reason},
            )
        )

    def is_public(self, repo_url: str, token: str) -> bool:
        """Whether anyone can read the repository; also True if GitHub does not say."""
        owner, repo = self.parse_repo_url(repo_url)
        return self._make_request(f"/repos/{owner}/{repo}", token=token).get("private") is not True

    @staticmethod
    def _issue(issue: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "number": issue["number"],
            "html_url": issue.get("html_url"),
            "title": issue.get("title") or "",
            "body": issue.get("body") or "",
            "state": issue.get("state"),
            "created_by_app": (issue.get("performed_via_github_app") or {}).get("id"),
        }

    def find_pull_request(self, repo_url: str, token: str, head_branch: str) -> Optional[Dict[str, Any]]:
        """The open Pull Request whose head is exactly this branch of the repo, or None."""
        owner, repo = self.parse_repo_url(repo_url)
        head = urllib.parse.quote(f"{owner}:{head_branch}", safe="")
        pulls = self._make_request(f"/repos/{owner}/{repo}/pulls?state=open&head={head}", token=token)
        for pr in pulls or []:
            if (pr.get("head") or {}).get("ref") == head_branch:
                return {
                    "id": pr.get("id"),
                    "number": pr.get("number"),
                    "html_url": pr.get("html_url"),
                    "title": pr.get("title"),
                    "state": pr.get("state"),
                    "draft": pr.get("draft", True),
                    "head": head_branch,
                    "base": (pr.get("base") or {}).get("ref"),
                }
        return None

    def create_draft_pr(
        self,
        repo_url: str,
        token: str,
        head_branch: str,
        base_branch: Optional[str] = None,
        title: Optional[str] = None,
        body: Optional[str] = None,
        draft: bool = True,
    ) -> Dict[str, Any]:
        """Create a Pull Request (Draft by default) on GitHub."""
        owner, repo = self.parse_repo_url(repo_url)

        if not base_branch:
            # Query repository default branch
            repo_info = self._make_request(f"/repos/{owner}/{repo}", token=token)
            base_branch = repo_info.get("default_branch", "main")

        pr_title = title or f"Haiven Agent: {head_branch}"
        pr_body = (
            body
            or "### Haiven Agent Automated Implementation\n\nGenerated by Havre Agent (<agent@havre.local>)."
        )

        payload = {
            "title": pr_title,
            "body": pr_body,
            "head": head_branch,
            "base": base_branch,
            "draft": draft,
        }

        HaivenLogger.get().info(
            f"Creating Draft PR on {owner}/{repo}: {head_branch} -> {base_branch}"
        )
        pr_data = self._make_request(
            f"/repos/{owner}/{repo}/pulls",
            token=token,
            method="POST",
            payload=payload,
        )

        return {
            "id": pr_data.get("id"),
            "number": pr_data.get("number"),
            "html_url": pr_data.get("html_url"),
            "title": pr_data.get("title"),
            "state": pr_data.get("state"),
            "draft": pr_data.get("draft", True),
            "head": head_branch,
            "base": base_branch,
        }

