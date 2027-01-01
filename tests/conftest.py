import json
from pathlib import Path

import pytest

from legion.github import Issue
from legion.refine import Refinery
from legion.store import Repo, Store
from legion.vm import Result

SPEC = {
    "title": "Tag runs",
    "problem": "Runs are hard to find.",
    "behaviours": [{"id": "B1", "statement": "A run can be tagged.", "examples": ["`tag 1 x` -> tagged"]}],
    "out_of_scope": [],
    "decisions": [{"choice": "Free text", "rejected": ["Fixed list"], "why": "Simpler"}],
    "open_questions": [],
    "notes": [],
}


class FakeVm:
    """A VM whose disk outlives a stop, and whose Claude returns queued specs."""

    def __init__(self, provider):
        self.provider = provider
        self.files = {}
        self.conversations = set()
        self.cloned = False
        self.running = True
        self.talks = []

    async def exec(self, args, cwd=None):
        assert self.running
        if args[0] == "find":
            found = args[-1].removesuffix(".jsonl") in self.conversations
            return Result(0, args[-1] if found else "", "")
        if args[:2] == ["test", "-d"]:
            return Result(0 if self.cloned else 1, "", "")
        if args[:2] == ["test", "-e"]:
            return Result(0 if args[2] in self.files else 1, "", "")
        if args[:2] == ["git", "clone"]:
            self.cloned = True
        if "--print" in args:
            return self.provider.replies.pop(0)
        return Result(0, "", "")

    async def attach(self, args, cwd=None):
        assert self.running
        self.talks.append(args)
        flag = "--resume" if "--resume" in args else "--session-id"
        self.conversations.add(args[args.index(flag) + 1])
        return 0

    async def write(self, path, text):
        self.files[path] = text

    async def stop(self):
        self.running = False


class FakeVms:
    def __init__(self):
        self.vms = {}
        self.specs = []
        self.removed = []
        self.replies = []

    async def open(self, spec):
        self.specs.append(spec)
        vm = self.vms.setdefault(spec.name, FakeVm(self))
        vm.running = True
        return vm

    async def remove(self, name):
        assert not self.vms[name].running
        del self.vms[name]
        self.removed.append(name)

    def reply(self, **changes):
        message = {"subtype": "success", "is_error": False, "structured_output": SPEC | changes}
        self.replies.append(Result(0, json.dumps(message), ""))


class FakeGitHub:
    def __init__(self):
        self.issues = {}
        self.fail_labels = False

    def issue(self, slug, number):
        return self.issues[number]

    def create_issue(self, slug, title, body):
        number = max(self.issues, default=0) + 1
        self.issues[number] = Issue(number, title, body, [], [])
        return number

    def edit_issue(self, slug, number, title, body):
        self.issues[number].title = title
        self.issues[number].body = body

    def set_stage(self, slug, number, stage):
        if self.fail_labels:
            from legion.config import LegionError

            raise LegionError("labels are down")
        self.issues[number].labels = [stage] if stage else []


class FakeMirrors:
    def sync(self, slug):
        return Path("/mirrors") / slug


class FakeUi:
    def __init__(self):
        self.answers = []
        self.shown = []
        self.offered = []

    def show(self, text):
        self.shown.append(text)

    def choose(self, question, options):
        self.offered.append(options)
        answer = self.answers.pop(0)
        assert answer in options
        return answer


@pytest.fixture
def world(tmp_path):
    class World:
        store = Store(tmp_path)
        github = FakeGitHub()
        vms = FakeVms()
        ui = FakeUi()
        repo = Repo("demo", "me/demo", "node:22-bookworm", ["pypi.org"])

    world = World()
    world.store.add_repo(world.repo)
    world.refinery = Refinery(world.store, world.github, FakeMirrors(), world.vms, world.ui, "real-token")
    return world
