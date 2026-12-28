# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Signs in to GitHub as a GitHub App: tokens that last an hour, work for one
repository only and are renewed as needed (design D7 of
openspec/changes/add-discord-factory-loop)."""
import base64
import json
import threading
import time
from datetime import datetime
from typing import Callable, Optional

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from llms.github_service import GitHubApiError, GitHubService

PERMISSIONS = {"contents": "write", "issues": "write", "pull_requests": "write"}
RENEW_SECONDS = 10 * 60


class GitHubAppError(RuntimeError):
    """Sign-in failed. The message says what to fix, without the key or a token."""


class GitHubApp:
    def __init__(
        self,
        app_id: str,
        private_key_path: str,
        repo: str,
        github: Optional[GitHubService] = None,
        clock: Callable[[], float] = time.time,
    ):
        self._app_id = str(app_id)
        self._key = _load_key(private_key_path)
        self._owner, self._name = GitHubService.parse_repo_url(repo)
        self._github = github or GitHubService()
        self._clock = clock
        self._lock = threading.Lock()
        self._installation_id: Optional[int] = None
        self._token = ""
        self._expires_at = 0.0

    @property
    def repo(self) -> str:
        return f"{self._owner}/{self._name}"

    def token(self) -> str:
        """A token for the repository that stays valid for at least ten minutes."""
        with self._lock:
            if self._expires_at - self._clock() < RENEW_SECONDS:
                self._renew()
            return self._token

    def _renew(self) -> None:
        known = self._installation_id is not None
        try:
            answer = self._request_token()
        except GitHubApiError as error:
            if not (known and error.status == 404):
                raise self._explained(error) from None
            # The App was removed and installed again: it has a new installation.
            self._installation_id = None
            try:
                answer = self._request_token()
            except GitHubApiError as second:
                raise self._explained(second) from None
        self._token = answer["token"]
        self._expires_at = datetime.fromisoformat(answer["expires_at"]).timestamp()

    def _request_token(self) -> dict:
        if self._installation_id is None:
            found = self._github._make_request(f"/repos/{self.repo}/installation", token=self._jwt())
            self._installation_id = found["id"]
        return self._github._make_request(
            f"/app/installations/{self._installation_id}/access_tokens",
            token=self._jwt(),
            method="POST",
            payload={"repositories": [self._name], "permissions": PERMISSIONS},
        )

    def _jwt(self) -> str:
        now = int(self._clock())
        # GitHub allows ten minutes; starting a minute ago allows for clock drift.
        claims = {"iat": now - 60, "exp": now + 9 * 60, "iss": self._app_id}
        content = f"{_encoded({'alg': 'RS256', 'typ': 'JWT'})}.{_encoded(claims)}"
        signature = self._key.sign(content.encode(), padding.PKCS1v15(), hashes.SHA256())
        return f"{content}.{_base64(signature)}"

    def _explained(self, error: GitHubApiError) -> GitHubAppError:
        if error.status == 401:
            return GitHubAppError(
                "GitHub rejected the App sign-in: check that GITHUB_APP_ID and the private key belong "
                "to the same App, and that this computer's clock is right"
            )
        if error.status == 404:
            return GitHubAppError(f"The GitHub App is not installed on {self.repo}")
        if error.status in (403, 422):
            return GitHubAppError(
                f"The GitHub App may not work on {self.repo}: it needs read and write access to contents, "
                f"issues and pull requests, and must not be suspended ({error})"
            )
        return GitHubAppError(f"Could not sign in to GitHub: {error}")


def _load_key(path: str) -> rsa.RSAPrivateKey:
    try:
        with open(path, "rb") as file:
            key = serialization.load_pem_private_key(file.read(), password=None)
    except (OSError, ValueError, TypeError):
        key = None
    if not isinstance(key, rsa.RSAPrivateKey):
        raise GitHubAppError("GITHUB_APP_PRIVATE_KEY_PATH does not name a GitHub App private key (a .pem file)")
    return key


def _encoded(content: dict) -> str:
    return _base64(json.dumps(content, separators=(",", ":")).encode())


def _base64(content: bytes) -> str:
    return base64.urlsafe_b64encode(content).rstrip(b"=").decode()
