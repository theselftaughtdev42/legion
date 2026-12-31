"""GitHub access, always from the host. VMs never get GitHub credentials."""

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .config import LegionError

SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")
STAGE_PREFIX = "legion:"
REFINING = "legion:refining"
SPECIFIED = "legion:specified"


def command(args: list[str], stdin: str | None = None) -> str:
    try:
        result = subprocess.run(args, input=stdin, capture_output=True, text=True, check=False)
    except FileNotFoundError:
        raise LegionError(f"`{args[0]}` is not installed") from None
    if result.returncode:
        raise LegionError(f"`{' '.join(args[:3])}` failed: {result.stderr.strip()}")
    return result.stdout


def parse_slug(text: str) -> str:
    slug = re.sub(r"^(https://github\.com/|git@github\.com:)", "", text.strip())
    slug = slug.rstrip("/").removesuffix(".git")
    if not SLUG.fullmatch(slug) or slug.split("/")[1] in (".", ".."):
        raise LegionError(f"{text!r} is not a GitHub repo like owner/name")
    return slug


@dataclass
class Issue:
    number: int
    title: str
    body: str
    comments: list[tuple[str, str]]
    labels: list[str]


class GitHub:
    def issue(self, slug: str, number: int) -> Issue:
        fields = "number,title,body,comments,labels"
        data = json.loads(
            command(["gh", "issue", "view", str(number), "--repo", slug, "--json", fields])
        )
        return Issue(
            number=data["number"],
            title=data["title"],
            body=data["body"],
            comments=[((c["author"] or {}).get("login", "ghost"), c["body"]) for c in data["comments"]],
            labels=[label["name"] for label in data["labels"]],
        )

    def create_issue(self, slug: str, title: str, body: str) -> int:
        url = command(
            ["gh", "issue", "create", "--repo", slug, f"--title={title}", "--body-file", "-"],
            stdin=body,
        )
        return int(url.strip().rsplit("/", 1)[1])

    def edit_issue(self, slug: str, number: int, title: str, body: str) -> None:
        command(
            ["gh", "issue", "edit", str(number), "--repo", slug, f"--title={title}", "--body-file", "-"],
            stdin=body,
        )

    def set_stage(self, slug: str, number: int, stage: str | None) -> None:
        """Give an issue exactly one `legion:` label, or none."""
        old = [
            label
            for label in self.issue(slug, number).labels
            if label.startswith(STAGE_PREFIX) and label != stage
        ]
        args = [f"--remove-label={label}" for label in old]
        if stage:
            command(["gh", "label", "create", stage, "--repo", slug, "--force", "--color", "5319e7"])
            args.append(f"--add-label={stage}")
        if args:
            command(["gh", "issue", "edit", str(number), "--repo", slug, *args])


class Mirrors:
    """Bare clones on the host, which VMs mount read-only and clone from."""

    def __init__(self, home: Path):
        self.root = home / "mirrors"

    def path(self, slug: str) -> Path:
        return self.root / f"{slug}.git"

    def sync(self, slug: str) -> Path:
        path = self.path(slug)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            command(["gh", "repo", "clone", slug, str(path), "--", "--bare"])
        refresh(path)
        return path


def refresh(path: Path) -> None:
    """Bring a bare clone's branches, tags and default branch up to date."""
    # Added after the user's own helpers, so https remotes work from gh's login.
    git = ["git", "-C", str(path), "-c", "credential.helper=!gh auth git-credential"]
    command(
        [*git, "fetch", "--quiet", "--prune", "origin", "+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*"]
    )
    head = re.search(r"^ref: (\S+)\tHEAD$", command([*git, "ls-remote", "--symref", "origin", "HEAD"]), re.M)
    if head:
        command([*git, "symbolic-ref", "HEAD", head[1]])
