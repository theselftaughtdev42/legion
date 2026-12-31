# legion

A software development environment built on agents running in microVMs.

The first stage is **refinement**: talk an idea through with Claude, approve the resulting spec, and Legion publishes it as a GitHub issue.

## Setup

Needs an Apple Silicon Mac (or Linux with KVM), [uv](https://docs.astral.sh/uv/), git, a logged-in [`gh`](https://cli.github.com), and Claude Code with a subscription.

```bash
uv tool install --editable .
claude setup-token            # prints a one-year token
legion auth                   # stores it in ~/.legion, readable only by you
legion doctor                 # checks login, isolation and resume in a real VM
legion repo add owner/name
```

## Refining

```bash
legion refine "let me tag runs"
pbpaste | legion refine --repo name
legion refine --issue 42
```

You talk to Claude Code as usual. Type `/exit` when you're done, and Legion drafts a spec for you to approve, keep refining, park or discard. A spec with unsettled questions can't be approved.

```bash
legion inbox                  # parked runs
legion resume 3
```

Refining an existing issue replaces its title and body with the spec. The original text is kept in a collapsed section.

## What a VM can reach

- `api.anthropic.com`, plus any `--allow-host` given to `legion repo add`. Nothing else.
- A read-only mirror of the repo. It never gets GitHub credentials; Legion talks to GitHub from the host.
- A placeholder instead of your Claude token. microsandbox swaps in the real one on the way to Anthropic, and keeps its copy in your OS credential store.

State lives in `~/.legion` (override with `LEGION_HOME`).

## Development

```bash
uv run pytest
```
