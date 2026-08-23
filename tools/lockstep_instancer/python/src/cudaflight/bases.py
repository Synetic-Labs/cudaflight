# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-base firmware bundles — run any Betaflight base without reinstalling.

One cudaflight wheel differs from its twin on another base in exactly two
files: ``_data/libcpuflight.so`` (the CPU firmware) and ``_data/fw.fatbin``
(the GPU firmware). The Python layer and the GPU dispatch libraries are
base-independent. So one installed wheel can fly every base: fetch the two
files of another base into a local cache and pass their paths per run
(``lib=`` / ``cubin=`` on the fleets, ``lib_path=`` on the render — or the
``CPUFLIGHT_LIB`` / ``CUDAFLIGHT_FATBIN`` environment variables).

Identity stays honest without the wheel pin: every released firmware binary
self-reports its base revision (baked at build time via ``REVISION=``), and
the render's version gate reads the identity from the BOOTED lib, so a dump
from another base fails loudly no matter which wheel is installed. The two
files of a bundle always come from ONE release wheel and are recorded in a
manifest with their hashes, so the fatbin is never mixed across bases.

    python -m cudaflight.bases e92c1088        # fetch a base into the cache
    python -m cudaflight.bases --list          # what the cache holds

    from cudaflight import bases
    b = bases.paths("e92c1088")                # BasePaths(lib=..., fatbin=...)

Cache location: ``$CUDAFLIGHT_BASE_CACHE`` or ``~/.cache/cudaflight/bases``.
No third-party dependencies: stdlib urllib against the public GitHub API.
"""

import hashlib
import json
import os
import re
import shutil
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

REPO = "Synetic-Labs/cudaflight"
_DATA_FILES = ("libcpuflight.so", "fw.fatbin")
_TAG_REV_RE = re.compile(r"\+bf\.([0-9a-f]+)$")
_MIN_REV = 7  # shortest revision prefix accepted for a match


@dataclass(frozen=True)
class BasePaths:
    """A cached base bundle: the two per-base firmware files plus provenance."""

    rev: str
    lib: Path  # libcpuflight.so — CPU firmware (render gate + CPU fleets)
    fatbin: Path  # fw.fatbin — GPU firmware (GpuFirmwareFleet cubin=)
    manifest: Path


def cache_dir() -> Path:
    env = os.environ.get("CUDAFLIGHT_BASE_CACHE")
    return Path(env) if env else Path.home() / ".cache" / "cudaflight" / "bases"


def rev_match(a: "str | None", b: "str | None") -> bool:
    """True when one revision is a prefix of the other (>= _MIN_REV chars).

    Dump headers carry 9 hex chars, release tags 8 — prefix matching in both
    directions covers the length mismatch. 'norevision'/None never match.
    """
    if not a or not b or "norevision" in (a, b):
        return False
    a, b = a.lower(), b.lower()
    n = min(len(a), len(b))
    return n >= _MIN_REV and a[:n] == b[:n]


def _bundle(d: Path) -> "BasePaths | None":
    lib, fatbin, manifest = (d / _DATA_FILES[0], d / _DATA_FILES[1], d / "manifest.json")
    if lib.is_file() and fatbin.is_file() and manifest.is_file():
        return BasePaths(rev=d.name, lib=lib, fatbin=fatbin, manifest=manifest)
    return None


def paths(rev: str, *, verify: bool = False) -> BasePaths:
    """Resolve a cached bundle for a base revision (prefix match).

    Raises FileNotFoundError naming the fetch command when the cache has no
    bundle for the revision. ``verify=True`` re-hashes the files against the
    manifest first.
    """
    root = cache_dir()
    if root.is_dir():
        for d in sorted(root.iterdir()):
            if d.is_dir() and rev_match(d.name, rev):
                b = _bundle(d)
                if b is not None:
                    if verify:
                        verify_bundle(b)
                    return b
    raise FileNotFoundError(
        f"no cached firmware bundle for base {rev!r} under {root} — fetch it "
        f"with: python -m cudaflight.bases {rev}"
    )


def verify_bundle(b: BasePaths) -> None:
    """Re-hash the bundle files against its manifest; raise on any mismatch."""
    recorded = json.loads(b.manifest.read_text())["sha256"]
    for name in _DATA_FILES:
        actual = hashlib.sha256((b.manifest.parent / name).read_bytes()).hexdigest()
        if actual != recorded[name]:
            raise RuntimeError(
                f"bundle {b.manifest.parent} is corrupt: {name} does not match "
                f"its manifest hash — delete the directory and re-fetch"
            )


def _api_json(url: str) -> object:
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req) as r:
        return json.load(r)


def fetch(rev: str, *, repo: str = REPO) -> BasePaths:
    """Download the release wheel for a base revision and cache its two
    per-base firmware files (with a provenance manifest). Idempotent: an
    existing bundle is returned as-is."""
    try:
        return paths(rev)
    except FileNotFoundError:
        pass

    releases = _api_json(f"https://api.github.com/repos/{repo}/releases?per_page=100")
    assert isinstance(releases, list)
    tag, wheel_url, tag_rev = None, None, None
    for r in releases:
        m = _TAG_REV_RE.search(r["tag_name"])
        if m and rev_match(m.group(1), rev):
            wheels = [a for a in r["assets"] if a["name"].endswith(".whl")]
            if wheels:
                tag, wheel_url, tag_rev = r["tag_name"], wheels[0]["browser_download_url"], m.group(1)
                break
    if wheel_url is None:
        raise FileNotFoundError(
            f"no release with a +bf.{rev}* wheel found in {repo} — build one "
            f"with tools/lockstep_instancer/build_for_base.sh {rev} --release"
        )

    dest = cache_dir() / tag_rev
    with tempfile.TemporaryDirectory(prefix="cudaflight-base-") as tmp:
        whl = Path(tmp) / "wheel.whl"
        with urllib.request.urlopen(wheel_url) as r, open(whl, "wb") as f:
            shutil.copyfileobj(r, f)
        stage = Path(tmp) / "bundle"
        stage.mkdir()
        sha = {}
        with zipfile.ZipFile(whl) as z:
            for name in _DATA_FILES:
                data = z.read(f"cudaflight/_data/{name}")
                (stage / name).write_bytes(data)
                sha[name] = hashlib.sha256(data).hexdigest()
        (stage / "manifest.json").write_text(json.dumps(
            {"tag": tag, "wheel_url": wheel_url, "sha256": sha}, indent=2))
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.move(str(stage), str(dest))

    b = _bundle(dest)
    assert b is not None
    return b


def main(argv: "list[str] | None" = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(
        prog="python -m cudaflight.bases",
        description="fetch/list per-base firmware bundles (see module docstring)")
    ap.add_argument("rev", nargs="?", help="Betaflight base revision to fetch, e.g. e92c1088")
    ap.add_argument("--list", action="store_true", help="list cached bundles")
    ap.add_argument("--repo", default=REPO, help=f"GitHub repo (default {REPO})")
    args = ap.parse_args(argv)

    if args.list or not args.rev:
        root = cache_dir()
        found = [b for d in sorted(root.iterdir()) if d.is_dir() and (b := _bundle(d))] \
            if root.is_dir() else []
        for b in found:
            print(f"{b.rev}  {b.manifest.parent}  ({json.loads(b.manifest.read_text())['tag']})")
        if not found:
            print(f"cache empty: {root}")
        return 0

    b = fetch(args.rev, repo=args.repo)
    verify_bundle(b)
    print(f"{b.rev}: {b.lib}")
    print(f"{' ' * len(b.rev)}  {b.fatbin}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
