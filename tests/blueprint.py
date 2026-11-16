"""Expected wire data, read straight from docs/protocol_blueprint.md.

The conformance tests compare the code with the blueprint document itself,
so expected values never come from the code under test.
"""
from __future__ import annotations

import json
import pathlib
import re

BLUEPRINT = (pathlib.Path(__file__).resolve().parent.parent
             / "docs" / "protocol_blueprint.md")

# Transcript lines such as  "C1 → S     {...}"  or  "S → C1,C2  {...}".
_TRANSCRIPT_LINE = re.compile(r"^(C\d|S) → (S|C\d(?:,C\d)*) +(\{.*\})$")
_WIRE_FORM_BLOCK = re.compile(
    r"\*\*Wire forms?(?: for each outcome)?:\*\*\n\n```\n(.*?)```", re.S)


def _text() -> str:
    return BLUEPRINT.read_text(encoding="utf-8")


def _section(start: str, end: str) -> str:
    text = _text()
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


def _code_blocks(text: str) -> list[str]:
    return re.findall(r"```[a-z]*\n(.*?)```", text, re.S)


def continuous_stream() -> bytes:
    """The two-message client stream of section 8.2, as raw bytes."""
    block = _code_blocks(_section("### 8.2", "### 8.3"))[0].strip()
    return block.replace("\\n", "\n").encode("utf-8")


def wire_forms() -> list[bytes]:
    """Every one-line "Wire form" example of section 4, as raw frames."""
    section = _section("## 4. Message Structures", "## 5. Error Codes")
    frames = []
    for block in _WIRE_FORM_BLOCK.findall(section):
        for line in block.strip().splitlines():
            assert line.endswith("\\n"), line   # "\n" = the 0x0A delimiter
            frames.append(line[:-2].encode("utf-8") + b"\n")
    return frames


def transcript(heading: str) -> list[tuple[str, list[str], str]]:
    """(sender, receivers, JSON text) for each message under heading."""
    text = _text()
    block = _code_blocks(text[text.index(heading):])[0]
    steps = []
    for line in block.splitlines():
        match = _TRANSCRIPT_LINE.match(line)
        if match:
            sender, receivers, body = match.groups()
            steps.append((sender, receivers.split(","), body))
    return steps


def all_transcript_messages() -> list[str]:
    """Every well-formed JSON message in the section 8 transcripts."""
    messages = []
    for block in _code_blocks(_section("## 8. Wire Examples", "## 9.")):
        for line in block.splitlines():
            match = _TRANSCRIPT_LINE.match(line)
            if not match:
                continue
            try:
                json.loads(match.group(3))
            except ValueError:
                continue                    # deliberately malformed example
            messages.append(match.group(3))
    return messages
