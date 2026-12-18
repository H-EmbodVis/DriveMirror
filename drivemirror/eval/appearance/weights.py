"""Pinned feature-extractor weights for FID (InceptionV3) and FVD (I3D).

Both files are fetched from public URLs and verified by SHA-256 before use. These
are the exact files used for the reported numbers:

* ``weights-inception-2015-12-05-6726825d.pth``: the torch-fidelity port of the
  TensorFlow FID InceptionV3 (2015-12-05), the default backbone of
  ``torchmetrics.image.fid.FrechetInceptionDistance``.
* ``i3d_torchscript.pt``: the Kinetics-400 I3D TorchScript module used by
  StyleGAN-V style FVD implementations (400-d pre-softmax output).
"""

from __future__ import annotations

import os
import shutil
import tempfile
import urllib.request
from pathlib import Path

from drivemirror.common.io import sha256_file

WEIGHTS_ENV = "DRIVEMIRROR_WEIGHTS"
DEFAULT_DIR = "weights"  # relative to the current directory unless $DRIVEMIRROR_WEIGHTS is set

WEIGHTS = {
    "inception": {
        "file": "weights-inception-2015-12-05-6726825d.pth",
        "url": "https://github.com/toshas/torch-fidelity/releases/download/v0.2.0/"
        "weights-inception-2015-12-05-6726825d.pth",
        "sha256": "6726825d0af5f729cebd5821db510b11b1cfad8faad88a03f1befd49fb9129b2",
        "bytes": 95_628_359,
        "license": "torch-fidelity (Apache-2.0) port of the TensorFlow FID Inception weights",
    },
    "i3d": {
        "file": "i3d_torchscript.pt",
        "url": "https://huggingface.co/flateon/FVD-I3D-torchscript/resolve/main/i3d_torchscript.pt",
        "sha256": "bec6519f66ea534e953026b4ae2c65553c17bf105611c746d904657e5860a5e2",
        "bytes": 51_235_320,
        "license": "Hugging Face repository tagged MIT; Kinetics-400 I3D weights from DeepMind kinetics-i3d (Apache-2.0)",
    },
}


class DownloadError(RuntimeError):
    """A pinned weight file could not be fetched."""


def weights_dir(value: str | os.PathLike | None = None) -> Path:
    """``value`` if given, else ``$DRIVEMIRROR_WEIGHTS``, else ``./weights``."""
    return Path(value or os.environ.get(WEIGHTS_ENV) or DEFAULT_DIR)


def weight_path(name: str, directory: str | os.PathLike | None = None) -> Path:
    return weights_dir(directory) / WEIGHTS[name]["file"]


def verify(name: str, path: str | os.PathLike) -> str:
    """Return the SHA-256 of ``path``; raise if it is not the pinned file."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(
            f"{name} weights not found at {path}; run `drivemirror eval appearance download-weights --dir {path.parent}`"
        )
    digest = sha256_file(path)
    if digest != WEIGHTS[name]["sha256"]:
        raise ValueError(f"{path}: sha256 {digest} does not match the pinned {WEIGHTS[name]['sha256']}")
    return digest


def download(directory: str | os.PathLike | None = None, *, force: bool = False, timeout: float = 120.0) -> dict:
    """Download (if needed) and verify both files. Returns {name: {path, sha256, status}}."""
    root = weights_dir(directory)
    root.mkdir(parents=True, exist_ok=True)
    report = {}
    for name, spec in WEIGHTS.items():
        target = root / spec["file"]
        status = "present"
        if force or not target.is_file() or sha256_file(target) != spec["sha256"]:
            fd, tmp = tempfile.mkstemp(prefix=f".{spec['file']}.", dir=root)
            os.close(fd)
            try:
                request = urllib.request.Request(spec["url"], headers={"User-Agent": "drivemirror"})
                try:
                    with urllib.request.urlopen(request, timeout=timeout) as response, open(tmp, "wb") as handle:
                        shutil.copyfileobj(response, handle, length=1 << 20)
                except OSError as error:  # URLError, timeouts, TLS errors
                    raise DownloadError(
                        f"could not download {name} weights from {spec['url']} ({error}). Download that file by any "
                        f"other means to {target} (sha256 {spec['sha256']}) and run this command again to verify it."
                    ) from error
                digest = sha256_file(tmp)
                if digest != spec["sha256"]:
                    raise ValueError(f"downloaded {name} has sha256 {digest}, expected {spec['sha256']}")
                os.chmod(tmp, 0o644)  # mkstemp creates 0600; weights are ordinary shared files
                os.replace(tmp, target)
            finally:
                Path(tmp).unlink(missing_ok=True)
            status = "downloaded"
        report[name] = {"path": str(target), "sha256": verify(name, target), "bytes": target.stat().st_size,
                        "status": status, "url": spec["url"]}
    return report
