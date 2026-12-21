# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Allowlist-based guards on what the package is capable of.

Everything the package may import is listed here with a justification, and
each dependency that can reach the network is confined to the single module it
is allowed to live in. A denylist only enumerates what somebody already
thought of; a tool declaring ``post_to_slack`` or a module importing ``aiohttp``
would pass one. Adding anything means editing this file, so every new capability
goes through review.

Three lists do the work. ``ALLOWED_IMPORTS`` admits packages. ``NETWORK_CAPABLE``
and ``TOOL_CONSTRUCTION`` confine paths to named files. ``CLOSED_PREFIXES``
names paths inside admitted packages that no file may import at all.

The regex scan in ``test_architecture_constraints.py`` reads source text and
bans ``__import__`` and ``importlib``, the dynamic imports the AST walk here
would treat as ordinary calls.
"""

import ast
import functools
import pathlib
from collections.abc import Mapping, Set
from types import MappingProxyType
from typing import Final

import pytest

from blossom.tools import (
    ALLOWED_CAPABILITIES,
    TOOL_REGISTRY,
    ToolSpec,
    create_draft,
    validate_capabilities,
)

PACKAGE_ROOT = pathlib.Path(__file__).resolve().parent.parent / "blossom"

# Top-level modules the package may import, each with the reason it is here.
ALLOWED_IMPORTS: dict[str, str] = {
    "aiosqlite": "async SQLite driver for the checkpoint store; local files only, see LOCAL_STORES",
    "anthropic": "model access; confined to the model seam, see NETWORK_CAPABLE",
    "anyio": (
        "the async layer under Starlette; shields a decision lock's wait for a worker's call "
        "from a repeated cancel; it can open sockets, so it is confined, see NETWORK_CAPABLE"
    ),
    "argparse": "standard library; reads the check-in trial launcher's command line",
    "asyncio": "standard library; the lock around decisions and her signals; the sweep schedule",
    "base64": (
        "standard library; encodes a prepared screenshot for the one request that sends it to "
        "be read, in the model seam, and writes and reads the unpadded URL-safe form of a "
        "push message's sender token and its public key"
    ),
    "blossom": "the package itself",
    "collections": "standard library containers and ABCs",
    "contextlib": "standard library context managers",
    "contextvars": "standard library; a call on a worker thread runs with its caller's context",
    "cryptography": (
        "encrypts a push message for one device and signs its sender token, with P-256, "
        "HKDF and AES-GCM from its primitives alone; it computes in memory and opens no "
        "file and no connection"
    ),
    "fcntl": "standard library; the POSIX lock behind one process per household",
    "ctypes": "standard library; asks Windows whether a drive letter is a network share",
    "dataclasses": "standard library",
    "datetime": "standard library",
    "decimal": (
        "standard library; a grade report's numbers as exact decimals, for comparing values, "
        "never for display"
    ),
    "enum": "standard library",
    "fastapi": "the web framework; receives requests, never initiates them",
    "functools": "standard library",
    "html": "standard library; escapes copied text inside a prompt block",
    "httpx": (
        "the HTTP client under the SDK, and the one request that hands a push message to the "
        "push service; confined to the model seam and the push seam, see NETWORK_CAPABLE"
    ),
    "json": (
        "standard library; reads fixture files from disk, writes a grade report's canonical "
        "form, keeps the keys of the values a grade save accepted, parses the answer a "
        "screenshot reading gives, writes the one fixed form a screenshot row's key is "
        "taken from, and writes a push message and its sender token and reads a push "
        "service's reason"
    ),
    "langchain": "agent middleware; the tool backstop is confined, see TOOL_CONSTRUCTION",
    "langchain_anthropic": "the model client; confined to the model seam, see NETWORK_CAPABLE",
    "langchain_core": (
        "tool and message types; construction is confined, see TOOL_CONSTRUCTION, and "
        "the hosted tracer is closed off, see CLOSED_PREFIXES and OPENED_PATHS"
    ),
    "langgraph": (
        "graph, interrupts, and checkpoints; its remote-server client is closed off, "
        "see CLOSED_PREFIXES"
    ),
    "langsmith": "hosted tracing client; imported only to force tracing off, see NETWORK_CAPABLE",
    "hashlib": (
        "standard library; tags the packaged stylesheet and script by their contents, names "
        "a pasted grade report by what it says, its capture key, names a prepared "
        "screenshot in its import draft by the SHA-256 of its bytes, and keys each row a "
        "draft's screenshots read as"
    ),
    "hmac": (
        "standard library; signs and checks the household sign-in cookie, the result a save "
        "of the school's instructions carries to its page, and the answers a paste review "
        "was made with; keys the form of a grade report's student line and compares it with "
        "the forms a parent confirmed, and makes the check that tells which key made them, "
        "nothing more"
    ),
    "io": "standard library; in-memory byte buffers an image is read from and encoded into",
    "ipaddress": "standard library; reads an address named in a Host or Origin header, no network",
    "itertools": "standard library; each combination of the answers a review's questions offer",
    "logging": "standard library; reports failures to the process log only, never to a page",
    "msvcrt": "standard library; the Windows lock behind one process per household",
    "operator": "standard library; the reducer on a graph state key",
    "os": "standard library; the environment, and the sign-in secret written owner-only",
    "re": "standard library; the composer's line shapes for the page, the portal's from a paste",
    "secrets": (
        "standard library; makes the sign-in secret and her student ID, draws the key a "
        "save's result and a paste review's answers are signed with at every start, compares "
        "passphrases in constant time, and draws an import draft's id and page key, its "
        "images' and Read attempts' ids, the creation token of an Add screenshots form, and "
        "the salt of each push message"
    ),
    "starlette": "the toolkit under FastAPI; the middleware base the household gate extends",
    "urllib": (
        "standard library; closed but for urllib.parse, opened for the gate and the "
        "sign-in to read and encode a return address, see CLOSED_PREFIXES and OPENED_PATHS"
    ),
    "pathlib": "standard library",
    "PIL": (
        "Pillow; opens an uploaded screenshot as a PNG or a JPEG only, in memory, and "
        "encodes the prepared PNG; its viewer and screen capture are closed, see "
        "CLOSED_PREFIXES"
    ),
    "pydantic": "validation and view models; no I/O",
    "python_multipart": (
        "the form parser under Starlette, and the multipart parser an upload is read with, "
        "driven by callbacks alone so every part stays in memory under fixed limits; only "
        "its parse failure is named, never its words; it opens no file and no connection"
    ),
    "sqlite3": "standard library; local file and in-memory databases only",
    "stat": "standard library; tells a plain file from a link or a folder, no I/O of its own",
    "sys": "standard library; which platform's lock to use",
    "threading": "standard library; serializes the shared connection and the sign-in count",
    "time": "standard library; the forward-only clock behind the sign-in wait",
    "typing": "standard library",
    "unicodedata": (
        "standard library; the category of a character, to refuse a control or drop one from "
        "an uploaded file's name, and one way of writing the accents in a grade report's "
        "student line"
    ),
    "uuid": "standard library",
    "uvicorn": (
        "the server the application runs under; imported only by the check-in trial "
        "launcher, which starts it over TLS; it opens a listening socket, so it is "
        "confined, see NETWORK_CAPABLE"
    ),
    "zlib": "standard library; packs the list a review page signs, and reads it back in memory",
    "zoneinfo": "standard library; resolves the household zone, backed by tzdata",
}

# Modules that can open a connection to something outside this machine, mapped
# to the only files permitted to import them. Calling a model necessarily reaches
# the network. The claim is that the ability is confined to one named seam per
# dependency, not available anywhere a future route might reach for it.
NETWORK_CAPABLE: dict[str, frozenset[str]] = {
    "anthropic": frozenset({"anthropic_client.py"}),
    "anyio": frozenset({"agent/runs.py"}),
    "httpx": frozenset({"anthropic_client.py", "web_push.py"}),
    "langchain_anthropic": frozenset({"anthropic_client.py"}),
    "langsmith": frozenset({"settings.py"}),
    "uvicorn": frozenset({"check_in_trial.py"}),
}

# Storage drivers and the checkpoint saver, mapped to the one module that may
# open them, so a connection to the checkpoint file cannot be opened by a route
# or a graph node with different pragmas or a permissive serializer.
LOCAL_STORES: dict[str, frozenset[str]] = {
    "aiosqlite": frozenset({"stores/checkpoints.py"}),
    "langgraph.checkpoint.sqlite": frozenset({"stores/checkpoints.py"}),
}

# Import paths no file in the package may use, each with the reason. They sit
# inside packages the allowlist admits, so the top-level check cannot see them.
# Matching is by prefix, as for TOOL_CONSTRUCTION, and a whole subpackage is
# closed where a narrower path could be reached through a re-export.
CLOSED_PREFIXES: dict[str, str] = {
    "langgraph.pregel": (
        "the runtime's internals, including the client that runs a graph on a "
        "remote server through langgraph_sdk and langsmith"
    ),
    "langgraph_sdk": "the client for a hosted graph server",
    "PIL.ImageShow": "starts an outside program to show an image",
    "PIL.ImageGrab": "captures the screen or the clipboard",
    "langchain_core.tracers": (
        "the hosted tracer, its lazy re-export at the package level, and the "
        "context manager that turns hosted tracing on with no environment variable set; "
        "the local tracer's two base paths are opened for one file, see OPENED_PATHS"
    ),
    "langchain.chat_models": (
        "builds a provider client from the environment; the seam is anthropic_client.py"
    ),
    "langchain.embeddings": "builds a provider client from the environment",
    "urllib": (
        "the standard library's own network clients, urllib.request and the rest; "
        "urllib.parse is opened for the gate and the sign-in, see OPENED_PATHS"
    ),
}

# Paths under a closed prefix that one file may import after all, because the
# capability it needs sits beside the one that is closed. The local tracer
# subclasses the framework's tracer base and reads its run schema; both live in
# the package that also holds the hosted tracer. Only the named file may reach
# them, and the package-level re-export stays closed even there.
OPENED_PATHS: dict[str, frozenset[str]] = {
    "langchain_core.tracers.base": frozenset({"agent/trace.py"}),
    "langchain_core.tracers.schemas": frozenset({"agent/trace.py"}),
    "urllib.parse": frozenset({"household.py", "routes/household.py"}),
}

# The framework's ways of bringing a tool into existence, wiring tools into a
# graph or an agent, or intercepting a tool call, mapped to the only files
# permitted to import them. A framework tool built anywhere but tools.py would
# skip the registry; an agent or tool node built elsewhere could run without
# the backstop; a second middleware could reorder or shadow it. Keys match
# dotted module paths by prefix and the longest matching key decides, so
# ``langchain.agents.middleware`` is governed by its own entry and not by
# ``langchain.agents``. An ``import x.y`` and a ``from x import y`` both count
# as the dotted name ``x.y``.
TOOL_CONSTRUCTION: dict[str, frozenset[str]] = {
    "langchain_core.tools": frozenset({"tools.py"}),
    "langchain.tools": frozenset({"tools.py"}),
    "langchain.agents": frozenset({"agent/graph.py"}),
    "langchain.agents.middleware": frozenset({"agent/boundary.py"}),
    "langgraph.prebuilt": frozenset({"agent/graph.py"}),
}


SCANNED_FOR_SURE: Final = (
    "app.py",
    "anthropic_client.py",
    "web_push.py",
    "agent/graph.py",
    "grades/review.py",
    "routes/student.py",
    "stores/checkpoints.py",
)
"""Files the import scan has to reach: the application, the two files that may reach off
this machine, and one in each folder of the package, so a scan that finds nothing, or that
stops at the top folder, fails."""


def imports_by_file() -> dict[str, set[str]]:
    """Map each package file to the set of top-level modules it imports."""
    return {
        relative: {name.split(".")[0] for name in dotted}
        for relative, dotted in dotted_imports_by_file().items()
    }


def dotted_imports(source: str) -> set[str]:
    """The full dotted paths one source text imports.

    ``import x.y`` records ``x.y``; ``from x import y`` records both ``x`` and
    ``x.y``, so a name reached through a package re-export is seen under the
    package as well as under the name.
    """
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.add(node.module)
            modules.update(f"{node.module}.{alias.name}" for alias in node.names)
    return modules


@functools.cache
def dotted_imports_by_file() -> Mapping[str, frozenset[str]]:
    """Map each package file to the full dotted module paths it imports.

    The package is parsed once in a run of this module, from the files as they stand, and
    the result is read-only, so every test reads the same scan and none can change it.
    """
    return MappingProxyType(
        {
            path.relative_to(PACKAGE_ROOT).as_posix(): frozenset(
                dotted_imports(path.read_text(encoding="utf-8"))
            )
            for path in sorted(PACKAGE_ROOT.rglob("*.py"))
        }
    )


def closed_hits(dotted: Set[str], relative: str | None = None) -> set[str]:
    """The imported names that fall under a closed prefix and are not opened for ``relative``."""
    return {
        name
        for name in dotted
        for prefix in CLOSED_PREFIXES
        if matches(prefix, name) and not opened(name, relative)
    }


def opened(dotted: str, relative: str | None) -> bool:
    """True when ``dotted`` sits under a path opened for the file ``relative``."""
    return any(matches(path, dotted) and relative in files for path, files in OPENED_PATHS.items())


def matches(prefix: str, dotted: str) -> bool:
    """True when ``dotted`` is ``prefix`` itself or a name beneath it."""
    return dotted == prefix or dotted.startswith(f"{prefix}.")


def test_the_prefix_matcher_does_not_match_by_accident() -> None:
    assert matches("langchain.tools", "langchain.tools")
    assert matches("langchain.tools", "langchain.tools.StructuredTool")
    assert not matches("langchain.tools", "langchain.toolsets")
    assert not matches("langchain.tools", "langchain")


def governing_prefix(dotted: str) -> str | None:
    """The longest TOOL_CONSTRUCTION key that covers ``dotted``, if any."""
    covering = [prefix for prefix in TOOL_CONSTRUCTION if matches(prefix, dotted)]
    return max(covering, key=len) if covering else None


def test_the_longest_matching_prefix_governs() -> None:
    middleware = "langchain.agents.middleware"
    assert governing_prefix(f"{middleware}.AgentMiddleware") == middleware
    assert governing_prefix("langchain.agents.create_agent") == "langchain.agents"
    assert governing_prefix("langchain.agents") == "langchain.agents"
    assert governing_prefix("langchain.chat_models") is None


def test_tool_construction_is_confined_to_its_seam() -> None:
    """Only tools.py may build framework tools; only boundary.py may intercept calls."""
    violations: dict[str, set[str]] = {}
    for relative, dotted in dotted_imports_by_file().items():
        for name in dotted:
            prefix = governing_prefix(name)
            if prefix is not None and relative not in TOOL_CONSTRUCTION[prefix]:
                violations.setdefault(relative, set()).add(name)

    assert not violations, f"tool construction outside its seam: {violations}"


def test_the_seam_scan_sees_the_imports_it_is_meant_to_confine() -> None:
    """Positive control: the scan must see the permitted imports where they live.

    Without this, a scan that saw nothing would pass the confinement test.
    """
    dotted = dotted_imports_by_file()

    assert "langchain_core.tools.StructuredTool" in dotted["tools.py"]
    assert "langchain.agents.middleware.AgentMiddleware" in dotted["agent/boundary.py"]
    assert "langchain_anthropic.ChatAnthropic" in dotted["anthropic_client.py"]


def test_local_stores_are_opened_only_by_the_checkpoint_module() -> None:
    """The driver and the saver are imported where the pragmas and serializer are set."""
    violations: dict[str, set[str]] = {}
    for relative, dotted in dotted_imports_by_file().items():
        for prefix, permitted in LOCAL_STORES.items():
            hits = {name for name in dotted if matches(prefix, name)}
            if hits and relative not in permitted:
                violations.setdefault(relative, set()).update(hits)

    assert not violations, f"store drivers opened outside the checkpoint module: {violations}"
    assert "aiosqlite" in dotted_imports_by_file()["stores/checkpoints.py"]


def test_closed_prefixes_are_imported_nowhere() -> None:
    """Paths inside admitted packages that no file may import, whatever the reason."""
    violations = {
        relative: hits
        for relative, dotted in dotted_imports_by_file().items()
        if (hits := closed_hits(dotted, relative))
    }

    assert not violations, f"closed import paths in use: {violations}"


def test_the_tracer_base_is_open_to_one_file_and_closed_to_every_other() -> None:
    base = dotted_imports("from langchain_core.tracers.base import BaseTracer")
    schema = dotted_imports("from langchain_core.tracers.schemas import Run")
    reexport = dotted_imports("from langchain_core.tracers import BaseTracer")

    assert not closed_hits(base, "agent/trace.py")
    assert not closed_hits(schema, "agent/trace.py")
    assert closed_hits(base, "agent/graph.py")
    assert closed_hits(base, None)
    assert closed_hits(reexport, "agent/trace.py")
    assert "langchain_core.tracers.base" in dotted_imports_by_file()["agent/trace.py"]


@pytest.mark.parametrize(
    "snippet",
    [
        "from langchain_core.tracers.langchain import LangChainTracer",
        "from langchain_core.tracers import LangChainTracer",
        "from langchain_core import tracers",
        "import langchain_core.tracers.context",
        "from langchain_core.tracers.context import tracing_v2_enabled",
        "import langgraph.pregel.remote as remote",
        "from langgraph.pregel import remote",
        "from langgraph import pregel",
        "from langgraph_sdk import get_client",
        "from langchain.chat_models import init_chat_model",
        "def f():\n    from langgraph_sdk import get_client\n    return get_client",
        "from urllib.request import urlopen",
        "import urllib.request",
        "from urllib import request",
        "from PIL import ImageShow",
        "import PIL.ImageGrab",
        "from PIL.ImageShow import show",
        "from PIL import Image, ImageGrab",
    ],
)
def test_the_closed_prefix_scan_flags_each_spelling(snippet: str) -> None:
    """Positive control: every way of reaching a closed path is seen by the scan."""
    assert closed_hits(dotted_imports(snippet))


def test_the_url_parser_is_open_to_the_gate_and_closed_to_every_other_file() -> None:
    """The parser reads a return address; the clients beside it stay closed everywhere."""
    parser = dotted_imports("from urllib.parse import quote, urlsplit")
    client = dotted_imports("from urllib.request import urlopen")
    by_the_package = dotted_imports("from urllib import parse")
    assert not closed_hits(parser, "household.py")
    assert not closed_hits(parser, "routes/household.py")
    assert closed_hits(parser, "app.py")
    assert closed_hits(client, "household.py")
    assert closed_hits(by_the_package, "household.py")
    assert "urllib.parse" in dotted_imports_by_file()["household.py"]


def test_the_closed_prefix_scan_leaves_the_permitted_paths_alone() -> None:
    assert not closed_hits(dotted_imports("from langgraph.graph import StateGraph"))
    assert not closed_hits(dotted_imports("from langchain_anthropic import ChatAnthropic"))
    assert not closed_hits(dotted_imports("from PIL import Image, ImageOps"))


def test_the_package_has_files_to_scan() -> None:
    """Guard against the scan silently covering nothing, or only part of the package."""
    scanned = imports_by_file().keys()
    assert set(SCANNED_FOR_SURE) <= scanned, sorted(set(SCANNED_FOR_SURE) - scanned)


def test_every_imported_module_is_on_the_allowlist() -> None:
    """A new third-party import must be justified in ALLOWED_IMPORTS first."""
    unlisted: dict[str, set[str]] = {}
    for relative, modules in imports_by_file().items():
        extra = modules - ALLOWED_IMPORTS.keys()
        if extra:
            unlisted[relative] = extra

    assert not unlisted, (
        f"unlisted imports: {unlisted}. Add each to ALLOWED_IMPORTS with the reason "
        f"it is safe, and to NETWORK_CAPABLE if it can reach off this machine."
    )


def test_network_capable_modules_are_confined_to_their_seam() -> None:
    """Each module in NETWORK_CAPABLE may only be imported where the design says it lives."""
    violations: dict[str, set[str]] = {}
    for relative, modules in imports_by_file().items():
        for module, permitted in NETWORK_CAPABLE.items():
            if module in modules and relative not in permitted:
                violations.setdefault(relative, set()).add(module)

    assert not violations, f"network-capable imports outside their seam: {violations}"


def test_every_registered_tool_declares_only_allowed_capabilities() -> None:
    for tool in TOOL_REGISTRY:
        assert tool.capabilities <= ALLOWED_CAPABILITIES


def test_the_allowlist_permits_drafting_and_nothing_else() -> None:
    """Drafting is the only capability any tool may declare."""
    assert frozenset({"draft"}) == ALLOWED_CAPABILITIES


def test_registry_validation_rejects_a_capability_nobody_thought_to_ban() -> None:
    """An invented capability not on the allowlist is rejected by name."""
    invented = ToolSpec(
        name="post_to_school_portal",
        description="Anything a denylist did not anticipate.",
        capabilities=frozenset({"post_to_school_portal"}),
        call=create_draft,
        args_schema=TOOL_REGISTRY[0].args_schema,
    )

    with pytest.raises(ValueError, match="post_to_school_portal"):
        validate_capabilities([invented])


def test_validation_accepts_the_shipped_registry() -> None:
    validate_capabilities(TOOL_REGISTRY)


def test_the_image_library_is_admitted_with_its_viewer_and_screen_capture_closed() -> None:
    assert "PIL" in ALLOWED_IMPORTS
    assert "io" in ALLOWED_IMPORTS
    assert set(CLOSED_PREFIXES) >= {"PIL.ImageShow", "PIL.ImageGrab"}
    assert not any(path.startswith("PIL") for path in OPENED_PATHS)


CLIENT_CONSTRUCTORS = frozenset(
    {
        "anthropic.Anthropic",
        "anthropic.AsyncAnthropic",
        "anthropic.Client",
        "anthropic.AsyncClient",
        "httpx.Client",
        "httpx.AsyncClient",
        "httpx.HTTPTransport",
    }
)
"""Every way the SDK and its HTTP library build a client, as the model seam spells them."""


def client_constructions(source: str) -> set[tuple[str, str]]:
    """Each SDK or HTTP client a source builds, as (enclosing function, constructor)."""
    found: set[tuple[str, str]] = set()

    def visit(node: ast.AST, where: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
                visit(child, f"{where}.{child.name}" if where else child.name)
                continue
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute):
                owner = child.func.value
                if isinstance(owner, ast.Name):
                    dotted = f"{owner.id}.{child.func.attr}"
                    if dotted in CLIENT_CONSTRUCTORS:
                        found.add((where, dotted))
            visit(child, where)

    visit(ast.parse(source), "")
    return found


def test_the_sdk_client_is_constructed_only_in_the_model_seam() -> None:
    """Closed-world: the planner's two clients and the screenshot reader's one, and the one
    client a push message is handed over with, nowhere else, each reached through the module
    itself so no alias can hide a construction."""
    built = {
        relative: hits
        for relative, hits in (
            (path.relative_to(PACKAGE_ROOT).as_posix(), client_constructions(path.read_text()))
            for path in sorted(PACKAGE_ROOT.rglob("*.py"))
        )
        if hits
    }

    assert built == {
        "anthropic_client.py": {
            ("PinnedChatAnthropic._client", "httpx.Client"),
            ("PinnedChatAnthropic._client", "anthropic.Client"),
            ("PinnedChatAnthropic._async_client", "httpx.AsyncClient"),
            ("PinnedChatAnthropic._async_client", "anthropic.AsyncClient"),
            ("_reader_client", "httpx.HTTPTransport"),
            ("_reader_client", "httpx.Client"),
            ("_reader_client", "anthropic.Anthropic"),
        },
        "web_push.py": {("ApplePushTransport.send", "httpx.Client")},
    }
    push = dotted_imports_by_file()["web_push.py"]
    assert {name for name in push if name.split(".")[0] in {"anthropic", "httpx"}} == {"httpx"}
    seam = dotted_imports_by_file()["anthropic_client.py"]
    assert {name for name in seam if name.split(".")[0] in {"anthropic", "httpx"}} == {
        "anthropic",
        "httpx",
    }
    assert "base64" in seam


def test_the_construction_scan_sees_each_spelling_of_a_client() -> None:
    """Positive control for the scan above."""
    source = "def f():\n    return anthropic.Anthropic(), httpx.AsyncClient()\n"

    assert client_constructions(source) == {
        ("f", "anthropic.Anthropic"),
        ("f", "httpx.AsyncClient"),
    }
