"""Pooled FID / FVD over the front, front-left and front-right views (main table).

Protocol (reproduces the reported numbers; version "drivemirror-video-fd-v5-frontgrid-4hz-pooled"):

* Views: ``front`` (recorded front video vs. the delivered ``render.mp4``) and the native
  ``front_left`` / ``front_right`` cameras (recorded side video vs. the Cycles render of the
  submitted scene through the same side camera, see :mod:`.sides`).
* Each reference/candidate pair uses its shared duration ``T`` (they may differ by at most
  0.25 s) and a fixed split at 4 s: segments ``[0, 4)`` and ``[4, T)``.
* Both videos are sampled at a common 4 Hz grid; each sample time takes the nearest decoded
  frame inside its segment (no frame may repeat; at least 9 frames per segment). Frames are
  decoded on the candidate's pixel grid (the reference is resized with INTER_AREA only if
  the sizes differ).
* FID: one 2048-d pool3 vector per sampled frame from the torch-fidelity InceptionV3
  (``torchmetrics`` FID backbone, ``normalize=False``, ``antialias=True``).
* FVD: one 400-d pre-softmax I3D vector per *whole segment* (all of its sampled frames; 16
  for the 8 s benchmark videos), I3D TorchScript called with ``rescale=True, resize=True,
  return_features=True`` on float32 RGB in [0, 255].
* Distances: ``torchmetrics.image.fid.FrechetInceptionDistance`` on the cached features
  (float64, sample covariance with N-1, no covariance epsilon). FVD reuses the same class
  on the I3D features.
* Primary result: features of all six clips (3 views x 2 segments) of every complete case
  are pooled before estimating mean/covariance, giving one FID and one FVD per agent and
  task (100 cases -> 600 clips and 9,600 frames per distribution). Incomplete cases are
  excluded as a whole. Per-view/per-segment values are diagnostics only and are never
  averaged (FID is strongly biased upward at small N).
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import subprocess
import tempfile
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

import numpy as np

from drivemirror.common.video import ffmpeg_bin, ffprobe_bin

VERSION = "drivemirror-video-fd-v5-frontgrid-4hz-pooled"
FEATURE_VERSION = "drivemirror-video-fd-v5-features"
VIEWS = ("front", "front_left", "front_right")
SEGMENTS = ("first_half", "second_half")
AGGREGATION = "pooled_three_views_two_segments"
CLIPS_PER_CASE = len(VIEWS) * len(SEGMENTS)
SPLIT_SECONDS = 4.0
PTS_ROUNDING_SECONDS = 0.5e-6  # ffprobe prints timestamps with six decimals (191/24 -> 7.958333)
DETECTOR_KWARGS = {"rescale": True, "resize": True, "return_features": True}
MIN_I3D_FRAMES = 9


class MetricUnavailable(RuntimeError):
    """Torch / TorchMetrics or the pinned weights could not be loaded."""


@dataclass(frozen=True)
class FDConfig:
    sample_fps: float = 4.0
    threads: int = 4
    frame_batch: int = 32
    clip_batch: int = 4
    duration_tolerance_seconds: float = 0.25

    def __post_init__(self) -> None:
        if not np.isfinite(self.sample_fps) or self.sample_fps <= 0:
            raise ValueError("sample_fps must be finite and positive")
        if self.threads < 1 or self.frame_batch < 1 or self.clip_batch < 1:
            raise ValueError("threads and batch sizes must be positive")
        if not np.isfinite(self.duration_tolerance_seconds) or self.duration_tolerance_seconds < 0:
            raise ValueError("duration_tolerance_seconds must be finite and nonnegative")


def package_version(name: str) -> str | None:
    try:
        return version(name)
    except PackageNotFoundError:
        return None


# ---------------------------------------------------------------- video access


@dataclass
class VideoInfo:
    path: Path
    width: int
    height: int
    duration: float
    timestamps: np.ndarray  # presentation timestamps of every decoded frame, first frame = 0


def _run(args: list, *, binary: bool = False, timeout: float = 300):
    result = subprocess.run([str(a) for a in args], capture_output=True, timeout=timeout, check=False)
    if result.returncode:
        raise ValueError(f"{Path(str(args[0])).name}: {result.stderr.decode(errors='replace')[-1200:]}")
    return result.stdout if binary else result.stdout.decode()


def inspect_video(path: str | os.PathLike) -> VideoInfo:
    """Read presentation timestamps of all frames (also works for variable frame rates)."""
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"video does not exist: {path}")
    info = json.loads(_run([
        ffprobe_bin(), "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=width,height,duration:format=duration:frame=best_effort_timestamp_time", "-of", "json", path,
    ]))
    streams, entries = info.get("streams", []), info.get("frames", [])
    if not streams or len(entries) < 2:
        raise ValueError(f"need at least two decoded video frames: {path}")
    if any("best_effort_timestamp_time" not in frame for frame in entries):
        raise ValueError(f"missing video presentation timestamps: {path}")
    timestamps = np.asarray([float(f["best_effort_timestamp_time"]) for f in entries], dtype=np.float64)
    timestamps -= timestamps[0]
    if not np.isfinite(timestamps).all() or np.any(np.diff(timestamps) <= 0):
        raise ValueError(f"video presentation timestamps must increase: {path}")
    stream = streams[0]
    duration = float(stream.get("duration") or info.get("format", {}).get("duration", 0))
    if not np.isfinite(duration) or duration <= 0:
        duration = float(timestamps[-1] + np.median(np.diff(timestamps)))
    return VideoInfo(path, int(stream["width"]), int(stream["height"]), duration, timestamps)


def decode_frames(video: VideoInfo, indices: np.ndarray) -> np.ndarray:
    """Decode the given frame indices as uint8 RGB (N, H, W, 3), in the given order."""
    indices = np.asarray(indices, dtype=int)
    unique, inverse = np.unique(indices, return_inverse=True)
    selection = "+".join(f"eq(n\\,{int(i)})" for i in unique)
    raw = _run([
        ffmpeg_bin(), "-v", "error", "-threads", "2", "-i", video.path, "-an", "-sn", "-vf", f"select={selection}",
        "-fps_mode", "passthrough", "-filter_threads", "1", "-threads", "1", "-f", "rawvideo", "-pix_fmt", "rgb24",
        "pipe:1",
    ], binary=True)
    expected = len(unique) * video.width * video.height * 3
    if len(raw) != expected:
        raise ValueError(f"video decode returned {len(raw)} bytes; expected {expected}")
    return np.frombuffer(raw, dtype=np.uint8).reshape(len(unique), video.height, video.width, 3)[inverse]


def front_video_format(video: VideoInfo | str | os.PathLike) -> dict:
    """Pixel grid and verified constant frame rate of a delivered front video."""
    from fractions import Fraction

    info = video if isinstance(video, VideoInfo) else inspect_video(video)
    times = np.asarray(info.timestamps, dtype=float)
    if len(times) < 2 or times[-1] <= times[0]:
        raise ValueError("front video needs at least two increasing timestamps")
    estimate = float((len(times) - 1) / (times[-1] - times[0]))
    standard = [Fraction(round(estimate)), *[Fraction(n, 1001) for n in (24000, 30000, 60000, 120000)]]
    matching = [r for r in standard if r > 0 and np.allclose(
        times - times[0], np.arange(len(times)) / float(r), rtol=0, atol=2e-6)]
    rate = min(matching, key=lambda r: abs(float(r) - estimate)) if matching else Fraction(estimate).limit_denominator(1001)
    fps = float(rate)
    if not np.allclose(times - times[0], np.arange(len(times)) / fps, rtol=0, atol=2e-6):
        raise ValueError("front video is variable-frame-rate; refusing to retime side views or FD sampling")
    return {"width": info.width, "height": info.height, "fps": fps, "frame_rate": str(rate), "frames": len(times),
            "duration_seconds": info.duration, "last_frame_seconds": float(times[-1])}


# ---------------------------------------------------------------- sampling


def pair_halves(reference: VideoInfo, candidate: VideoInfo, fps: float, config: FDConfig) -> tuple[dict, dict]:
    """Segments [0, 4) and [4, T) on one physical time axis, sampled at ``fps``.

    ``T`` is the shared duration; a duration mismatch above the tolerance is rejected.
    Sampling ends at the last available timestamp (no padding).
    """
    fps = float(fps)
    if not np.isfinite(fps) or fps <= 0:
        raise ValueError("sampling fps must be finite and positive")
    durations = [float(v.duration) for v in (reference, candidate)]
    if not all(np.isfinite(d) and d > 0 for d in durations):
        raise ValueError("video durations must be finite and positive")
    tolerance = config.duration_tolerance_seconds
    if abs(durations[0] - durations[1]) > tolerance + 1e-6:
        raise ValueError(f"video durations differ: reference {durations[0]:.6f}s, candidate {durations[1]:.6f}s "
                         f"(tolerance {tolerance:.6f}s); refusing to score a truncated interval")
    duration = min(durations)
    if duration <= SPLIT_SECONDS:
        raise ValueError(f"video ends at {duration:.6f}s; the second segment must start at {SPLIT_SECONDS:g}s")
    last = min(duration, float(reference.timestamps[-1]), float(candidate.timestamps[-1]))
    times = np.arange(int(np.floor((last + PTS_ROUNDING_SECONDS) * fps + 1e-7)) + 1, dtype=np.float64) / fps
    times = times[(times < duration) & (times <= last + PTS_ROUNDING_SECONDS + 1e-9)]
    times = np.minimum(times, last)
    segments = {}
    for name, start, end in ((SEGMENTS[0], 0.0, SPLIT_SECONDS), (SEGMENTS[1], SPLIT_SECONDS, duration)):
        selected = times[(times >= start) & (times < end)]
        if len(selected) < MIN_I3D_FRAMES:
            raise ValueError(f"{name} has {len(selected)} sampled frames; I3D requires at least {MIN_I3D_FRAMES}")
        segments[name] = {"bounds_seconds": [start, end], "times": selected}
    record = {
        "reference_duration_seconds": durations[0], "candidate_duration_seconds": durations[1],
        "duration_seconds": duration, "split_seconds": SPLIT_SECONDS, "sampling_fps": fps,
        "segments": {name: {"bounds_seconds": part["bounds_seconds"], "times_seconds": part["times"].tolist()}
                     for name, part in segments.items()},
    }
    return segments, record


def sample_indices(video: VideoInfo, times: np.ndarray, bounds: tuple[float, float] | list[float]) -> np.ndarray:
    """Nearest presented frame for each time, never crossing the segment bounds."""
    times = np.asarray(times, dtype=np.float64)
    start, end = bounds
    if times.ndim != 1 or not len(times) or not np.isfinite(times).all() or np.any(np.diff(times) <= 0):
        raise ValueError("requested timestamps must be finite and strictly increasing")
    if times[0] < start or times[-1] >= end or times[-1] > video.timestamps[-1] + 1e-9:
        raise ValueError("requested timestamps are outside the available video / temporal half")
    eligible = video.timestamps[(video.timestamps >= start) & (video.timestamps < end)]
    if not len(eligible):
        raise ValueError("no source frames in the requested temporal half")
    clipped = np.clip(times, eligible[0], eligible[-1])
    indices = np.abs(video.timestamps[:, None] - clipped[None, :]).argmin(axis=0)
    if len(np.unique(indices)) != len(times):
        raise ValueError("sampling would repeat source frames; check video fps and time coverage")
    return indices


def decode(video_path: str | os.PathLike, times, width: int, height: int, *, bounds) -> tuple[np.ndarray, dict]:
    """Frames of one temporal half on the evaluation pixel grid, plus a sampling record."""
    import cv2

    video = inspect_video(video_path)
    indices = sample_indices(video, times, bounds)
    frames = decode_frames(video, indices)
    if frames.shape[1:3] != (height, width):
        frames = np.stack([cv2.resize(f, (width, height), interpolation=cv2.INTER_AREA) for f in frames])
    record = {"requested_seconds": np.asarray(times, float).tolist(), "frame_indices": indices.tolist(),
              "decoded_seconds": video.timestamps[indices].tolist(), "bounds_seconds": list(bounds),
              "source_size": [video.width, video.height], "decoded_frames": len(video.timestamps)}
    return np.ascontiguousarray(frames), record


# ---------------------------------------------------------------- networks


@lru_cache(maxsize=1)
def torchmetrics_backend():
    try:
        import torch
        from torchmetrics.image.fid import FrechetInceptionDistance
    except (ImportError, OSError, RuntimeError) as exc:
        raise MetricUnavailable(
            f"TorchMetrics FID unavailable ({exc}); install the appearance extra: pip install -e '.[appearance]'"
        ) from exc
    return torch, FrechetInceptionDistance


class Extractors:
    """TorchMetrics' torch-fidelity InceptionV3 and the pinned I3D TorchScript, float32 inference."""

    def __init__(self, inception_path: str | os.PathLike, i3d_path: str | os.PathLike, *, device: str = "cpu",
                 config: FDConfig = FDConfig(), verify_weights: bool = True) -> None:
        from .weights import WEIGHTS, verify

        torch, FrechetInceptionDistance = torchmetrics_backend()
        self.torch, self.config, self.device = torch, config, device
        torch.set_num_threads(config.threads)
        self.metadata: dict[str, Any] = {}
        for name, path in (("inception", inception_path), ("i3d", i3d_path)):
            path = Path(path)
            digest = verify(name, path) if verify_weights else None
            self.metadata[name] = {"file": path.name, "bytes": path.stat().st_size if path.is_file() else None,
                                   "sha256": digest or WEIGHTS[name]["sha256"]}
        try:
            self.i3d = torch.jit.load(str(i3d_path), map_location=device).eval()
            metric = FrechetInceptionDistance(feature=2048, normalize=False,
                                              feature_extractor_weights_path=str(inception_path), antialias=True)
            self.inception = metric.to(device).eval().inception
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            raise MetricUnavailable(f"cannot load the I3D / Inception weights: {exc}") from exc
        self.metadata["versions"] = {name: package_version(name) for name in (
            "torch", "torchvision", "torchmetrics", "torch-fidelity", "numpy", "opencv-python-headless")}
        self.metadata["device"] = str(device)

    def frames(self, frames: np.ndarray) -> np.ndarray:
        """uint8 (N, H, W, 3) -> (N, 2048) pool3 features."""
        torch, out = self.torch, []
        with torch.inference_mode():
            for start in range(0, len(frames), self.config.frame_batch):
                batch = torch.from_numpy(np.ascontiguousarray(frames[start:start + self.config.frame_batch]))
                batch = batch.permute(0, 3, 1, 2).contiguous().to(self.device)
                out.append(self.inception(batch).float().cpu().numpy())
        features = np.concatenate(out)
        if features.shape != (len(frames), 2048) or not np.isfinite(features).all():
            raise RuntimeError(f"expected finite 2048-d Inception features, got {features.shape}")
        return features

    def clips(self, clips: np.ndarray) -> np.ndarray:
        """uint8 (B, T, H, W, 3), T >= 9 -> (B, 400) pre-softmax I3D features."""
        torch = self.torch
        if clips.ndim != 5 or clips.dtype != np.uint8 or clips.shape[1] < MIN_I3D_FRAMES:
            raise ValueError("I3D requires uint8 [B, T, H, W, 3] with T >= 9")
        out = []
        with torch.inference_mode():
            for start in range(0, len(clips), self.config.clip_batch):
                batch = torch.from_numpy(np.ascontiguousarray(clips[start:start + self.config.clip_batch]))
                batch = batch.permute(0, 4, 1, 2, 3).contiguous().to(self.device, dtype=torch.float32)
                out.append(self.i3d(batch, **DETECTOR_KWARGS).float().cpu().numpy())
        features = np.concatenate(out)
        if features.shape != (len(clips), 400) or not np.isfinite(features).all():
            raise RuntimeError(f"expected finite 400-d I3D features, got {features.shape}")
        return features


def content_hash(path: str | os.PathLike) -> str:
    digest = hashlib.blake2b(digest_size=16)
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def cached_features(extractors: Extractors, video_path, times, width: int, height: int, key: str, *, bounds,
                    cache_dir: str | os.PathLike, refresh: bool = False) -> tuple[dict, str]:
    """Inception + I3D features of one temporal half; cached by video content, times and grid."""
    metadata = {
        "version": FEATURE_VERSION,
        "video_blake2b_128": content_hash(video_path),
        "times": [round(float(t), 9) for t in times],
        "grid": [int(width), int(height)],
        "bounds_seconds": [float(t) for t in bounds],
        "fvd_clip": "whole_temporal_half",
        "weights": {name: extractors.metadata[name]["sha256"] for name in ("inception", "i3d")},
    }
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"{key}.npz"
    with (cache_dir / f".{key}.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = "created"
        if path.is_file() and not refresh:
            try:
                with np.load(path, allow_pickle=False) as archive:
                    if json.loads(str(archive["metadata"])) == metadata:
                        return {"inception": archive["inception"], "i3d": archive["i3d"],
                                "sampling": json.loads(str(archive["sampling"]))}, "hit"
                state = "recomputed_metadata_mismatch"
            except (ValueError, OSError, KeyError):
                state = "recomputed_unreadable_cache"
        frames, sampling = decode(video_path, times, width, height, bounds=bounds)
        features = {"inception": extractors.frames(frames), "i3d": extractors.clips(frames[None])}
        with tempfile.NamedTemporaryFile(dir=cache_dir, suffix=".npz.tmp", delete=False) as handle:
            np.savez_compressed(handle, **features, sampling=np.asarray(json.dumps(sampling, sort_keys=True)),
                                metadata=np.asarray(json.dumps(metadata, sort_keys=True)))
        os.chmod(handle.name, 0o644)  # NamedTemporaryFile creates 0600
        os.replace(handle.name, path)
        return {**features, "sampling": sampling}, state


# ---------------------------------------------------------------- distances


def feature_distance(real, fake, name: str) -> dict:
    """Fréchet distance via the public TorchMetrics custom-feature interface (float64, ddof=1, eps=0)."""
    arrays = [np.asarray(x, dtype=np.float64) for x in (real, fake)]
    if any(x.ndim != 2 or len(x) < 2 or not x.shape[1] or not np.isfinite(x).all() for x in arrays):
        raise ValueError("Fréchet distance needs at least two finite [N, D] samples per distribution")
    if arrays[0].shape[1] != arrays[1].shape[1]:
        raise ValueError("real and generated feature dimensions differ")
    torch, FrechetInceptionDistance = torchmetrics_backend()

    class CachedFeatures(torch.nn.Module):
        num_features = arrays[0].shape[1]

        def forward(self, features):
            return features

    metric = FrechetInceptionDistance(feature=CachedFeatures(), normalize=False).set_dtype(torch.float64)
    with torch.inference_mode():
        for values, is_real in zip(arrays, (True, False)):
            metric.update(torch.from_numpy(np.ascontiguousarray(values)), real=is_real)
        value = float(metric.compute().item())
    if not np.isfinite(value):
        raise FloatingPointError(f"non-finite {name.upper()} returned by TorchMetrics")
    return {name: value, "n_real": len(arrays[0]), "n_fake": len(arrays[1]), "feature_dim": arrays[0].shape[1]}


def frechet_distance_numpy(real, fake) -> float:
    """Reference implementation (SciPy sqrtm), kept for cross-checking the main Fréchet distance."""
    from scipy import linalg

    real, fake = (np.asarray(x, dtype=np.float64) for x in (real, fake))
    mu1, mu2 = real.mean(0), fake.mean(0)
    s1, s2 = np.cov(real, rowvar=False), np.cov(fake, rowvar=False)
    covmean = linalg.sqrtm(s1 @ s2)
    covmean = covmean.real if np.iscomplexobj(covmean) else covmean
    return float(((mu1 - mu2) ** 2).sum() + np.trace(s1) + np.trace(s2) - 2 * np.trace(covmean))


def distances(real: dict, fake: dict) -> dict:
    """FID on frame features and FVD on whole-segment I3D features."""
    result = {"fid": feature_distance(real["inception"], fake["inception"], "fid"),
              "fvd": feature_distance(real["i3d"], fake["i3d"], "fvd")}
    warnings = []
    for name in ("fid", "fvd"):
        value = result[name]
        if min(value["n_real"], value["n_fake"]) <= value["feature_dim"]:
            warnings.append(f"{name.upper()}: {min(value['n_real'], value['n_fake'])} samples <= "
                            f"{value['feature_dim']} feature dimensions; covariance is singular and the value is biased upwards")
    result["warnings"] = warnings
    return result


def _stack(items: list[dict], name: str) -> np.ndarray:
    return np.concatenate([item[name] for item in items])


def group_report(pairs: list[dict]) -> dict:
    """Pool feature samples of one agent (any subset of clips)."""
    cases = sorted({p["case"] for p in pairs})
    identities = [(p["case"], p.get("view"), p.get("segment")) for p in pairs]
    if len(set(identities)) != len(identities):
        raise ValueError("duplicate case/view/segment clip pair")
    if len(cases) < 2:
        raise ValueError("at least two independent cases are required for distribution scores")
    real = {k: _stack([p["reference"] for p in pairs], k) for k in ("inception", "i3d")}
    fake = {k: _stack([p["candidate"] for p in pairs], k) for k in ("inception", "i3d")}
    return {"n_cases": len(cases), "n_frames": len(real["inception"]), "n_clips": len(real["i3d"]),
            "n_fake_frames": len(fake["inception"]), "n_fake_clips": len(fake["i3d"]), **distances(real, fake)}


def pooled_report(pairs: list[dict], requested_cases: list[str] | None = None) -> dict:
    """Primary distribution of one agent/task: complete six-clip cases only."""
    required = {(view, segment) for view in VIEWS for segment in SEGMENTS}
    requested = set(requested_cases if requested_cases is not None else (p["case"] for p in pairs))
    by_case: dict[str, dict] = {case: {} for case in sorted(requested)}
    for pair in pairs:
        case, slot = pair["case"], (pair["view"], pair["segment"])
        if case not in requested or slot not in required:
            raise ValueError(f"unexpected pooled clip: {case}/{slot}")
        if slot in by_case[case]:
            raise ValueError(f"duplicate case/view/segment clip pair: {case}/{slot}")
        for kind in ("reference", "candidate"):
            if np.asarray(pair[kind]["i3d"]).shape[0] != 1:
                raise ValueError("each view/segment must contribute exactly one whole-segment I3D sample")
        by_case[case][slot] = pair
    complete = [case for case, slots in by_case.items() if set(slots) == required]
    excluded = [{"case": case, "reason": "incomplete_three_view_two_segment_bundle",
                 "missing_clips": [{"view": v, "segment": s} for v, s in sorted(required - set(slots))]}
                for case, slots in by_case.items() if set(slots) != required]
    included = [by_case[case][(v, s)] for case in complete for v in VIEWS for s in SEGMENTS]
    report: dict[str, Any] = {
        "aggregation": AGGREGATION, "cases": complete, "n_cases": len(complete),
        "n_requested_cases": len(requested), "n_requested_clips": len(requested) * CLIPS_PER_CASE,
        "n_clips": len(included), "n_excluded_cases": len(excluded), "excluded_cases": excluded,
    }
    if len(complete) < 2:
        return {**report, "status": "unavailable",
                "reason": "at least two cases with all six clip pairs are required for distribution scores"}
    try:
        report.update(group_report(included))
    except (ValueError, FloatingPointError) as exc:
        return {**report, "status": "error", "reason": str(exc)}
    report["status"] = "partial" if excluded else "ok"
    return report


def diagnostics(pairs: list[dict]) -> dict:
    """Per-view / per-segment distances (diagnostics only, never averaged into the primary result)."""
    out = {}
    for view in VIEWS:
        for segment in SEGMENTS:
            chosen = [p for p in pairs if p["view"] == view and p["segment"] == segment]
            try:
                report = group_report(chosen)
                out[f"{view}/{segment}"] = {"n_cases": report["n_cases"], "fid": report["fid"]["fid"],
                                            "fvd": report["fvd"]["fvd"]}
            except (ValueError, FloatingPointError) as exc:
                out[f"{view}/{segment}"] = {"status": "unavailable", "reason": str(exc)}
    return out


def protocol(config: FDConfig) -> dict:
    return {
        "version": VERSION,
        "config": asdict(config),
        "fid": "torch-fidelity InceptionV3 pool3 (2048-d) via torchmetrics, uint8 RGB, normalize=False, antialias=True; "
               "one vector per sampled frame",
        "fvd": "I3D TorchScript, float RGB [0,255], rescale+resize to 224x224, 400-d pre-softmax; one vector per "
               "whole temporal segment",
        "statistics": {"covariance_ddof": 1, "covariance_epsilon": 0.0, "dtype": "float64",
                       "implementation": "torchmetrics.image.fid.FrechetInceptionDistance"},
        "sampling": "shared duration T, fixed split at 4 s: [0,4) and [4,T); common 4 Hz grid; nearest frame inside "
                    "each segment; candidate pixel grid",
        "aggregation": "pool all 6 clips (3 views x 2 segments) of every complete case; incomplete cases excluded",
    }


def with_end(info: VideoInfo, end: float | None) -> VideoInfo:
    """Limit a video's duration to ``end`` (side renders carry the front pair's evaluation end)."""
    return info if end is None else replace(info, duration=min(info.duration, float(end)))
