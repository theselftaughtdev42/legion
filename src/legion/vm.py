"""The microVM boundary. Everything microsandbox-specific lives in this file."""

from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .config import TOKEN_VAR, LegionError

CLAUDE_API = "api.anthropic.com"
STOP_TIMEOUT = 30


@dataclass
class VmSpec:
    name: str
    image: str
    # Hosts reachable over HTTPS. None means the public internet.
    allow_hosts: list[str] | None = field(default_factory=list)
    # Guest path -> (host path, read-only)
    mounts: dict[str, tuple[Path, bool]] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    # Never enters the VM: the guest sees a placeholder, which is swapped for
    # the real token only in the Authorization header of requests to CLAUDE_API.
    claude_token: str | None = field(default=None, repr=False)
    memory_mib: int = 4096
    cpus: int = 2


@dataclass
class Result:
    exit_code: int
    stdout: str
    stderr: str


class Vm(Protocol):
    async def exec(self, args: list[str], cwd: str | None = None) -> Result: ...
    async def attach(self, args: list[str], cwd: str | None = None) -> int: ...
    async def write(self, path: str, text: str) -> None: ...
    async def stop(self) -> None: ...


class VmProvider(Protocol):
    async def open(self, spec: VmSpec) -> Vm:
        """Start the VM with this name, creating it if it doesn't exist."""

    async def remove(self, name: str) -> None:
        """Delete a stopped VM and its disk, if it exists."""


async def check(vm: Vm, args: list[str], cwd: str | None = None) -> str:
    result = await vm.exec(args, cwd)
    if result.exit_code:
        detail = (result.stderr or result.stdout).strip()[-2000:]
        raise LegionError(f"`{args[0]}` failed in the VM: {detail}")
    return result.stdout


@contextmanager
def _errors(doing: str):
    from microsandbox import MicrosandboxError

    try:
        yield
    except MicrosandboxError as error:
        raise LegionError(f"{doing}: {error}") from error


class MicrosandboxVm:
    def __init__(self, sandbox):
        self.sandbox = sandbox

    async def exec(self, args: list[str], cwd: str | None = None) -> Result:
        with _errors(f"Couldn't run `{args[0]}` in the VM"):
            out = await self.sandbox.exec(args[0], args[1:], cwd=cwd)
        return Result(
            out.exit_code,
            out.stdout_bytes.decode(errors="replace"),
            out.stderr_bytes.decode(errors="replace"),
        )

    async def attach(self, args: list[str], cwd: str | None = None) -> int:
        with _errors(f"Couldn't attach to `{args[0]}` in the VM"):
            return await self.sandbox.attach(args[0], args[1:], cwd=cwd)

    async def write(self, path: str, text: str) -> None:
        with _errors(f"Couldn't write {path} in the VM"):
            await self.sandbox.fs.write(path, text.encode())

    async def stop(self) -> None:
        from microsandbox import SandboxNotRunningError, StopTimeoutError

        with _errors("Couldn't stop the VM"):
            try:
                await self.sandbox.stop(timeout=STOP_TIMEOUT)
            except StopTimeoutError:
                await self.sandbox.kill()
            except SandboxNotRunningError:
                pass


def create_options(spec: VmSpec) -> dict:
    """Translate a VmSpec into keyword arguments for Sandbox.create."""
    from microsandbox import (
        Action,
        Destination,
        Network,
        NetworkPolicy,
        NetworkProfile,
        Protocol,
        Rule,
        Secret,
        SecretSubstitution,
        SecurityProfile,
        Volume,
    )

    if spec.allow_hosts is None:
        network = Network.from_profiles(NetworkProfile.PUBLIC)
    else:
        allowed = [
            Rule.allow(destination=Destination.domain(host), protocol=Protocol.TCP, port=443)
            for host in spec.allow_hosts
        ]
        policy = NetworkPolicy(
            default_egress=Action.DENY,
            default_ingress=Action.DENY,
            rules=(*Rule.allow_dns(), *allowed),
        )
        network = Network(policy=policy)

    secrets = []
    if spec.claude_token:
        secrets.append(
            Secret.env(
                TOKEN_VAR,
                value=spec.claude_token,
                allow=[CLAUDE_API],
                placeholder="sk-ant-oat01-legion-placeholder-not-a-real-token",
                substitution=SecretSubstitution(header_fields=("authorization",)),
            )
        )
    return {
        "image": spec.image,
        "memory": spec.memory_mib,
        "cpus": spec.cpus,
        "env": spec.env,
        "labels": {"app": "legion"},
        "volumes": {
            guest: Volume.bind(str(host), readonly=readonly)
            for guest, (host, readonly) in spec.mounts.items()
        },
        "network": network,
        # Hostname rules only match HTTPS that microsandbox can inspect.
        "intercept_tls": spec.allow_hosts is not None,
        "security": SecurityProfile.RESTRICTED,
        "secrets": secrets,
    }


class Microsandbox:
    async def open(self, spec: VmSpec) -> Vm:
        from microsandbox import ModificationPolicy, Sandbox, SandboxNotFoundError

        with _errors(f"Couldn't start VM {spec.name}"):
            try:
                sandbox = await Sandbox.get(spec.name)
            except SandboxNotFoundError:
                sandbox = await Sandbox.create(spec.name, **create_options(spec))
            else:
                if spec.claude_token:
                    # The VM keeps the token it was created with, which may
                    # have been replaced while it was parked.
                    await sandbox.modify(
                        secrets={TOKEN_VAR: {"value": spec.claude_token}},
                        policy=ModificationPolicy.NEXT_START,
                    )
                await sandbox.ensure_running()
        return MicrosandboxVm(sandbox)

    async def remove(self, name: str) -> None:
        from microsandbox import Sandbox, SandboxNotFoundError

        with _errors(f"Couldn't remove VM {name}"):
            try:
                await Sandbox.remove(name)
            except SandboxNotFoundError:
                pass
