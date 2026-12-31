"""Running Claude Code inside a VM."""

import json
import shutil
import uuid
from importlib.resources import files
from pathlib import Path

from .config import LegionError
from .vm import CLAUDE_API, Vm, VmProvider, VmSpec, check

CLAUDE_VERSION = "2.1.358"
DEFAULT_IMAGE = "node:22-bookworm"
CLAUDE = "/opt/claude/lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe"
WORK = "/work"
INPUT = "/legion"

# Refinement decides behaviour, so there are no file-editing tools. The VM is
# the security boundary, which is why Bash is allowed without prompts.
TOOLS = "Read,Grep,Glob,Bash,WebSearch,AskUserQuestion"


async def install_claude(vms: VmProvider, home: Path) -> Path:
    """Install Claude Code once, in a throwaway VM, for other VMs to mount read-only.

    That VM needs the internet, so it gets no token and no repo.
    """
    target = home / "claude" / CLAUDE_VERSION
    done = home / "claude" / f"{CLAUDE_VERSION}.installed"
    if done.exists():
        return target
    print(f"Installing Claude Code {CLAUDE_VERSION} for VMs (first run only)...")
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    name = f"legion-install-{uuid.uuid4().hex[:8]}"
    spec = VmSpec(name, DEFAULT_IMAGE, allow_hosts=None, mounts={"/opt/claude": (target, False)})
    vm = await vms.open(spec)
    try:
        package = f"@anthropic-ai/claude-code@{CLAUDE_VERSION}"
        await check(vm, ["npm", "install", "--global", "--prefix", "/opt/claude", package])
        await check(vm, [CLAUDE, "--version"])
    finally:
        await vm.stop()
        await vms.remove(name)
    done.touch()
    return target


def agent_vm(name: str, image: str, claude: Path, token: str, allow_hosts: list[str]) -> VmSpec:
    return VmSpec(
        name=name,
        image=image,
        allow_hosts=[CLAUDE_API, *allow_hosts],
        mounts={"/opt/claude": (claude, True)},
        env={
            "HOME": "/root",
            "DISABLE_AUTOUPDATER": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        },
        claude_token=token,
    )


async def skip_onboarding(vm: Vm) -> None:
    """Answer the first-run questions, which would otherwise block the session."""
    settings = {
        "hasCompletedOnboarding": True,
        "projects": {WORK: {"hasTrustDialogAccepted": True}},
    }
    await check(vm, ["mkdir", "-p", WORK, INPUT])
    exists = await vm.exec(["test", "-e", "/root/.claude.json"])
    if exists.exit_code:
        await vm.write("/root/.claude.json", json.dumps(settings))


class Claude:
    """One Claude Code conversation in one VM."""

    def __init__(self, vm: Vm, session_id: str):
        self.vm = vm
        self.session_id = session_id

    async def started(self) -> bool:
        """Whether the VM's disk holds this conversation."""
        find = ["find", "/root/.claude/projects", "-name", f"{self.session_id}.jsonl"]
        return bool((await self.vm.exec(find)).stdout.strip())

    async def _args(self) -> list[str]:
        session = "--resume" if await self.started() else "--session-id"
        # --tools and --allowedTools take several values, so they must not come
        # last: they would swallow the prompt.
        return [
            CLAUDE,
            "--tools", TOOLS,
            "--allowedTools", TOOLS,
            "--append-system-prompt", files("legion").joinpath("prompts/refine.md").read_text(),
            session, self.session_id,
        ]  # fmt: skip

    async def talk(self, opening: str) -> None:
        """Hand the terminal to Claude until the user exits."""
        args = await self._args()
        if "--resume" not in args:
            args.append(opening)
        await self.vm.attach(args, cwd=WORK)

    async def ask(self, prompt: str, schema: dict | None = None) -> dict:
        """Send one prompt without a terminal and return Claude's result message."""
        args = [*await self._args(), "--print", "--output-format", "json"]
        if schema:
            args += ["--json-schema", json.dumps(schema)]
        result = await self.vm.exec([*args, prompt], cwd=WORK)
        try:
            reply = json.loads(result.stdout)
        except json.JSONDecodeError:
            detail = (result.stderr or result.stdout).strip()[-2000:]
            raise LegionError(f"Claude failed (exit {result.exit_code}): {detail}") from None
        if reply.get("is_error") or reply.get("subtype") != "success":
            raise LegionError(f"Claude failed: {reply.get('result') or reply.get('subtype')}")
        return reply
