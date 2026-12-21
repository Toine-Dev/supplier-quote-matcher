"""The Dockerfile copies every file pyproject.toml names (readme, license-files).

uv_build reads those files when it builds the project. On the host they are
always present, so a missing COPY only shows up in `docker compose build`:
e4f0f66 added license-files = ["LICENSE"] and broke the image build, and no
host test noticed. No Docker, no network: this reads the three files as text.
The expected names come from pyproject.toml, never from the Dockerfile.
"""

import json
import shlex
import tomllib
from fnmatch import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def named_files() -> list[str]:
    """Repo-relative files pyproject.toml names in readme and license-files."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    names = []
    readme = project.get("readme")
    if isinstance(readme, dict):
        readme = readme.get("file")
    if readme:
        names.append(readme)
    for pattern in project.get("license-files", []):
        matches = sorted(p.relative_to(ROOT).as_posix() for p in ROOT.glob(pattern))
        assert matches, f"license-files pattern {pattern!r} matches no file"
        names.extend(matches)
    return names


def copy_sources() -> list[str]:
    """Sources of the Dockerfile's COPY lines from the build context.

    Continuation lines are joined, --flag tokens skipped, the last token (the
    destination) dropped. COPY --from=... copies from another stage, not from
    the context, so those lines are left out.
    """
    text = (ROOT / "Dockerfile").read_text().replace("\\\n", " ")
    sources = []
    for line in text.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) < 2 or parts[0].upper() != "COPY":
            continue
        args = parts[1].strip()
        if args.startswith("["):
            tokens = json.loads(args)
        else:
            tokens = shlex.split(args)
        flags = [t for t in tokens if t.startswith("--")]
        if any(f.startswith("--from=") for f in flags):
            continue
        paths = [t for t in tokens if not t.startswith("--")]
        sources.extend(s.removeprefix("./") for s in paths[:-1])
    return sources


def copied(name: str, sources: list[str]) -> bool:
    """True if name is a COPY source itself or sits under a copied directory."""
    for src in sources:
        src = src.rstrip("/")
        if src in (".", "") or name == src or name.startswith(src + "/"):
            return True
    return False


def dockerignored(name: str) -> bool:
    """Docker's rule, simplified: the last matching pattern wins, ! re-includes.

    fnmatch's * also crosses "/", so this errs towards "excluded".
    """
    excluded = False
    for raw in (ROOT / ".dockerignore").read_text().splitlines():
        pattern = raw.strip()
        if not pattern or pattern.startswith("#"):
            continue
        negate = pattern.startswith("!")
        pattern = pattern.removeprefix("!").strip("/")
        if fnmatch(name, pattern) or name.startswith(pattern + "/"):
            excluded = not negate
    return excluded


def test_parser_finds_the_known_copy_sources():
    sources = copy_sources()
    assert "pyproject.toml" in sources
    assert "uv.lock" in sources


def test_named_files_include_readme_and_licence():
    # Guards against a parser that finds nothing: both are in pyproject.toml.
    assert {"README.md", "LICENSE"} <= set(named_files())


def test_every_file_pyproject_names_is_copied():
    sources = copy_sources()
    missing = [n for n in named_files() if not copied(n, sources)]
    assert missing == [], f"not copied by the Dockerfile: {missing}"


def test_no_named_file_is_dockerignored():
    ignored = [n for n in named_files() if dockerignored(n)]
    assert ignored == [], f"excluded by .dockerignore: {ignored}"
