"""Refinement: turn an idea into an approved spec on a GitHub issue."""

import json
import uuid
from typing import Protocol

from pydantic import ValidationError

from .agent import INPUT, WORK, Claude, agent_vm, install_claude, skip_onboarding
from .config import LegionError
from .github import REFINING, SPECIFIED, GitHub, Issue, Mirrors
from .spec import Spec, clean, with_original
from .store import Repo, Run, Status, Store, body_hash
from .vm import Vm, VmProvider, check

OPENING = f"Read {INPUT}/idea.md, look at the relevant parts of the repository, and start refining the idea with me."

DRAFT = """Write up what we agreed as a spec, using only what we discussed or what the repository shows.

- behaviours: observable statements with IDs B1, B2 and so on, each with at least one concrete example. Cover failures. If you drafted this spec before, keep the IDs of behaviours that remain.
- decisions: what was chosen, what was rejected, and why.
- open_questions: anything unsettled. Set deferred to true only if the user explicitly chose to leave it for later.
- notes: implementation hints, which are non-binding.

Do not invent answers to fill gaps: a gap is an open question."""


class Ui(Protocol):
    def show(self, text: str) -> None: ...
    def choose(self, question: str, options: dict[str, str]) -> str:
        """Ask the user to pick an option and return its key."""


def idea_from_issue(issue: Issue) -> str:
    parts = [f"# GitHub issue #{issue.number}: {issue.title}", issue.body]
    parts += [f"## Comment by {author}\n\n{body}" for author, body in issue.comments]
    return clean("\n\n".join(parts))


class Refinery:
    def __init__(
        self,
        store: Store,
        github: GitHub,
        mirrors: Mirrors,
        vms: VmProvider,
        ui: Ui,
        token: str,
    ):
        self.store = store
        self.github = github
        self.mirrors = mirrors
        self.vms = vms
        self.ui = ui
        self.token = token
        self.vm: Vm | None = None

    async def start(self, repo: Repo, text: str = "", issue_number: int | None = None) -> Run:
        issue = self.github.issue(repo.slug, issue_number) if issue_number else None
        idea = "\n\n".join(filter(None, [issue and idea_from_issue(issue), text.strip()]))
        if not idea:
            raise LegionError("There's no idea to refine")
        run = self.store.create_run(
            repo=repo.name,
            idea=idea,
            issue=issue and issue.number,
            issue_title=issue and issue.title,
            issue_body=issue and issue.body,
            status=Status.REFINING,
            vm=f"legion-refine-{uuid.uuid4().hex[:12]}",
            session_id=str(uuid.uuid4()),
        )
        if issue:
            self.github.set_stage(repo.slug, issue.number, REFINING)
        await self.resume(run)
        return run

    async def resume(self, run: Run) -> None:
        """Drive a run until it is finished or parked."""
        with self.store.lock(run):
            run = self.store.run(run.id)  # it may have moved on before we got the lock
            if run.status not in (Status.REFINING, Status.REVIEW):
                raise LegionError(f"Run {run.id} is already {run.status}")
            try:
                await self._drive(run)
            finally:
                await self._stop()
                if run.status in (Status.REFINING, Status.REVIEW):
                    self.ui.show(f"Run {run.id} is parked. Continue with `legion resume {run.id}`.")

    async def _drive(self, run: Run) -> None:
        repo = self.store.repo(run.repo)
        while True:
            if run.status == Status.REFINING:
                claude = await self._claude(run, repo)
                await claude.talk(OPENING)
                if not await claude.started():
                    raise LegionError("Claude exited before the conversation started")
                next_step = self.ui.choose(
                    "Draft the spec now?",
                    {"d": "draft the spec", "k": "keep refining", "p": "park for later"},
                )
                if next_step == "p":
                    return
                if next_step == "k":
                    continue
                self.ui.show("Drafting the spec...")
                spec = await draft(claude)
                self.store.update(run, spec=spec.model_dump_json(), status=Status.REVIEW)

            spec = Spec.model_validate_json(run.spec)
            decision = self._gate(spec)
            if decision == "a":
                if self._publish(run, repo, spec):
                    await self._finish(run)
                return
            if decision == "k":
                self.store.update(run, status=Status.REFINING)
            elif decision == "x":
                if run.issue:
                    self.github.set_stage(repo.slug, run.issue, None)
                self.store.update(run, status=Status.DISCARDED)
                await self._finish(run)
                return
            else:
                return

    def _gate(self, spec: Spec) -> str:
        self.ui.show(f"\n# {spec.title}\n\n{spec.to_markdown()}\n")
        options = {"a": "approve", "k": "keep refining", "p": "park for later", "x": "discard"}
        problems = spec.problems()
        if problems:
            del options["a"]
            self.ui.show("This can't be approved yet:\n" + "\n".join(f"- {p}" for p in problems))
        return self.ui.choose("What next?", options)

    def _publish(self, run: Run, repo: Repo, spec: Spec) -> bool:
        """Put the spec on GitHub. Returns False if the user backs out."""
        body = spec.to_markdown()
        if run.issue_body is not None:
            current = self.github.issue(repo.slug, run.issue)
            title, original = run.issue_title, run.issue_body
            published = with_original(body, title, original)
            # Equal to `published` means an earlier attempt got this far.
            changed = body_hash(current.body) not in (body_hash(original), body_hash(published))
            if changed:
                answer = self.ui.choose(
                    f"Issue #{run.issue} was edited on GitHub while you refined it.",
                    {"o": "overwrite, keeping the newer text as the original", "p": "park for later"},
                )
                if answer == "p":
                    return False
                title, original = current.title, current.body
                published = with_original(body, title, original)
                self.store.update(run, issue_title=title, issue_body=original)
            body = published
        if run.issue is None:
            # Saved before anything else can fail, so a retry edits this issue
            # instead of creating a second one.
            self.store.update(run, issue=self.github.create_issue(repo.slug, spec.title, body))
        else:
            self.github.edit_issue(repo.slug, run.issue, spec.title, body)
        self.github.set_stage(repo.slug, run.issue, SPECIFIED)
        self.store.approve(repo.name, run.issue, body)
        self.store.update(run, status=Status.PUBLISHED)
        self.ui.show(f"Published: https://github.com/{repo.slug}/issues/{run.issue}")
        return True

    async def _claude(self, run: Run, repo: Repo) -> Claude:
        """Open the run's VM, making sure the repo and idea are in it."""
        if self.vm is None:
            mirror = self.mirrors.sync(repo.slug)
            claude_dir = await install_claude(self.vms, self.store.home)
            vm_spec = agent_vm(run.vm, repo.image, claude_dir, self.token, repo.allow_hosts)
            vm_spec.mounts["/mirror"] = (mirror, True)
            self.ui.show("Starting the VM...")
            self.vm = await self.vms.open(vm_spec)
            await prepare(self.vm, run.idea)
        return Claude(self.vm, run.session_id)

    async def _stop(self) -> None:
        if self.vm:
            vm, self.vm = self.vm, None
            await vm.stop()

    async def _finish(self, run: Run) -> None:
        await self._stop()
        await self.vms.remove(run.vm)


async def prepare(vm: Vm, idea: str) -> None:
    """Set up a VM for refinement. Safe to repeat."""
    await skip_onboarding(vm)
    await vm.write(f"{INPUT}/idea.md", idea)
    if (await vm.exec(["test", "-d", f"{WORK}/.git"])).exit_code:
        # The mirror belongs to the host user, which git would otherwise refuse.
        await check(vm, ["git", "config", "--global", "--replace-all", "safe.directory", "*"])
        await check(vm, ["git", "clone", "--quiet", "/mirror", WORK])


async def draft(claude: Claude) -> Spec:
    reply = await claude.ask(DRAFT, Spec.model_json_schema())
    try:
        return Spec.model_validate_json(json.dumps(reply.get("structured_output")))
    except ValidationError as error:
        raise LegionError(f"Claude's spec didn't match the schema: {error}") from error
