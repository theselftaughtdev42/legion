import asyncio

import pytest

from legion.config import LegionError
from legion.github import REFINING, SPECIFIED, Issue
from legion.store import Status, body_hash


def start(world, *answers, **kwargs):
    world.ui.answers = list(answers)
    return asyncio.run(world.refinery.start(world.repo, **kwargs))


def resume(world, run_id, *answers):
    world.ui.answers = list(answers)
    asyncio.run(world.refinery.resume(world.store.run(run_id)))


def test_idea_becomes_an_issue(world):
    world.vms.reply()
    start(world, "d", "a", text="tag runs")
    issue = world.github.issues[1]
    assert issue.title == "Tag runs"
    assert "**B1** A run can be tagged." in issue.body
    assert issue.labels == [SPECIFIED]
    assert world.store.run(1).status == Status.PUBLISHED
    approval = world.store.db.execute("SELECT * FROM approvals").fetchone()
    assert approval["body_sha256"] == body_hash(issue.body)
    assert world.store.run(1).vm in world.vms.removed


def test_agent_vm_is_locked_down(world):
    start(world, "p", text="x")
    spec = world.vms.specs[-1]
    assert spec.allow_hosts == ["api.anthropic.com", "pypi.org"]
    assert all(readonly for _, readonly in spec.mounts.values())
    assert "real-token" not in str(spec.env)
    # The installer VM reaches the internet, so it must hold nothing sensitive.
    installer = world.vms.specs[0]
    assert installer.allow_hosts is None
    assert installer.claude_token is None
    assert list(installer.mounts) == ["/opt/claude"]


def test_issue_is_replaced_and_original_kept(world):
    world.github.issues[7] = Issue(7, "tags pls", "I want tags", [("ann", "me too")], [])
    world.vms.reply()
    start(world, "p", issue_number=7)
    assert world.github.issues[7].labels == [REFINING]
    vm = world.vms.vms[world.store.run(1).vm]
    assert "I want tags" in vm.files["/legion/idea.md"]
    assert "me too" in vm.files["/legion/idea.md"]
    resume(world, 1, "d", "a")
    issue = world.github.issues[7]
    assert issue.title == "Tag runs"
    assert "**tags pls**\n\nI want tags" in issue.body


def test_parked_run_resumes_the_same_conversation(world):
    run = start(world, "p", text="x")
    vm = world.vms.vms[run.vm]
    assert not vm.running
    world.vms.reply()
    resume(world, run.id, "d", "p")
    assert "--session-id" in vm.talks[0]
    assert "--resume" in vm.talks[1]
    assert world.store.run(run.id).status == Status.REVIEW


def test_resuming_at_the_gate_needs_no_vm(world):
    world.vms.reply()
    start(world, "d", "p", text="x")
    opened = len(world.vms.specs)
    resume(world, 1, "a")
    assert len(world.vms.specs) == opened
    assert 1 in world.github.issues


def test_open_question_blocks_approval(world):
    world.vms.reply(open_questions=[{"text": "Case sensitive?", "deferred": False}])
    world.vms.reply(open_questions=[{"text": "Case sensitive?", "deferred": True}])
    start(world, "d", "k", "d", "a", text="x")
    assert "a" not in world.ui.offered[1]
    assert "a" in world.ui.offered[3]
    assert "Case sensitive? _(deferred)_" in world.github.issues[1].body


def test_failed_label_does_not_duplicate_the_issue(world):
    world.vms.reply()
    world.github.fail_labels = True
    with pytest.raises(LegionError):
        start(world, "d", "a", text="x")
    assert world.store.run(1).status == Status.REVIEW
    world.github.fail_labels = False
    resume(world, 1, "a")
    assert list(world.github.issues) == [1]
    assert world.store.run(1).status == Status.PUBLISHED


def test_concurrent_issue_edit_is_not_lost(world):
    world.github.issues[7] = Issue(7, "t", "old", [], [])
    world.vms.reply()
    start(world, "d", "p", issue_number=7)
    world.github.issues[7].body = "newer"
    resume(world, 1, "a", "p")
    assert world.github.issues[7].body == "newer"
    resume(world, 1, "a", "o")
    assert "newer" in world.github.issues[7].body


def test_retry_after_issue_was_overwritten_does_not_ask_again(world):
    world.github.issues[7] = Issue(7, "t", "old", [], [])
    world.vms.reply()
    start(world, "d", "p", issue_number=7)
    world.github.fail_labels = True
    with pytest.raises(LegionError):
        resume(world, 1, "a")
    world.github.fail_labels = False
    resume(world, 1, "a")
    assert world.github.issues[7].body.count("Original issue") == 1


def test_failed_draft_parks_the_run(world):
    from legion.vm import Result

    world.vms.replies = [Result(1, '{"subtype": "success", "is_error": true, "result": "limit reached"}', "")]
    with pytest.raises(LegionError, match="limit reached"):
        start(world, "d", text="x")
    run = world.store.run(1)
    assert run.status == Status.REFINING
    assert not world.vms.vms[run.vm].running


def test_discard(world):
    world.github.issues[7] = Issue(7, "t", "old", [], [])
    world.vms.reply()
    start(world, "d", "x", issue_number=7)
    assert world.github.issues[7].body == "old"
    assert world.github.issues[7].labels == []
    assert world.store.waiting() == []
    with pytest.raises(LegionError, match="already discarded"):
        resume(world, 1)


def test_run_can_only_be_open_once(world):
    run = start(world, "p", text="x")
    with world.store.lock(run):
        with pytest.raises(LegionError, match="another terminal"):
            resume(world, run.id)
