"""``gernas fill`` — answer the inputs only the owner knows, one question at a time.

``gernas init`` / ``gernas sync`` write what the code answers and mark the rest:

* ``key: "FILL: what to put"`` — a required value nobody but the owner knows;
* ``# key: <suggestion>   # FILL: question`` — an optional value worth adding;
* ``key: value   # CHECK: the choices`` — a guess from the code, to confirm or change.

This walks through every mark with the entry, where its function is and why it was
filed there; Enter keeps what is there, ``s`` skips, ``q`` stops. Each answer is
validated before it is kept, so the file always loads; the result is written once, at
the end, after a yes.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass

from gernas.settings import DEFAULT_CONFIG_FILE, find_config_path

_VALUE_FILL = re.compile(r'^(?P<indent>\s+)(?P<key>[a-z_]+): "FILL: (?P<what>[^"]*)"(?P<rest>\s+#.*)?$')
_SUGGESTED = re.compile(r"^(?P<indent>\s+)# (?P<key>[a-z_]+): (?P<value>.*?)\s{2,}# FILL: (?P<what>.*)$")
_CHECKED = re.compile(r"^(?P<indent>\s+)(?P<key>[a-z_]+): (?P<value>.*?)\s{2,}# CHECK: (?P<what>.*)$")
_PLACED = re.compile(r"^(?P<indent>\s{2})(?P<name>\S+):(?P<value>.*?)\s{2,}# CHECK: (?P<what>.*)$")
_ENTRY = re.compile(r"^  (?P<name>[^\s#][^:]*):(?:\s|$)")
_SECTION = re.compile(r"^(?P<section>[a-z_]+):")


@dataclass
class Item:
    """One mark in the file."""

    line: int  # 0-based index into the file's lines
    kind: str  # "fill" | "suggested" | "check" | "placed"
    key: str
    value: str
    what: str
    section: str
    entry: str
    origin: str


def items(text: str) -> list[Item]:
    """Every FILL / CHECK mark in *text*, with its section, entry and where it came from."""
    out: list[Item] = []
    section = entry = origin = ""
    for index, line in enumerate(text.splitlines()):
        top = _SECTION.match(line)
        if top:
            section, entry, origin = top.group("section"), "", ""
            continue
        head = _ENTRY.match(line)
        if head and not line.startswith("  #"):
            entry = head.group("name")
            comment = line.split("#", 1)[1].strip() if "#" in line else ""
            origin = re.sub(r"^(CHECK: )?(from code: )?", "", comment)
            placed = _PLACED.match(line)
            if placed:
                out.append(Item(index, "placed", entry, section, placed.group("what"), section, entry, origin))
            continue
        for kind, pattern in (("fill", _VALUE_FILL), ("suggested", _SUGGESTED), ("check", _CHECKED)):
            found = pattern.match(line)
            if found:
                value = found.groupdict().get("value") or ""
                out.append(Item(index, kind, found.group("key"), value, found.group("what"), section, entry, origin))
                break
    return out


def counts(text: str) -> dict[str, int]:
    """``{"fill": n, "suggested": n, "check": n, "placed": n}`` — what ``config check`` reports."""
    result = {"fill": 0, "suggested": 0, "check": 0, "placed": 0}
    for item in items(text):
        result[item.kind] += 1
    return result


def _yaml_value(answer: str) -> str:
    """*answer* as a YAML scalar: kept as typed when it is a mapping, a list or a plain word."""
    if answer.startswith(("{", "[", "${")) or re.fullmatch(r"[\w.\-/@]+", answer):
        return answer
    return '"' + answer.replace('"', '\\"') + '"'


def _from_template(template: str, answer: str) -> str:
    """Put *answer* into a suggestion such as ``{from_arg: payload.<id field>}``."""
    placeholder = re.search(r"<[^>]+>", template)
    if not placeholder:
        return _yaml_value(answer)
    if template.startswith("{from_arg:"):
        if "." in answer or answer.startswith("{"):
            return answer if answer.startswith("{") else f"{{from_arg: {answer}}}"
        return template[: placeholder.start()] + answer + template[placeholder.end() :]
    if template.strip() == placeholder.group(0):
        return _yaml_value(answer)
    return template[: placeholder.start()] + answer + template[placeholder.end() :]


def _valid(lines: list[str], config: str) -> list[str]:
    from gernas.cli.sync import _valid as validate_text

    return validate_text("\n".join(lines) + "\n", config)


def _ask(prompt: str) -> str | None:
    try:
        return input(prompt).strip()
    except EOFError:
        print()
        return None


def _apply(item: Item, lines: list[str], answer: str) -> str | None:
    """The new line for *item* given *answer*; ``None`` keeps the line as it is."""
    line = lines[item.line]
    indent = line[: len(line) - len(line.lstrip())]
    if item.kind == "fill":
        return f"{indent}{item.key}: {_yaml_value(answer)}" if answer else None
    if item.kind == "suggested":  # the commented line already sits at the key's indentation
        if not answer:
            return None
        if answer.lower() in ("y", "yes"):
            if re.search(r"<[^>]+>", item.value):
                return None  # the suggestion still has a blank in it: a value is needed
            return f"{indent}{item.key}: {item.value}"
        return f"{indent}{item.key}: {_from_template(item.value, answer)}"
    if item.kind == "check":
        value = _yaml_value(answer) if answer else item.value  # Enter confirms the guess
        return f"{indent}{item.key}: {value}"
    if item.kind == "placed":  # Enter confirms the section; the CHECK mark goes, the origin stays
        return re.sub(r"# CHECK: ", "# ", line, count=1) if not answer else None
    return None


def _question(item: Item) -> str:
    if item.kind == "fill":
        return f"  {item.key} — {item.what}\n  value (Enter = later): "
    if item.kind == "suggested":
        return (
            f"  {item.key} (optional) — {item.what}\n"
            f"  suggestion: {item.value}\n"
            "  Enter = leave it out · y = use the suggestion · or type the value: "
        )
    if item.kind == "check":
        return f"  {item.key} is {item.value!r} — {item.what}\n  Enter = keep it · or type another: "
    return f"  filed under {item.section}: — {item.what}\n  Enter = it belongs there · m = I will move it: "


def run(config: str, *, list_only: bool = False) -> int:
    with open(config, encoding="utf-8") as stream:
        text = stream.read()
    found = items(text)
    if not found:
        print(f"  nothing to fill — {os.path.basename(config)} has no FILL or CHECK marks")
        return 0
    required = sum(1 for i in found if i.kind == "fill")
    print(f"  {len(found)} value(s) to answer in {os.path.basename(config)} ({required} required) — Enter keeps, q stops\n")
    if list_only:
        for item in found:
            print(f"    {item.section}.{item.entry}.{item.key:<18} {item.kind:<9} {item.what}")
        return 0

    lines = text.splitlines()
    changed = 0
    entry = None
    for item in found:
        if (item.section, item.entry) != entry:
            entry = (item.section, item.entry)
            print(f"\n  ── {item.section}: {item.entry}" + (f"   ({item.origin})" if item.origin else ""))
        answer = _ask(_question(item))
        if answer is None or answer.lower() == "q":
            break
        if answer.lower() == "s":
            continue
        if item.kind == "placed" and answer.lower() == "m":
            print(f"  move it by hand: cut the {item.entry} block and paste it under the right section")
            continue
        new = _apply(item, lines, answer)
        if new is None:
            continue
        previous = lines[item.line]
        lines[item.line] = new
        problems = _valid(lines, config)
        if problems:
            lines[item.line] = previous
            print(f"  not kept — {problems[0]}")
            continue
        changed += 1
    if not changed:
        print("\n  nothing changed")
        return 0
    answer = _ask(f"\n  write {changed} change(s) to {config}? [Y/n]: ")
    if answer is not None and answer.lower() in ("n", "no"):
        print("  kept as it is")
        return 0
    with open(config, "w", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")
    left = len(items("\n".join(lines)))
    print(f"  updated {config}" + (f" — {left} still open (`gernas fill` again any time)" if left else ""))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="gernas fill", description="answer the FILL / CHECK values in gernas.yaml")
    ap.add_argument("--config", help=f"default: discovered, else ./{DEFAULT_CONFIG_FILE}")
    ap.add_argument("--list", action="store_true", help="only list what is open; ask nothing")
    args = ap.parse_args(argv)
    config = args.config or find_config_path() or DEFAULT_CONFIG_FILE
    if not os.path.exists(config):
        print(f"gernas fill: no {DEFAULT_CONFIG_FILE} found (run `gernas init .`)", file=sys.stderr)
        return 2
    return run(config, list_only=args.list)


if __name__ == "__main__":
    sys.exit(main())
