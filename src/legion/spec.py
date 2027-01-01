"""The structured spec a refinement produces, and its markdown form."""

import re
import unicodedata
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict

ORIGINAL_MARKER = "<!-- legion:original -->"


def clean(text: str) -> str:
    """Drop control and bidi characters: this text comes from a VM or from GitHub,
    and what the user approves in the terminal must be what is really there."""
    text = text.replace("\r\n", "\n")
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf"))


Text = Annotated[str, AfterValidator(lambda text: clean(text).strip())]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Behaviour(Model):
    id: Text
    statement: Text
    examples: list[Text]


class Decision(Model):
    choice: Text
    rejected: list[Text]
    why: Text


class Question(Model):
    text: Text
    deferred: bool


class Spec(Model):
    title: Text
    problem: Text
    behaviours: list[Behaviour]
    out_of_scope: list[Text]
    decisions: list[Decision]
    open_questions: list[Question]
    notes: list[Text]

    def problems(self) -> list[str]:
        """Reasons this spec can't be approved yet."""
        found = []
        if not self.title or "\n" in self.title:
            found.append("The title must be a single non-empty line")
        if not self.problem:
            found.append("The problem is empty")
        if not self.behaviours:
            found.append("There are no behaviours")
        seen = set()
        for behaviour in self.behaviours:
            if not re.fullmatch(r"B[1-9][0-9]*", behaviour.id):
                found.append(f"Behaviour ID {behaviour.id!r} should look like B1")
            if behaviour.id in seen:
                found.append(f"Behaviour ID {behaviour.id} is used twice")
            seen.add(behaviour.id)
            if not behaviour.statement:
                found.append(f"{behaviour.id} has no statement")
            if not behaviour.examples:
                found.append(f"{behaviour.id} has no example")
        for question in self.open_questions:
            if not question.deferred:
                found.append(f"Open question: {question.text}")
        return found

    def to_markdown(self) -> str:
        behaviours = []
        for b in self.behaviours:
            behaviours.append(_item(f"**{b.id}** {b.statement}"))
            behaviours += [_item(f"Example: {example}", depth=1) for example in b.examples]
        decisions = []
        for d in self.decisions:
            decisions.append(_item(f"**{d.choice}**"))
            decisions.append(_item(f"Why: {d.why}", depth=1))
            decisions += [_item(f"Rejected: {rejected}", depth=1) for rejected in d.rejected]
        questions = [
            _item(f"{q.text} _({'deferred' if q.deferred else 'open'})_")
            for q in self.open_questions
        ]
        sections = [
            ("Problem", [self.problem]),
            ("Behaviour", behaviours),
            ("Out of scope", [_item(text) for text in self.out_of_scope]),
            ("Decisions", decisions),
            ("Open questions", questions),
            ("Notes", [_item(text) for text in self.notes]),
        ]
        return "\n\n".join(
            f"## {heading}\n\n" + ("\n".join(lines) or "None.") for heading, lines in sections
        )


def _item(text: str, depth: int = 0) -> str:
    pad = "  " * depth
    return f"{pad}- " + text.replace("\n", f"\n{pad}  ")


def with_original(markdown: str, title: str, body: str) -> str:
    """Append what the issue said before Legion replaced it, collapsed."""
    if ORIGINAL_MARKER in body:
        # Already a Legion spec: carry the first original forward, don't nest.
        original = body[body.index(ORIGINAL_MARKER) :]
    else:
        original = (
            f"{ORIGINAL_MARKER}\n<details>\n<summary>Original issue</summary>\n\n"
            f"**{title}**\n\n{body}\n\n</details>"
        )
    return f"{markdown}\n\n{original}"
