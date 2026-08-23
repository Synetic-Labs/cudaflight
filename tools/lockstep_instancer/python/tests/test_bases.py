# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline tests for cudaflight.bases (per-base firmware bundle cache):

  A  rev_match: prefix semantics across 8/9-char revisions, norevision/None
  B  paths(): cache miss names the fetch command; a staged bundle resolves
     by prefix; an incomplete directory (missing manifest) does not resolve
  C  verify_bundle: intact hashes pass; a corrupted file fails loudly

Network fetch is exercised by using the tool, not here — these tests run
with no network and no built firmware.

Run: python test_bases.py   (or pytest)
"""

import json
import shutil
import sys
import tempfile
from pathlib import Path


def _stage_bundle(root: Path, rev: str) -> Path:
    """A fake cached bundle with a consistent manifest."""
    import hashlib

    d = root / rev
    d.mkdir(parents=True)
    sha = {}
    for name, payload in (("libcpuflight.so", b"lib-bytes"), ("fw.fatbin", b"fatbin-bytes")):
        (d / name).write_bytes(payload)
        sha[name] = hashlib.sha256(payload).hexdigest()
    (d / "manifest.json").write_text(json.dumps({"tag": f"cudaflight-vX+bf.{rev}",
                                                 "wheel_url": "staged", "sha256": sha}))
    return d


def test_rev_match():
    from cudaflight.bases import rev_match

    assert rev_match("e92c1088", "e92c10887")  # tag 8 chars vs dump 9 chars
    assert rev_match("e92c10887", "e92c1088")
    assert rev_match("6DBC4218F", "6dbc4218")  # case-insensitive
    assert not rev_match("e92c1088", "6dbc4218")
    assert not rev_match("e92c10", "e92c1088")  # below the minimum prefix
    assert not rev_match("norevision", "norevision")
    assert not rev_match(None, "e92c1088")
    assert not rev_match("e92c1088", "")


def test_paths_and_verify(monkeypatch=None):
    import hashlib

    from cudaflight import bases

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "cache"
        if monkeypatch is not None:
            monkeypatch.setenv("CUDAFLIGHT_BASE_CACHE", str(root))
        else:
            import os

            os.environ["CUDAFLIGHT_BASE_CACHE"] = str(root)

        # B: miss names the fetch command
        try:
            bases.paths("e92c1088")
            raise AssertionError("cache miss did not raise")
        except FileNotFoundError as e:
            assert "python -m cudaflight.bases e92c1088" in str(e)

        # B: an incomplete directory (no manifest) does not resolve
        (root / "e92c1088").mkdir(parents=True)
        (root / "e92c1088" / "libcpuflight.so").write_bytes(b"x")
        try:
            bases.paths("e92c1088")
            raise AssertionError("incomplete bundle resolved")
        except FileNotFoundError:
            pass
        shutil.rmtree(root / "e92c1088")

        # B: a staged bundle resolves, by 9-char dump revision too
        _stage_bundle(root, "e92c1088")
        b = bases.paths("e92c10887")
        assert b.rev == "e92c1088" and b.lib.name == "libcpuflight.so"

        # C: verify passes intact, fails corrupt
        bases.verify_bundle(b)
        b.fatbin.write_bytes(b"tampered")
        try:
            bases.verify_bundle(b)
            raise AssertionError("corruption not detected")
        except RuntimeError as e:
            assert "manifest hash" in str(e)
        # restore for the hash to match again
        b.fatbin.write_bytes(b"fatbin-bytes")
        assert hashlib.sha256(b.fatbin.read_bytes()).hexdigest() == json.loads(
            b.manifest.read_text())["sha256"]["fw.fatbin"]


def main() -> int:
    test_rev_match()
    test_paths_and_verify()
    print("[bases-test] PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
