"""``gernas sync`` — add every decorated function that is missing from ``gernas.yaml``.

``gernas instrument`` puts ``@gernas.trace`` in the code; without an entry in the file
the function would run untraced. This closes that gap without regenerating the file:

* each missing name goes under the section its role or name suggests — a route, a queue
  handler or the function ``__main__`` calls is always the ``use_cases:`` root;
* the entry is inserted as text, so every comment and every edit the owner made stays;
* the diff is shown and nothing is written without a yes, and never if the result
  would not validate.
"""

from __future__ import annotations

import argparse
import difflib
import os
import re
import sys
import tempfile

from gernas.settings import DEFAULT_CONFIG_FILE, SettingsError, load, validate


def missing(config: str, source: str = ".") -> list[tuple[str, str, dict[str, str], str]]:
    """``[(name, section, overrides, where)]`` for every decorated function not in *config*."""
    from gernas.cli.init import guess
    from gernas.cli.project import detect

    catalogue = load(config)
    with open(config, encoding="utf-8") as stream:
        examples = example_names(stream.read().splitlines())
    project = detect(source)
    roots = {r.name for r in project.roots} | {r.name.split(".")[-1] for r in project.roots}
    out: list[tuple[str, str, dict[str, str], str]] = []
    seen: set[str] = set()
    for site in project.traced:
        if site.decorator != "trace" or site.kind:
            continue  # a removed decorator is check's business; kind= in code needs no entry
        matched = catalogue.find(*site.candidates)
        if matched is not None and matched not in examples:
            continue  # an EXAMPLE entry of the same name is replaced, never used for real code
        name = site.display_name
        if name in seen:
            continue
        seen.add(name)
        if site.function in roots or site.qualified in roots:
            section, lines = "use_cases", ()
        else:
            section, lines = guess(name)
        overrides = {}
        for line in lines:
            key, _, value = line.partition(": ")
            overrides[key] = value
        argument = _first_argument(project, site.qualified, site.function)
        if section in ("use_cases", "context") and argument:
            # the suggestion names the function's real argument, so it reads as this code
            overrides["transaction_id"] = f"{{from_arg: {argument}.transactionId}}"
        out.append((name, section, overrides, site.where))
    return out


def _first_argument(project: object, qualified: str, function: str) -> str | None:
    """The first real parameter of the decorated function (``self`` / ``cls`` skipped)."""
    functions = getattr(project, "functions", {})
    for _path, node in functions.get(qualified) or functions.get(function) or []:
        names = [a.arg for a in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)]
        names = [n for n in names if n not in ("self", "cls")]
        return names[0] if names else None
    return None


def _section_header(lines: list[str], section: str) -> tuple[int, bool] | None:
    """``(index, is_empty_flow)`` of ``section:`` / ``section: {}``; ``None`` when absent."""
    pattern = re.compile(rf"^{re.escape(section)}:\s*(\{{\s*\}})?\s*(#.*)?$")
    for index, line in enumerate(lines):
        found = pattern.match(line)
        if found:
            return index, bool(found.group(1))
    return None


_FOOTER = "# Other sections you can add when the code needs them: "

#: notes `gernas init` writes for a file with no entries; untrue once sync adds one
_STALE = {
    "# No @gernas.trace functions were found, so no component sections are needed.": (
        "# Functions you decorate yourself are listed below, so they do not run untraced."
    ),
    "# No @gernas.trace functions were found yet. Run `gernas instrument .` (menu step 2) to": None,
    "# decorate your entry point, then `gernas sync .` (menu step 3) adds its entry here.": None,
}


def _without_stale_notes(lines: list[str]) -> list[str]:
    out: list[str] = []
    for line in lines:
        if line in _STALE:
            replacement = _STALE[line]
            if replacement is None:
                if out and not out[-1].strip():
                    out.pop()  # the blank line that introduced the dropped note
                continue
            line = replacement
        out.append(line)
    return out


#: the first line of an example entry: live (``  name:  # EXAMPLE …``) or, in files
#: written before examples were live, commented (``  # name:  # EXAMPLE …``)
_LIVE_EXAMPLE = re.compile(r"^  (\"?)([^\s\"#][^\"]*?)\1:\s+# EXAMPLE\b")
_COMMENTED_EXAMPLE = re.compile(r"^  # \S.*# EXAMPLE\b")


def example_names(lines: list[str]) -> set[str]:
    """The names of the live EXAMPLE entries in a file."""
    return {found.group(2) for line in lines if (found := _LIVE_EXAMPLE.match(line))}


def _example_end(lines: list[str], start: int) -> int:
    """The index after the example entry that starts at *start*."""
    body = "    " if _LIVE_EXAMPLE.match(lines[start]) else "  #   "
    end = start + 1
    while end < len(lines) and lines[end].startswith(body):
        end += 1
    return end


def _drop_example(lines: list[str], index: int) -> None:
    """Remove the EXAMPLE entry of the section whose header is at *index* — a real entry replaces it."""
    start = index + 1
    while start < len(lines) and lines[start].startswith("  "):
        if _LIVE_EXAMPLE.match(lines[start]) or _COMMENTED_EXAMPLE.match(lines[start]):
            del lines[start : _example_end(lines, start)]
            return
        start += 1


def _drop_named_example(lines: list[str], name: str) -> None:
    """Remove a live EXAMPLE entry called *name* from whichever section holds it.

    A section left without entries becomes ``section: {}`` so the file stays valid.
    """
    for start, line in enumerate(lines):
        found = _LIVE_EXAMPLE.match(line)
        if found and found.group(2) == name:
            del lines[start : _example_end(lines, start)]
            header = start - 1
            while header >= 0 and not re.match(r"^[a-z_]+:", lines[header]):
                header -= 1
            follows = lines[header + 1] if header + 1 < len(lines) else ""
            if header >= 0 and not follows.startswith("  "):
                lines[header] = lines[header].split(":")[0] + ": {}"
            return


def _section_names(lines: list[str], section: str) -> list[str]:
    """The entry names under *section* in the file."""
    header = _section_header(lines, section)
    if header is None:
        return []
    names = []
    for line in lines[header[0] + 1 :]:
        if not line.startswith("  "):
            break
        found = re.match(r"^  (\"?)([^\s\"#][^\"]*?)\1:", line)
        if found:
            names.append(found.group(2))
    return names


def _update_footer(lines: list[str], section: str) -> None:
    """Take *section* off the closing "other sections" list once it is in the file."""
    for index, line in enumerate(lines):
        if line.startswith(_FOOTER):
            names = [n.strip() for n in line[len(_FOOTER) :].rstrip(".").split(",") if n.strip()]
            names = [n for n in names if n != section]
            if names:
                lines[index] = _FOOTER + ", ".join(names) + "."
            else:
                follow = 2 if index + 1 < len(lines) and lines[index + 1].startswith("# `gernas sync") else 1
                del lines[index : index + follow]
            return


def _insert_at(lines: list[str], section: str) -> int:
    """Where a new section goes: before the next section in template order, else above the footer."""
    from gernas.cli.init import _component_sections

    order = _component_sections()
    later = order[order.index(section) + 1 :] if section in order else []
    for name in later:
        header = _section_header(lines, name) or _other_header(lines, name)
        if header is not None:
            index = header[0]
            while index > 0 and lines[index - 1].startswith("#"):
                index -= 1  # keep the next section's banner with it
            return index
    for index, line in enumerate(lines):
        if line.startswith(_FOOTER):
            return index
    return len(lines)


def _other_header(lines: list[str], section: str) -> tuple[int, bool] | None:
    for index, line in enumerate(lines):
        if line.startswith(f"{section}:"):
            return index, False
    return None


def add_entries(text: str, entries: list[tuple[str, str, dict[str, str], str]]) -> tuple[str, list[str]]:
    """*text* with the entries added; also returns the names that need adding by hand."""
    from gernas.cli.init import _entry, template_sections

    lines = _without_stale_notes(text.splitlines()) if entries else text.splitlines()
    by_hand: list[str] = []
    # each entry goes right under its section header, so adding them last-first keeps code order
    for name, section, overrides, _where in reversed(entries):
        _drop_named_example(lines, name)
        body = _entry(section, name, overrides=overrides, llms=_section_names(lines, "llms"))
        header = _section_header(lines, section)
        if header is not None:
            index, empty = header
            if empty:
                lines[index] = f"{section}:"
            _drop_example(lines, index)
            lines[index + 1 : index + 1] = body
            continue
        if _other_header(lines, section) is not None:
            by_hand.append(f"{name} (under {section}:, which is not in block form)")
            continue
        banner = template_sections()[section][0] if section in template_sections() else []
        at = _insert_at(lines, section)
        block = [*banner, f"{section}:", *body, ""]
        if at and lines[at - 1].strip():
            block = ["", *block]
        lines[at:at] = block
        _update_footer(lines, section)
    return "\n".join(lines).rstrip("\n") + "\n", by_hand


def _valid(text: str, near: str) -> list[str]:
    """Problems in *text*, validated next to *near* so relative paths still resolve."""
    folder = os.path.dirname(os.path.abspath(near)) or "."
    handle, path = tempfile.mkstemp(prefix=".gernas-sync-", suffix=".yaml", dir=folder)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
        return validate(path, environ={})
    finally:
        os.unlink(path)


def _confirm(question: str) -> bool:
    try:
        return input(f"  {question} [y/N]: ").strip().lower() in {"y", "yes"}
    except EOFError:
        print()
        return False


def run(config: str, source: str = ".", *, yes: bool = False, quiet_when_done: bool = False) -> int:
    """Show and (on yes) apply the missing entries. Returns 0, or 1 when the file is broken."""
    try:
        entries = missing(config, source)
    except SettingsError as exc:
        print(f"gernas sync: {exc}", file=sys.stderr)
        return 1
    if not entries:
        if not quiet_when_done:
            print(f"  every decorated function is already in {os.path.basename(config)} — nothing to add")
        return 0
    with open(config, encoding="utf-8") as stream:
        before = stream.read()
    after, by_hand = add_entries(before, entries)
    problems = _valid(after, config)
    if problems:
        print("  not written — the result would not validate:")
        for problem in problems:
            print(f"    {problem}")
        return 1
    print(f"  {len(entries)} decorated function(s) are not in {os.path.basename(config)}:")
    for name, section, _overrides, where in entries:
        print(f"    {name:<28} -> {section + ':':<14} ({where})")
    print("  The section is a guess from the role or the name — move an entry if it is wrong.\n")
    print("".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True), config, config)))
    for item in by_hand:
        print(f"  add by hand: {item}")
    if not yes and not _confirm(f"add them to {config}?"):
        print("  kept as it is")
        return 0
    with open(config, "w", encoding="utf-8") as stream:
        stream.write(after)
    print(f"  updated {config} — fill the lines marked REQUIRED, then: gernas config check .")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="gernas sync", description="add every decorated function that is missing from gernas.yaml"
    )
    ap.add_argument("source", nargs="?", default=".", help="project directory (default: .)")
    ap.add_argument("--config", help=f"default: <source>/{DEFAULT_CONFIG_FILE}")
    ap.add_argument("--yes", action="store_true", help="write without asking (CI)")
    args = ap.parse_args(argv)
    config = args.config or os.path.join(args.source, DEFAULT_CONFIG_FILE)
    if not os.path.exists(config):
        print(f"gernas sync: no {DEFAULT_CONFIG_FILE} found (run `gernas init .`)", file=sys.stderr)
        return 2
    return run(config, args.source, yes=args.yes)


if __name__ == "__main__":
    sys.exit(main())
