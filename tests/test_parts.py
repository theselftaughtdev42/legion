import subprocess

import pytest
from conftest import SPEC

from legion import github
from legion.config import LegionError, load_token, save_token, token_path
from legion.spec import Spec, with_original
from legion.store import Repo, Store
from legion.vm import VmSpec, create_options


def spec(**changes):
    return Spec.model_validate(SPEC | changes)


def test_spec_strips_terminal_control_characters():
    assert spec(title="a\x1b[2Kb\u202ec").title == "a[2Kbc"


def test_spec_problems():
    behaviour = SPEC["behaviours"][0]
    assert spec().problems() == []
    assert "used twice" in spec(behaviours=[behaviour, behaviour]).problems()[0]
    assert "no example" in spec(behaviours=[behaviour | {"examples": []}]).problems()[0]
    assert "should look like" in spec(behaviours=[behaviour | {"id": "x"}]).problems()[0]


def test_original_is_not_nested_when_refined_again():
    once = with_original("spec 1", "title", "first")
    twice = with_original("spec 2", "Spec title", once)
    assert twice.count("<details>") == 1
    assert "first" in twice and "spec 1" not in twice


@pytest.mark.parametrize("text", ["me/demo", "https://github.com/me/demo.git", "git@github.com:me/demo.git"])
def test_parse_slug(text):
    assert github.parse_slug(text) == "me/demo"


@pytest.mark.parametrize("text", ["demo", "me/..", "--x/y", "https://gitlab.com/me/demo"])
def test_parse_slug_rejects(text):
    with pytest.raises(LegionError):
        github.parse_slug(text)


def test_set_stage_replaces_only_legion_labels(monkeypatch):
    calls = []
    monkeypatch.setattr(github, "command", lambda args, stdin=None: calls.append(args) or "")
    hub = github.GitHub()
    hub.issue = lambda slug, n: github.Issue(n, "", "", [], ["bug", "legion:refining"])
    hub.set_stage("me/demo", 1, "legion:specified")
    assert calls[-1][-2:] == ["--remove-label=legion:refining", "--add-label=legion:specified"]


def test_refresh_follows_upstream(tmp_path):
    def git(*args, cwd=tmp_path):
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        return subprocess.run(["git", *identity, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout

    git("init", "-q", "-b", "main", "up")
    up = tmp_path / "up"
    git("commit", "-q", "--allow-empty", "-m", "one", cwd=up)
    git("branch", "old", cwd=up)
    git("clone", "-q", "--bare", "up", "mirror")
    git("commit", "-q", "--allow-empty", "-m", "two", cwd=up)
    git("branch", "-D", "old", cwd=up)
    git("checkout", "-q", "-b", "trunk", cwd=up)
    mirror = tmp_path / "mirror"
    github.refresh(mirror)
    assert git("log", "-1", "--format=%s", "main", cwd=mirror).strip() == "two"
    assert git("branch", "--format=%(refname:short)", cwd=mirror).split() == ["main", "trunk"]
    assert git("symbolic-ref", "HEAD", cwd=mirror).strip() == "refs/heads/trunk"


def test_token_file_is_private(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGION_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    with pytest.raises(LegionError):
        load_token()
    save_token("abc\n")
    assert load_token() == "abc"
    assert token_path().stat().st_mode & 0o777 == 0o600


def test_repo_lookup(tmp_path):
    store = Store(tmp_path)
    with pytest.raises(LegionError, match="No repos"):
        store.repo(None)
    store.add_repo(Repo("a", "me/a", "img"))
    assert store.repo(None).name == "a"
    store.add_repo(Repo("b", "me/b", "img"))
    with pytest.raises(LegionError, match="Choose a repo"):
        store.repo(None)
    assert store.repo("me/b").name == "b"
    with pytest.raises(LegionError, match="already registered"):
        store.add_repo(Repo("a", "me/c", "img"))


def test_microsandbox_options():
    options = create_options(VmSpec("vm", "img", allow_hosts=["api.anthropic.com"], claude_token="real"))
    policy = options["network"]._to_dict()["custom_policy"]
    assert policy["default_egress"] == "deny"
    assert [r.get("destination") for r in policy["rules"]] == ["host", "host", "api.anthropic.com"]
    assert options["intercept_tls"] is True
    assert options["security"] == "restricted"
    secret = options["secrets"][0]._to_dict()
    assert secret["allow"] == ["api.anthropic.com"]
    assert secret["substitution"] == {"header_fields": ["authorization"]}
    assert "real" not in repr(VmSpec("vm", "img", claude_token="real"))
