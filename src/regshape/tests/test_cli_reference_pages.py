"""Keep command-line reference pages aligned with RegShape's real Click tree.

Only command metadata is inspected; no command callback runs or registry is
contacted. Options from other commands or tools require page-specific exceptions.
"""

import re
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path

import click
import pytest

from regshape.cli.main import regshape


ROOT = Path(__file__).resolve().parents[3]
CLI_SPECS = ROOT / "specs" / "cli"

pytestmark = pytest.mark.skipif(
    not (ROOT / "pyproject.toml").is_file(),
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

PAGE_COMMAND_HEADING_ALIASES: dict[
    str, dict[str, tuple[tuple[str, ...], ...]]
] = {
    "components": {
        "config get and layer get": (("config", "get"), ("layer", "get")),
    },
}

PAGE_COMMAND_HEADING_EXEMPTIONS: dict[str, frozenset[tuple[str, ...]]] = {}

# These command roots and their descendants have guides, but no reference pages.
COMMAND_REFERENCE_EXCEPTIONS: dict[tuple[str, ...], str] = {
    ("docker",): "docs/guides/docker-desktop-integration.md",
}

# The command-line index renders this component as the root-option reference.
ROOT_OPTION_PAGES = ("website/src/components/GlobalOptions.astro",)
# Click's generated help and version output document these options.
ROOT_OPTION_EXEMPTIONS = frozenset({"--help", "--version"})

EXTERNAL_OPTION_ALLOWLIST: dict[str, frozenset[str]] = {}

PAGE_OPTION_ALLOWLIST: dict[str, frozenset[str]] = {
    "artifact": frozenset({"--part", "--raw"}),
    "manifest": frozenset({"--filter", "--metadata"}),
    "components": frozenset({
        "--platform", "--part", "--raw", "--registry", "--image-ref",
    }),
    "blob": frozenset({"--dry-run"}),
    "auth": frozenset({"--artifact", "--json", "--no-progress"}),
    "layout": frozenset({"--dry-run", "--request-report"}),
    "layout-push": frozenset({
        "--architecture", "--file", "--os", "--recursive", "--ref-name",
    }),
}

LONG_OPTION = re.compile(r"(?<![\w-])--[A-Za-z0-9][A-Za-z0-9_-]*(?![\w-])")
DESIGN_HEADINGS = (
    "test plan",
    "open questions",
    "files to create",
    "implementation skeleton",
    "module structure",
)


@pytest.fixture(scope="module")
def command_inventory() -> tuple[
    dict[tuple[str, ...], set[str]],
    dict[tuple[str, ...], set[str]],
]:
    """Collect visible and accepted long options by path without invoking callbacks."""
    visible: dict[tuple[str, ...], set[str]] = {}
    accepted: dict[tuple[str, ...], set[str]] = {}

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
            accepted[path] = set()
            for parameter in command.get_params(context):
                if not isinstance(parameter, click.Option):
                    continue
                names = {
                    name
                    for name in (*parameter.opts, *parameter.secondary_opts)
                    if name.startswith("--")
                }
                accepted[path].update(names)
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


def _reference_page(path: tuple[str, ...]) -> str | None:
    """Return the page with the longest command-root prefix matching the path."""
    page = None
    longest = 0
    for candidate, roots in PAGE_COMMANDS.items():
        for root in roots:
            if len(root) > longest and path[:len(root)] == root:
                page = candidate
                longest = len(root)
    return page


def _is_leaf_command(path: tuple[str, ...]) -> bool:
    """Identify non-group commands using the Click tree and inherited contexts."""
    command: click.Command = regshape
    parent: click.Context | None = None
    with ExitStack() as stack:
        for depth, name in enumerate(path):
            assert isinstance(command, click.Group), (
                f"RegShape command {' '.join(path)} has a non-group ancestor"
            )
            context = stack.enter_context(click.Context(
                command,
                info_name=path[depth - 1] if depth else "regshape",
                parent=parent,
                **command.context_settings,
            ))
            child = command.get_command(context, name)
            assert child is not None, (
                f"RegShape command {' '.join(path)} could not be resolved"
            )
            command = child
            parent = context
    return not isinstance(command, click.Group)


def _markdown_entries(text: str) -> Iterator[tuple[int, str]]:
    """Yield headings and level-zero text outside fenced and indented code."""
    lines = text.splitlines()
    fence = ""
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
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
            continue
        if line.startswith(("    ", "\t")):
            continue

        heading = re.match(r"^ {0,3}(#{1,6})(?:[ \t]+|$)(.*)$", line)
        if heading:
            content = re.sub(r"[ \t]+#+[ \t]*$", "", heading.group(2)).strip()
            yield len(heading.group(1)), content
            continue

        if line.strip() and index < len(lines):
            underline = re.fullmatch(r" {0,3}(=+|-+)[ \t]*", lines[index])
            if underline:
                level = 1 if underline.group(1).startswith("=") else 2
                index += 1
                yield level, line.strip()
                continue

        yield 0, line


def test_visible_commands_have_reference_pages(
    command_inventory: tuple[
        dict[tuple[str, ...], set[str]],
        dict[tuple[str, ...], set[str]],
    ],
) -> None:
    """Every visible non-root path has a reference page or an explicit guide."""
    assert CLI_SPECS.is_dir(), "Source checkout is missing specs/cli"
    visible, _ = command_inventory

    for guide in COMMAND_REFERENCE_EXCEPTIONS.values():
        assert (ROOT / guide).is_file(), f"Missing command guide: {guide}"

    for path in sorted(visible):
        if not path or _reference_page(path) is not None:
            continue
        if any(
            path[:len(root)] == root
            for root in COMMAND_REFERENCE_EXCEPTIONS
        ):
            continue
        assert False, (
            f"Visible command regshape {' '.join(path)} has no reference page"
        )


def test_visible_root_options_are_documented(
    command_inventory: tuple[
        dict[tuple[str, ...], set[str]],
        dict[tuple[str, ...], set[str]],
    ],
) -> None:
    """Root options appear on named documentation pages or are explicitly exempt."""
    visible, _ = command_inventory
    documented = {
        option
        for source in ROOT_OPTION_PAGES
        for option in LONG_OPTION.findall(
            (ROOT / source).read_text(encoding="utf-8")
        )
    }
    missing = visible[()] - documented - ROOT_OPTION_EXEMPTIONS
    assert not missing, (
        f"Root options missing from {', '.join(ROOT_OPTION_PAGES)}: "
        f"{', '.join(sorted(missing))}"
    )


@pytest.mark.parametrize("page", tuple(PAGE_COMMANDS))
def test_visible_commands_and_options_are_documented(
    page: str,
    reference_text: str,
    command_inventory: tuple[
        dict[tuple[str, ...], set[str]],
        dict[tuple[str, ...], set[str]],
    ],
) -> None:
    """Each page names its assigned visible paths and whole long-option tokens."""
    source = f"specs/cli/{page}.md"
    visible, _ = command_inventory

    for root in PAGE_COMMANDS[page]:
        assert root in visible, (
            f"{source}: mapped command regshape {' '.join(root)} is missing or hidden"
        )

    paths = [path for path in visible if _reference_page(path) == page]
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
    command_inventory: tuple[
        dict[tuple[str, ...], set[str]],
        dict[tuple[str, ...], set[str]],
    ],
) -> None:
    """Mentioned options belong to assigned commands, ancestors, or exceptions."""
    source = f"specs/cli/{page}.md"
    visible, accepted = command_inventory
    paths = [path for path in visible if _reference_page(path) == page]
    allowed = {
        option
        for path in paths
        for depth in range(len(path) + 1)
        for option in accepted[path[:depth]]
    }
    page_exceptions = PAGE_OPTION_ALLOWLIST.get(page, frozenset())
    all_accepted = set().union(*accepted.values())
    unknown = page_exceptions - all_accepted
    assert not unknown, (
        f"{source}: option allowlist entries not accepted by any RegShape command: "
        f"{', '.join(sorted(unknown))}"
    )
    exceptions = page_exceptions | EXTERNAL_OPTION_ALLOWLIST.get(page, frozenset())
    documented = set(LONG_OPTION.findall(reference_text))

    for option in sorted(documented):
        assert option in allowed or option in exceptions, (
            f"{source}: long option {option} does not belong to this page"
        )

    unused = exceptions - documented
    assert not unused, (
        f"{source}: unused option allowlist entries: {', '.join(sorted(unused))}"
    )


@pytest.mark.parametrize("page", tuple(PAGE_COMMANDS))
def test_command_option_tables_match_their_commands(
    page: str,
    reference_text: str,
    command_inventory: tuple[
        dict[tuple[str, ...], set[str]],
        dict[tuple[str, ...], set[str]],
    ],
) -> None:
    """Check assigned leaf headings and their command-specific option tables."""
    source = f"specs/cli/{page}.md"
    visible, accepted = command_inventory
    commands = {
        " ".join(path): path
        for path in visible
        if _reference_page(path) == page and _is_leaf_command(path)
    }
    command_path: tuple[tuple[str, ...], ...] | None = None
    command_level = 0
    matched: set[tuple[str, ...]] = set()

    for level, text in _markdown_entries(reference_text):
        if level:
            if command_path is not None and level <= command_level:
                command_path = None
            heading = " ".join(text.replace("`", "").casefold().split())
            heading = heading.removeprefix("cli: ").removeprefix("regshape ")
            paths = PAGE_COMMAND_HEADING_ALIASES.get(page, {}).get(heading, ())
            if heading in commands:
                paths = (commands[heading],)
            if paths:
                command_path = paths
                command_level = level
                matched.update(paths)
            continue

        if command_path is None or not text.lstrip().startswith("|"):
            continue

        first_cell = text.split("|", 2)[1]
        allowed = set().union(*(accepted[path] for path in command_path))
        command_names = " / ".join(" ".join(path) for path in command_path)
        for option in sorted(set(LONG_OPTION.findall(first_cell))):
            assert option in allowed, (
                f"{source}: option table for regshape {command_names} "
                f"documents unsupported option {option}"
            )

    heading_exceptions = PAGE_COMMAND_HEADING_EXEMPTIONS.get(page, frozenset())
    missing = set(commands.values()) - matched - heading_exceptions
    assert set(commands.values()) <= matched | heading_exceptions, (
        f"{source}: leaf commands missing headings: "
        f"{', '.join('regshape ' + ' '.join(path) for path in sorted(missing))}"
    )


@pytest.mark.parametrize("page", tuple(PAGE_COMMANDS))
def test_reference_has_no_design_leftover_headings(
    page: str,
    reference_text: str,
) -> None:
    """Published references contain no leftover planning or implementation sections."""
    source = f"specs/cli/{page}.md"
    for level, heading in _markdown_entries(reference_text):
        if not level:
            continue
        normalized = " ".join(re.sub(r"[`*_]", "", heading).casefold().split())
        for phrase in DESIGN_HEADINGS:
            assert not re.search(rf"\b{re.escape(phrase)}\b", normalized), (
                f"{source}: design-leftover heading {heading!r}"
            )
