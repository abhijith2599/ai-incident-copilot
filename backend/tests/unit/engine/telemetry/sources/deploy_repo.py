"""Builds a real deploy repository in a temporary folder."""

import json
import subprocess
from datetime import datetime
from pathlib import Path

IDENTITY = ("-c", "user.name=dev", "-c", "user.email=dev@example.test")
SAFE = ("-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", "-c", "core.autocrlf=false")


class Repo:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir(parents=True)
        self.git("init", "-q")

    def git(self, *args: str) -> str:
        command = ["git", *IDENTITY, *SAFE, *args]
        done = subprocess.run(  # noqa: S603  # fixed commands from this file
            command, cwd=self.path, check=True, capture_output=True, text=True
        )
        return done.stdout.strip()

    def commit(self, content: str, message: str) -> str:
        (self.path / "pricing.py").write_text(content, encoding="utf-8", newline="\n")
        self.git("add", "pricing.py")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def tag(self, name: str, message: str, commit: str) -> None:
        self.git("tag", "-a", f"deploy/{name}", "-m", message, commit)

    def deploy(self, name: str, sha: str, previous: str | None, at: datetime) -> None:
        fields = {"service": "payments", "sha": sha, "previous_sha": previous, "image": "shoplite-payments:1"}
        self.tag(name, json.dumps({**fields, "deployed_at": at.isoformat()}), sha)
