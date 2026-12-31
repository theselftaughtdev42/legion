"""Check the assumptions Legion rests on, using a real VM."""

import uuid
from pathlib import Path

from .agent import DEFAULT_IMAGE, Claude, agent_vm, install_claude, skip_onboarding
from .config import TOKEN_VAR, LegionError
from .github import command
from .vm import VmProvider

# Exits with 7 if blocked: either no connection, or microsandbox's own 403.
FETCH = """
fetch('https://example.com')
  .then(r => r.json())
  .then(body => body.code === 'network_policy_denied', error => !(error instanceof SyntaxError))
  .then(blocked => process.exit(blocked ? 7 : 0))
"""
SCHEMA = {
    "type": "object",
    "properties": {"word": {"type": "string"}},
    "required": ["word"],
    "additionalProperties": False,
}


def report(ok: bool, name: str) -> bool:
    print(f"{'ok  ' if ok else 'FAIL'}  {name}", flush=True)
    return ok


async def doctor(vms: VmProvider, home: Path, token: str) -> bool:
    command(["git", "--version"])
    command(["gh", "auth", "status"])
    report(True, "git and gh work, and gh is logged in")

    claude_dir = await install_claude(vms, home)
    report(True, "Claude Code is installed for VMs")

    spec = agent_vm(f"legion-doctor-{uuid.uuid4().hex[:8]}", DEFAULT_IMAGE, claude_dir, token, [])
    session = str(uuid.uuid4())
    vm = await vms.open(spec)
    results = []
    try:
        await skip_onboarding(vm)
        seen = (await vm.exec(["printenv", TOKEN_VAR])).stdout.strip()
        results.append(report(bool(seen) and seen != token, "the VM sees a placeholder, not your token"))
        blocked = await vm.exec(["node", "-e", FETCH])
        results.append(report(blocked.exit_code == 7, "the VM can't reach other hosts"))
        try:
            await Claude(vm, session).ask("Remember the word walrus. Reply with OK.")
            results.append(report(True, "Claude logs in with your subscription"))
            await vm.stop()
            vm = await vms.open(spec)
            reply = await Claude(vm, session).ask("Which word did I ask you to remember?", SCHEMA)
            word = (reply.get("structured_output") or {}).get("word", "")
            results.append(report("walrus" in word.lower(), "a conversation survives a VM restart"))
        except LegionError as error:
            results.append(report(False, str(error)))
    finally:
        await vm.stop()
        await vms.remove(spec.name)
    return all(results)
