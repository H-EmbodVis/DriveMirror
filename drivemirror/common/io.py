"""Small, dependency-free file helpers shared by all DriveMirror modules."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any


def portable_text(text: str, **roots: str | os.PathLike | None) -> str:
    """``text`` with each given root directory replaced by ``$NAME`` (for messages stored in output files).

    ``portable_text(msg, RUN_ROOT=out)`` turns ``<out>/a/b.log`` into ``$RUN_ROOT/a/b.log``; both the path as
    given and its resolved form are replaced, longest first.
    """
    pairs = []
    for name, root in roots.items():
        if root is None:
            continue
        for form in {str(Path(root)), str(Path(root).resolve())}:
            if form not in ("", ".", os.sep):
                pairs.append((form, "$" + name))
    for form, placeholder in sorted(pairs, key=lambda pair: -len(pair[0])):
        text = text.replace(form, placeholder)
    return text


def read_json(path: str | os.PathLike) -> Any:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: str | os.PathLike, data: Any, *, indent: int = 2) -> Path:
    """Write JSON atomically (temp file + rename), UTF-8, trailing newline, key order preserved."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=indent, ensure_ascii=False)
            handle.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def write_text(path: str | os.PathLike, text: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def sha256_file(path: str | os.PathLike, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(chunk), b""):
            digest.update(block)
    return digest.hexdigest()


def ensure_empty_dir(path: str | os.PathLike, *, overwrite: bool = False) -> Path:
    """Create ``path``; refuse to reuse a non-empty directory unless ``overwrite``."""
    path = Path(path)
    if path.exists() and any(path.iterdir()) and not overwrite:
        raise FileExistsError(f"{path} exists and is not empty (pass --overwrite to reuse it)")
    path.mkdir(parents=True, exist_ok=True)
    return path
