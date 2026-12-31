"""Keep command reference pages aligned with RegShape's real Click tree.

Only command metadata is inspected; no command callback runs or registry is
contacted. Other tools' options require explicit, page-specific exceptions.
"""

import re
from collections.abc import Iterator
from pathlib import Path

import click
import pytest

from regshape.cli.main import regshape


ROOT = Path(__file__).resolve().parents[3]
CLI_SPECS = ROOT / "specs" / "cli"

pytestmark = pytest.mark.skipif(
    not CLI_SPECS.is_dir(),
    reason="CLI specifications are not part of an installed package",
)

PAGE_COMMANDS: dict[str, tuple[tuple[str, ...], ...]] = {
    "artifact": (("artifact",),),
    "manifest": (("manifest",),),
    "components": (("config",), ("layer",)),
    "blob": (("blob",),),
    "tag": (("tag",),),
    "referrer": (("referrer",),),
    "auth": (("auth",),),
    "catalog": (("catalog",),),
    "ping": (("ping",),),
    "layout": (("layout",),),
    "layout-push": (("layout", "push"),),
}

EXTERNAL_OPTION_ALLOWLIST: dict[str, frozenset[str]] = {}

LONG_OPTION = re.compile(r"(?<![\w-])--[A-Za-z0-9][A-Za-z0-9_-]*(?![\w-])")
DESIGN_HEADINGS = (
    "test plan",
    "open questions",
    "files to create",
    "implementation skeleton",
    "module structure",
)


@pytest.fixture(scope="module")
def command_inventory() -> tuple[dict[tuple[str, ...], set[str]], set[str]]:
    """Collect visible paths/options and all accepted long options without parsing."""
    visible: dict[tuple[str, ...], set[str]] = {}
    accepted: set[str] = set()

    def visit(
        command: click.Command,
        path: tuple[str, ...],
        parent: click.Context | None,
        hidden: bool,
    ) -> None:
        """Walk groups with inherited context settings and hidden-group visibility."""
        hidden = hidden or command.hidden
        with click.Context(
            command,
            info_name=path[-1] if path else "regshape",
            parent=parent,
            **command.context_settings,
        ) as context:
            options: set[str] = set()
            for parameter in command.get_params(context):
                if not isinstance(parameter, click.Option):
                    continue
                names = {
                    name
                    for name in (*parameter.opts, *parameter.secondary_opts)
                    if name.startswith("--")
                }
                accepted.update(names)
                if not parameter.hidden:
                    options.update(names)

            if not hidden:
                visible[path] = options

            if isinstance(command, click.Group):
                for name in command.list_commands(context):
                    child = command.get_command(context, name)
                    assert child is not None, (
                        f"RegShape command {' '.join((*path, name))} "
                        "was listed but could not be resolved"
                    )
                    visit(child, (*path, name), context, hidden)

    visit(regshape, (), None, False)
    return visible, accepted


@pytest.fixture
def reference_text(page: str) -> str:
    """Read the parametrized command reference from the repository."""
    return (CLI_SPECS / f"{page}.md").read_text(encoding="utf-8")


def _markdown_headings(text: str) -> Iterator[str]:
    """Yield ATX and setext headings outside fenced and indented code."""
    fence = ""
    previous = ""
    for line in text.splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            if (
                marker
                and marker.group(1)[0] == fence[0]
                and len(marker.group(1)) >= len(fence)
                and not marker.group(2).strip()
            ):
                fence = ""
            continue
        if marker:
            fence = marker.group(1)
            previous = ""
            continue

        heading = re.match(r"^ {0,3}#{1,6}(?:[ \t]+|$)(.*)$", line)
        if heading:
            yield heading.group(1)
            previous = ""
        elif previous and re.fullmatch(r" {0,3}(?:=+|-+)[ \t]*", line):
            yield previous
            previous = ""
        else:
            previous = "" if line.startswith(("    ", "\t")) else line.strip()


@pytest.mark.parametrize("page", tuple(PAGE_COMMANDS))
def test_visible_commands_and_options_are_documented(
    page: str,
    reference_text: str,
    command_inventory: tuple[dict[tuple[str, ...], set[str]], set[str]],
) -> None:
    """Each page names its visible command paths and whole long-option tokens."""
    source = f"specs/cli/{page}.md"
    visible, _ = command_inventory
    roots = PAGE_COMMANDS[page]

    for root in roots:
        assert root in visible, (
            f"{source}: mapped command regshape {' '.join(root)} is missing or hidden"
        )

    paths = [
        path
        for path in visible
        if any(path[:len(root)] == root for root in roots)
        and not (page == "layout" and path[:2] == ("layout", "push"))
    ]
    for path in sorted(paths):
        pattern = (
            r"(?<![\w-])"
            + r"\s+".join(re.escape(part) for part in path)
            + r"(?![\w-])"
        )
        assert re.search(pattern, reference_text), (
            f"{source}: missing command path regshape {' '.join(path)}"
        )

    documented = set(LONG_OPTION.findall(reference_text))
    required = {option for path in paths for option in visible[path]}
    for option in sorted(required):
        assert option in documented, f"{source}: missing visible option {option}"


@pytest.mark.parametrize("page", tuple(PAGE_COMMANDS))
def test_documented_long_options_exist(
    page: str,
    reference_text: str,
    command_inventory: tuple[dict[tuple[str, ...], set[str]], set[str]],
) -> None:
    """Every mentioned long option belongs to RegShape or an explicit exception."""
    source = f"specs/cli/{page}.md"
    _, accepted = command_inventory
    external = EXTERNAL_OPTION_ALLOWLIST.get(page, frozenset())
    for option in sorted(set(LONG_OPTION.findall(reference_text))):
        assert option in accepted or option in external, (
            f"{source}: unknown long option {option}"
        )


@pytest.mark.parametrize("page", tuple(PAGE_COMMANDS))
def test_reference_has_no_design_leftover_headings(
    page: str,
    reference_text: str,
) -> None:
    """Published references contain no leftover planning or implementation sections."""
    source = f"specs/cli/{page}.md"
    for heading in _markdown_headings(reference_text):
        normalized = " ".join(re.sub(r"[`*_]", "", heading).casefold().split())
        for phrase in DESIGN_HEADINGS:
            assert not re.search(rf"\b{re.escape(phrase)}\b", normalized), (
                f"{source}: design-leftover heading {heading!r}"
            )
