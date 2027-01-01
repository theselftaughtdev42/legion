import argparse
import asyncio
import getpass
import os
import signal
import sys

from .agent import DEFAULT_IMAGE
from .config import LegionError, home, load_token, save_token
from .doctor import doctor
from .github import GitHub, Mirrors, parse_slug
from .refine import Refinery
from .store import Repo, Store
from .vm import Microsandbox


class Terminal:
    def show(self, text: str) -> None:
        print(text, flush=True)

    def choose(self, question: str, options: dict[str, str]) -> str:
        print(question)
        for key, meaning in options.items():
            print(f"  {key}) {meaning}")
        # asyncio's own handler would swallow the first Ctrl-C at a prompt.
        previous = signal.signal(signal.SIGINT, signal.default_int_handler)
        try:
            while True:
                answer = input("> ").strip().lower()
                if answer in options:
                    return answer
        finally:
            signal.signal(signal.SIGINT, previous)


def read_idea(words: list[str], has_issue: bool) -> str:
    """The idea from arguments, a pipe, or typed in."""
    if words and words != ["-"]:
        return " ".join(words)
    if sys.stdin.isatty():
        if has_issue and not words:
            return ""
        print("Describe the idea, then press Ctrl-D on an empty line:")
        return sys.stdin.read()
    if has_issue and not words:
        return ""
    return sys.stdin.read()


def use_terminal() -> None:
    """Refining is interactive, so take the terminal back if stdin was a pipe."""
    if not sys.stdin.isatty():
        try:
            os.dup2(os.open("/dev/tty", os.O_RDWR), 0)
        except OSError:
            raise LegionError("Refining needs a terminal") from None
        sys.stdin = open(0, closefd=False)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="legion", description="Develop software with agents in microVMs.")
    commands = root.add_subparsers(dest="command", required=True)

    commands.add_parser("auth", help="save the token from `claude setup-token`")
    commands.add_parser("doctor", help="check login, isolation and resume with a real VM")

    repo = commands.add_parser("repo", help="manage registered repos").add_subparsers(
        dest="repo_command", required=True
    )
    add = repo.add_parser("add", help="register a GitHub repo")
    add.add_argument("slug", metavar="owner/name")
    add.add_argument("--name", help="short name (default: the repo's name)")
    add.add_argument("--image", default=DEFAULT_IMAGE, help="glibc-based image with git (default: %(default)s)")
    add.add_argument("--allow-host", action="append", default=[], help="extra host VMs may reach over HTTPS")
    repo.add_parser("list", help="list registered repos")

    refine = commands.add_parser("refine", help="refine an idea into a spec")
    refine.add_argument("idea", nargs="*", help="the idea; omit it or use - to read stdin")
    refine.add_argument("--repo", help="registered repo (default: the only one)")
    refine.add_argument("--issue", type=int, help="start from a GitHub issue")

    commands.add_parser("inbox", help="list runs waiting for you")
    resume = commands.add_parser("resume", help="continue a parked run")
    resume.add_argument("run", type=int)
    return root


def dispatch(args: argparse.Namespace) -> int:
    if args.command == "auth":
        token = getpass.getpass("Token from `claude setup-token`: ").strip()
        if not token:
            raise LegionError("No token given")
        save_token(token)
        return 0
    if args.command == "doctor":
        return 0 if asyncio.run(doctor(Microsandbox(), home(), load_token())) else 1

    store = Store(home())
    mirrors = Mirrors(home())
    if args.command == "repo" and args.repo_command == "add":
        slug = parse_slug(args.slug)
        repo = Repo(args.name or slug.split("/")[1], slug, args.image, args.allow_host)
        mirrors.sync(slug)
        store.add_repo(repo)
        print(f"Registered {repo.name}")
    elif args.command == "repo":
        for repo in store.repos():
            print(f"{repo.name}\t{repo.slug}\t{repo.image}")
    elif args.command == "inbox":
        for run in store.waiting():
            source = f"#{run.issue}" if run.issue else "idea"
            summary = run.issue_title or run.idea.splitlines()[0]
            print(f"{run.id}\t{run.status}\t{run.repo}\t{source}\t{summary[:60]}")
    else:
        refinery = Refinery(store, GitHub(), mirrors, Microsandbox(), Terminal(), load_token())
        if args.command == "refine":
            repo = store.repo(args.repo)
            idea = read_idea(args.idea, has_issue=args.issue is not None)
            use_terminal()
            asyncio.run(refinery.start(repo, idea, args.issue))
        else:
            use_terminal()
            asyncio.run(refinery.resume(store.run(args.run)))
    return 0


def main() -> None:
    try:
        sys.exit(dispatch(parser().parse_args()))
    except LegionError as error:
        sys.exit(f"legion: {error}")
    except (KeyboardInterrupt, EOFError):
        sys.exit(130)
