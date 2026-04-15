#!/usr/bin/env python3
"""
Fast File Organizer – Hardware-Aware (v3.7)

Key additions in v3.7
---------------------
- Hardware/FS detection:
  * SSD vs HDD (Linux /sys/block/.../rotational), network FS (nfs, cifs/smb, sshfs, fuse.*).
  * GPU VRAM size and backend preference (CuPy > PyTorch).
- Auto-tuning (disable with --no-auto-tune):
  * Workers, I/O buffers for copy and hashing based on SSD/HDD/NAS.
  * GPU prefilter thresholds based on bucket sizes and available VRAM.
- Fast copy/move on same storage:
  * rename() -> reflink/clonefile (Linux FICLONE, macOS clonefile) -> copy_file_range -> sendfile -> buffered copy.

Includes robust multi-prefix cleanup:
  ["the_", "0069_", 
   "mafia_", "arhp_club_", "arhp_"]
and repeated stripping until clean before similarity and grouping.

Usage
-----
    python fast_file_organizer.py \
      --source /path/to/source --destination /path/to/dest \
      [--threshold 85] [--dry-run] [--prune-empty] \
      [--translate | --no-translate] \
      [--dedupe] [--dedupe-action report|move] [--duplicates-dir /path/to/dupes] \
      [--number-pad-width 4] \
      [--gpu-mode auto|on|off] [--gpu-backend auto|cupy|torch] \
      [--gpu-min-bucket 40] [--gpu-max-bucket 2000] [--gpu-prefilter 0.55] \
      [--max-workers N] [--verbose] [--dep-help] [--no-auto-tune]
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import logging
import os
import platform
import re
import shutil
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

# ---------------------------
# Configuration and backends
# ---------------------------

SUPPORTED_EXTENSIONS = {".pdf", ".epub", ".cbr", ".cbz", ".zip", ".rar"}

# Fuzzy similarity backend (RapidFuzz preferred)
try:
    from rapidfuzz import fuzz

    compare_similarity = lambda a, b: fuzz.token_set_ratio(a, b)  # 0..100
    SIM_BACKEND = "RapidFuzz token_set_ratio"
    HAVE_RAPIDFUZZ = True
except Exception:
    import difflib

    compare_similarity = (
        lambda a, b: difflib.SequenceMatcher(None, a, b).ratio() * 100.0
    )
    SIM_BACKEND = "difflib ratio"
    HAVE_RAPIDFUZZ = False

# Optional translation (off by default)
try:
    from googletrans import Translator  # type: ignore

    translator = Translator()
    HAVE_GOOGLETRANS = True
except Exception:
    translator = None
    HAVE_GOOGLETRANS = False

# Optional slugify for normalization
try:
    from slugify import slugify  # type: ignore

    HAVE_SLUGIFY = True
except Exception:
    HAVE_SLUGIFY = False

# Optional GPU prefilter via CuPy or PyTorch
try:
    import cupy as cp  # type: ignore

    HAVE_CUPY = True
except Exception:
    HAVE_CUPY = False

try:
    import torch  # type: ignore

    HAVE_TORCH = True
except Exception:
    HAVE_TORCH = False


# ---------------------------
# Logging
# ---------------------------

logger = logging.getLogger("fast_file_organizer")


def setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(level=level, format="%(levelname)s: %(message)s")


# ---------------------------
# Dependency hints
# ---------------------------


def print_dependency_hints() -> None:
    logger.info("Dependency check:")
    logger.info(
        f"  - rapidfuzz: {'OK' if HAVE_RAPIDFUZZ else 'MISSING (pip install rapidfuzz)'}"
    )
    logger.info(
        f"  - googletrans: {'OK' if HAVE_GOOGLETRANS else 'MISSING (pip install googletrans==4.0.0-rc1)'}"
    )
    logger.info(
        f"  - python-slugify: {'OK' if HAVE_SLUGIFY else 'MISSING (pip install python-slugify)'}"
    )
    if HAVE_CUPY:
        try:
            ndev = cp.cuda.runtime.getDeviceCount()  # type: ignore
            logger.info(f"  - CuPy: OK (devices: {ndev})")
        except Exception as e:
            logger.info(f"  - CuPy present but no active device ({e})")
    else:
        logger.info("  - CuPy: MISSING (optional for GPU prefilter)")
    if HAVE_TORCH:
        devs = []
        try:
            if torch.cuda.is_available():
                devs.append("CUDA")
        except Exception:
            pass
        try:
            if hasattr(torch, "xpu") and torch.xpu.is_available():  # type: ignore
                devs.append("Intel XPU")
        except Exception:
            pass
        try:
            if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():  # type: ignore
                devs.append("Apple MPS")
        except Exception:
            pass
        logger.info(f"  - PyTorch: OK ({', '.join(devs) if devs else 'CPU-only'})")
    else:
        logger.info("  - PyTorch: MISSING (optional for GPU prefilter)")


# ---------------------------
# Platform / hardware detection
# ---------------------------


@dataclass
class HWProfile:
    os_name: str
    cpu_count: int
    ssd: Optional[bool]  # True=SSD, False=HDD, None=unknown
    network_fs: bool
    gpu_backend: Optional[str]  # 'cupy' | 'torch' | None
    gpu_vram_bytes: int
    device_count: int


def _ismount(p: Path) -> bool:
    try:
        return p.is_mount()
    except Exception:
        return os.path.ismount(str(p))


def _find_mount_point(p: Path) -> Path:
    p = p.resolve()
    while not _ismount(p):
        parent = p.parent
        if parent == p:
            break
        p = parent
    return p


def _parse_proc_mounts() -> List[Tuple[str, str, str]]:
    mounts = []
    try:
        with open("/proc/mounts", "r") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 3:
                    src, mnt, fstype = parts[0], parts[1], parts[2]
                    mounts.append((src, mnt, fstype))
    except Exception:
        pass
    return mounts


def _block_base_from_dev(dev: str) -> Optional[str]:
    # /dev/sda1 -> sda ; /dev/nvme0n1p1 -> nvme0n1 ; /dev/mmcblk0p1 -> mmcblk0
    if not dev.startswith("/dev/"):
        return None
    name = os.path.basename(dev)
    # nvme: nvme0n1p1 -> nvme0n1
    if name.startswith("nvme"):
        m = re.match(r"(nvme\d+n\d+)", name)
        return m.group(1) if m else name
    # mmcblk: mmcblk0p1 -> mmcblk0
    if name.startswith("mmcblk"):
        m = re.match(r"(mmcblk\d+)", name)
        return m.group(1) if m else name
    # sdX, vdX, hdX: strip trailing partition digits
    return re.sub(r"\d+$", "", name)


def _linux_detect_storage(path: Path) -> Tuple[Optional[bool], bool]:
    """
    Returns (ssd, network_fs)
    """
    mounts = _parse_proc_mounts()
    if not mounts:
        return (None, False)
    mount_point = _find_mount_point(path)
    mnt = str(mount_point)
    # find matching mount
    src_dev, fstype = None, None
    for src, m, fs in mounts:
        if m == mnt:
            src_dev, fstype = src, fs
            break
    network_fs = False
    if fstype:
        fs_low = fstype.lower()
        if (
            fs_low.startswith("nfs")
            or fs_low in ("cifs", "smbfs", "afpfs")
            or fs_low.startswith("fuse")
        ):
            network_fs = True
    # rotational detection
    ssd = None
    base = _block_base_from_dev(src_dev or "")
    if base:
        rot_file = Path(f"/sys/block/{base}/queue/rotational")
        try:
            with open(rot_file, "r") as f:
                val = f.read().strip()
                if val in ("0", "1"):
                    ssd = val == "0"
        except Exception:
            pass
    return (ssd, network_fs)


def _torch_best_device() -> Optional[str]:
    try:
        if torch.cuda.is_available():
            return "cuda"
    except Exception:
        pass
    try:
        if hasattr(torch, "xpu") and torch.xpu.is_available():  # type: ignore
            return "xpu"
    except Exception:
        pass
    try:
        if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():  # type: ignore
            return "mps"
    except Exception:
        pass
    return None


def detect_hardware(source_dir: Path) -> HWProfile:
    os_name = platform.system().lower()
    cpu_count = os.cpu_count() or 4

    # Storage detection
    ssd, network_fs = (None, False)
    if os_name == "linux":
        ssd, network_fs = _linux_detect_storage(source_dir)
    # macOS & Windows: leave ssd=None (unknown), network_fs best-effort later if needed

    # GPU detection preference
    backend = None
    vram = 0
    ndev = 0
    if HAVE_CUPY:
        try:
            ndev = cp.cuda.runtime.getDeviceCount()  # type: ignore
            if ndev > 0:
                backend = "cupy"
                # simple: take device 0 VRAM
                props = cp.cuda.runtime.getDeviceProperties(0)  # type: ignore
                vram = int(props.get("totalGlobalMem", 0))
        except Exception:
            pass
    if backend is None and HAVE_TORCH:
        dev = _torch_best_device()
        if dev in ("cuda", "xpu", "mps"):
            backend = "torch"
            try:
                if dev == "cuda":
                    n = torch.cuda.device_count()
                    ndev = n
                    props = torch.cuda.get_device_properties(0)
                    vram = int(props.total_memory)
                else:
                    ndev = 1
                    vram = 8 * (1024**3)  # heuristic for non-CUDA backends
            except Exception:
                ndev = 1

    return HWProfile(
        os_name=os_name,
        cpu_count=cpu_count,
        ssd=ssd,
        network_fs=network_fs,
        gpu_backend=backend,
        gpu_vram_bytes=vram,
        device_count=ndev,
    )


# ---------------------------
# Translation helper (robust)
# ---------------------------

import inspect


async def _maybe_await(coro):
    if inspect.isawaitable(coro):
        return await coro
    return coro


def _run_awaitable(result):
    if not inspect.isawaitable(result):
        return result
    try:
        return asyncio.run(_maybe_await(result))
    except RuntimeError:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            return result
        else:
            return loop.run_until_complete(_maybe_await(result))


def safe_translate_to_en(text: str) -> str:
    if translator is None:
        return text
    try:
        result = translator.translate(text, dest="en")
        result = _run_awaitable(result)
        if inspect.isawaitable(result):
            return text
        if isinstance(result, str):
            return result
        if hasattr(result, "text") and isinstance(result.text, str):
            return result.text
        return text
    except Exception:
        return text


# ---------------------------
# Prefix cleanup, normalization, padding
# ---------------------------

NOISY_PREFIXES = [
    "0069_",
    "mafia_",
    "the_",
    "arhp_club_",
    "arhp_",
]

_CHAPTER_PREFIX = re.compile(r"^(?:chapter|chap|c)\s*\d+_?", re.I)


def strip_all_prefixes(s: str) -> str:
    while True:
        new = _CHAPTER_PREFIX.sub("", s)
        if new == s:
            break
        s = new
    changed = True
    while changed and s:
        changed = False
        low = s.lower()
        for pref in NOISY_PREFIXES:
            if low.startswith(pref):
                s = s[len(pref) :]
                changed = True
                break
    return s


def pad_numbers(text: str, width: int) -> str:
    def repl(m):
        t = m.group(0)
        return t if len(t) >= width else t.zfill(width)

    return re.sub(r"\d+", repl, text)


def normalize_text(text: str, translate: bool = False, pad_width: int = 4) -> str:
    text = strip_all_prefixes(text)
    if translate and not text.isascii():
        text = safe_translate_to_en(text)
    if HAVE_SLUGIFY:
        base = slugify(text, separator="_")
    else:
        t = text.lower()
        t = re.sub(r"[^\w\s-]+", " ", t)
        t = re.sub(r"[\s~\-]+", "_", t)
        t = re.sub(r"_+", "_", t)
        base = t.strip("_")
    base = pad_numbers(base, pad_width).strip("_")
    return base or f"file_{'0'*pad_width}"


def generate_unique_filename(target_dir: Path, base: str, ext: str) -> str:
    candidate = f"{base}{ext.lower()}"
    count = 1
    while (target_dir / candidate).exists():
        candidate = f"{base}_{count}{ext.lower()}"
        count += 1
    return candidate


# ---------------------------
# Hashing and dedupe
# ---------------------------


def compute_md5(file_path: Path, chunk_size: int = 4 * 1024 * 1024) -> str:
    md5 = hashlib.md5()
    try:
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(chunk_size), b""):
                md5.update(chunk)
        return md5.hexdigest()
    except Exception as e:
        logger.warning(f"MD5 error for {file_path}: {e}")
        return ""


def group_by_size(files: Sequence[Path]) -> Dict[int, List[Path]]:
    by_size: Dict[int, List[Path]] = defaultdict(list)
    for f in files:
        try:
            by_size[f.stat().st_size].append(f)
        except Exception:
            pass
    return {s: flist for s, flist in by_size.items() if len(flist) > 1}


def group_files_by_md5(
    files: Sequence[Path], max_workers: Optional[int], chunk_size: int
) -> Dict[str, List[Path]]:
    md5_dict: Dict[str, List[Path]] = defaultdict(list)
    with ProcessPoolExecutor(max_workers=max_workers or os.cpu_count() or 1) as ex:
        future_to_file = {ex.submit(compute_md5, f, chunk_size): f for f in files}
        for fut in as_completed(future_to_file):
            file = future_to_file[fut]
            md5 = fut.result()
            if md5:
                md5_dict[md5].append(file)
    return {h: paths for h, paths in md5_dict.items() if len(paths) > 1}


# ---------------------------
# Group label construction
# ---------------------------

UNWANTED_POSTFIXES = ("_epub", "_pdf", "_cbr", "_cbz")


def get_group_label(norm_names: Sequence[str]) -> str:
    split_names = [name.split("_") for name in norm_names if name]
    if not split_names:
        return "Ungrouped"
    common = set(split_names[0])
    for words in split_names[1:]:
        common &= set(words)
    ordered_common = [w for w in split_names[0] if w in common]
    label = "_".join(ordered_common) if ordered_common else split_names[0][0]
    low = label.lower()
    for pf in UNWANTED_POSTFIXES:
        if low.endswith(pf):
            label = label[: -len(pf)]
            break
    if not any(ch.isalpha() for ch in label):
        return "Ungrouped"
    return label.strip("_") or "Ungrouped"


# ---------------------------
# Fuzzy grouping with bucketing (+ optional GPU prefilter)
# ---------------------------


def bucket_key(name: str) -> str:
    tokens = name.split("_")
    return "_".join(tokens[:2]) if len(tokens) >= 2 else (tokens[0] if tokens else name)


def _iter_ngrams(s: str, n: int = 3) -> List[str]:
    t = f"^{s}$" if len(s) >= n else s
    return [t[i : i + n] for i in range(max(1, len(t) - n + 1))]


def _hash_ngram(ng: str, dim: int) -> int:
    h = 2166136261
    for ch in ng:
        h ^= ord(ch)
        h = (h * 16777619) & 0xFFFFFFFF
    return h % dim


def _build_ngram_matrix(names: List[str], dim: int, n: int):
    import numpy as np

    X = np.zeros((len(names), dim), dtype=np.float32)
    for i, s in enumerate(names):
        for ng in _iter_ngrams(s, n=n):
            idx = _hash_ngram(ng, dim)
            X[i, idx] += 1.0
    norms = np.linalg.norm(X, axis=1, keepdims=True) + 1e-8
    X = X / norms
    return X


def _torch_best_device() -> Optional[str]:
    # re-export to avoid refactor
    return globals().get("_torch_best_device", lambda: None)()


def _gpu_prefilter_candidates_cupy(
    names: List[str], dim: int, n: int, cutoff: float
) -> List[Tuple[int, int]]:
    X = _build_ngram_matrix(names, dim, n)
    Xg = cp.asarray(X)  # type: ignore
    S = Xg @ Xg.T
    tri_i, tri_j = cp.triu_indices(Xg.shape[0], k=1)
    vals = S[tri_i, tri_j]
    sel = cp.where(vals >= cutoff)[0]
    ii = tri_i[sel].get()
    jj = tri_j[sel].get()
    return list(zip(ii.tolist(), jj.tolist()))


def _gpu_prefilter_candidates_torch(
    names: List[str], dim: int, n: int, cutoff: float
) -> List[Tuple[int, int]]:
    import numpy as np

    device = _torch_best_device()
    if device is None:
        return []
    X = _build_ngram_matrix(names, dim, n)
    Xg = torch.from_numpy(X).to(device=device, dtype=torch.float32)  # type: ignore
    S = Xg @ Xg.T
    m = Xg.shape[0]
    tri_i, tri_j = torch.triu_indices(m, m, offset=1, device=S.device)  # type: ignore
    vals = S[tri_i, tri_j]
    mask = vals >= cutoff
    ii = tri_i[mask].to("cpu").numpy()
    jj = tri_j[mask].to("cpu").numpy()
    return list(zip(ii.tolist(), jj.tolist()))


def group_files_by_similarity(
    files: Sequence[Path],
    threshold: int,
    translate: bool,
    pad_width: int,
    gpu_mode: str,
    gpu_backend: str,
    gpu_min_bucket: int,
    gpu_max_bucket: int,
    gpu_prefilter_cutoff: float,
) -> List[Tuple[List[Path], List[str]]]:
    normalized_names = [
        normalize_text(f.stem, translate=translate, pad_width=pad_width) for f in files
    ]
    buckets: Dict[str, List[Tuple[int, Path, str]]] = defaultdict(list)
    for idx, (f, n) in enumerate(zip(files, normalized_names)):
        buckets[bucket_key(n)].append((idx, f, n))

    # Decide backend
    use_gpu = gpu_mode in ("auto", "on")
    backend = None
    if use_gpu:
        if gpu_backend in ("auto", "cupy") and HAVE_CUPY:
            try:
                ndev = cp.cuda.runtime.getDeviceCount()  # type: ignore
                if ndev > 0:
                    backend = "cupy"
            except Exception:
                pass
        if backend is None and gpu_backend in ("auto", "torch") and HAVE_TORCH:
            if _torch_best_device() is not None:
                backend = "torch"

    if use_gpu and backend:
        logger.info(f"GPU prefilter enabled (backend: {backend}).")
    elif use_gpu:
        logger.info(
            "GPU prefilter requested, but no compatible backend available; continuing on CPU."
        )

    result: List[Tuple[List[Path], List[str]]] = []

    for bucket, items in buckets.items():
        m = len(items)
        if m == 1:
            idx, f, n = items[0]
            result.append(([f], [n]))
            continue

        parent = list(range(m))
        rank = [0] * m

        def find(i: int) -> int:
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        def union(i: int, j: int) -> None:
            ri, rj = find(i), find(j)
            if ri == rj:
                return
            if rank[ri] < rank[rj]:
                parent[ri] = rj
            elif rank[ri] > rank[rj]:
                parent[rj] = ri
            else:
                parent[rj] = ri
                rank[ri] += 1

        names = [it[2] for it in items]

        attempt_gpu = (backend is not None) and (gpu_min_bucket <= m <= gpu_max_bucket)
        candidates: List[Tuple[int, int]] = []

        if attempt_gpu:
            try:
                if backend == "cupy":
                    candidates = _gpu_prefilter_candidates_cupy(
                        names, dim=2048, n=3, cutoff=gpu_prefilter_cutoff
                    )
                elif backend == "torch":
                    candidates = _gpu_prefilter_candidates_torch(
                        names, dim=2048, n=3, cutoff=gpu_prefilter_cutoff
                    )
                logger.debug(
                    f"GPU prefilter in bucket '{bucket}': {len(candidates)} candidate pairs (of {m*(m-1)//2})."
                )
            except Exception as e:
                logger.debug(
                    f"GPU prefilter failed or unavailable; falling back. Reason: {e}"
                )
                candidates = []

        if candidates:
            for i, j in candidates:
                ni = names[i]
                nj = names[j]
                sim = compare_similarity(ni, nj)
                if sim >= threshold:
                    union(i, j)
        else:
            for i in range(m):
                ni = names[i]
                for j in range(i + 1, m):
                    nj = names[j]
                    sim = compare_similarity(ni, nj)
                    if sim >= threshold:
                        union(i, j)

        clusters: Dict[int, Tuple[List[Path], List[str]]] = {}
        for i, (_, f, n) in enumerate(items):
            r = find(i)
            files_list, names_list = clusters.get(r, ([], []))
            files_list.append(f)
            names_list.append(n)
            clusters[r] = (files_list, names_list)

        result.extend(clusters.values())

    return result


# ---------------------------
# Fast copy/move with cross-device detection and reflink/zero-copy
# ---------------------------


def same_device(a: Path, b: Path) -> bool:
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except Exception:
        return a.anchor == b.anchor


def _try_reflink_linux(src: Path, dst: Path) -> bool:
    # FICLONE ioctl
    try:
        import fcntl  # type: ignore

        FICLONE = 0x40049409
        with open(src, "rb") as s, open(dst, "wb") as d:
            fcntl.ioctl(d.fileno(), FICLONE, s.fileno())
        return True
    except Exception:
        return False


def _try_clonefile_macos(src: Path, dst: Path) -> bool:
    try:
        from ctypes import c_char_p, c_int, cdll

        libc = cdll.LoadLibrary("libSystem.dylib")
        clonefile = libc.clonefile
        clonefile.argtypes = [c_char_p, c_char_p, c_int]
        clonefile.restype = c_int
        res = clonefile(bytes(str(src), "utf-8"), bytes(str(dst), "utf-8"), 0)
        return res == 0
    except Exception:
        return False


def _copy_via_copy_file_range(src: Path, dst: Path, bufsize: int) -> bool:
    try:
        if not hasattr(os, "copy_file_range"):
            return False
        total = 0
        size = os.stat(src).st_size
        with open(src, "rb") as s, open(dst, "wb") as d:
            while total < size:
                n = os.copy_file_range(
                    s.fileno(), d.fileno(), min(bufsize, size - total)
                )
                if not n:
                    break
                total += n
        if total < size:
            return False
        shutil.copystat(src, dst, follow_symlinks=True)
        return True
    except Exception:
        return False


def _copy_via_sendfile(src: Path, dst: Path, bufsize: int) -> bool:
    try:
        if not hasattr(os, "sendfile"):
            return False
        total = 0
        size = os.stat(src).st_size
        with open(src, "rb") as s, open(dst, "wb") as d:
            outfd = d.fileno()
            infd = s.fileno()
            while total < size:
                n = os.sendfile(outfd, infd, total, min(bufsize, size - total))
                if n == 0:
                    break
                total += n
        if total < size:
            return False
        shutil.copystat(src, dst, follow_symlinks=True)
        return True
    except Exception:
        return False


def _copy_buffered(src: Path, dst: Path, bufsize: int) -> bool:
    try:
        with open(src, "rb", buffering=0) as s, open(dst, "wb", buffering=0) as d:
            shutil.copyfileobj(s, d, length=bufsize)
        shutil.copystat(src, dst, follow_symlinks=True)
        return True
    except Exception:
        return False


def fast_copy(src: Path, dst: Path, os_name: str, bufsize: int) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)

    # Try platform clone/reflink
    if os_name == "linux":
        if _try_reflink_linux(src, dst):
            return
        if _copy_via_copy_file_range(src, dst, bufsize):
            return
        if _copy_via_sendfile(src, dst, bufsize):
            return
    elif os_name == "darwin":  # macOS
        if _try_clonefile_macos(src, dst):
            return
        if _copy_via_sendfile(src, dst, bufsize):
            return
    else:
        # Windows & others: rely on copy2 (which is quite optimized on Windows)
        pass

    # Fallback buffered copy (large buffer tuned by auto-tune)
    if not _copy_buffered(src, dst, bufsize):
        shutil.copy2(src, dst)


def fast_move(src: Path, dst: Path, os_name: str, bufsize: int) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dst)  # atomic rename if same filesystem
        return
    except OSError:
        # cross-device or other: try fast cloning/copy path
        fast_copy(src, dst, os_name, bufsize)
        try:
            os.unlink(src)
        except Exception as e:
            logger.warning(f"Failed to remove source after copy: {src} ({e})")


# ---------------------------
# Move/rename per group
# ---------------------------


def process_group(
    group_tuple: Tuple[List[Path], List[str]],
    dest_dir: Path,
    translate: bool,
    pad_width: int,
    os_name: str,
    io_bufsize: int,
    dry_run: bool,
) -> str:
    files, norm_names = group_tuple
    if len(files) < 2:
        return ""

    label = get_group_label(norm_names)
    dir_name = normalize_text(label, translate=False, pad_width=pad_width)
    if not dir_name or dir_name.startswith("file_"):
        dir_name = "Ungrouped"

    target_dir = dest_dir / dir_name
    planned = []

    for file in files:
        base_norm = normalize_text(file.stem, translate=translate, pad_width=pad_width)
        new_name = generate_unique_filename(target_dir, base_norm, file.suffix)
        planned.append((file, target_dir / new_name))

    if dry_run:
        return f"[DRY-RUN] {dir_name}: {len(files)} files would be moved"

    count = 0
    for src, dst in planned:
        try:
            fast_move(src, dst, os_name=os_name, bufsize=io_bufsize)
            count += 1
        except Exception as e:
            logger.warning(f"Move failed {src} -> {dst}: {e}")

    return f"{dir_name}: {count} files moved"


# ---------------------------
# Empty directory pruning
# ---------------------------


def remove_empty_directories(src_dir: Path) -> None:
    for root, dirs, files in os.walk(src_dir, topdown=False):
        for d in dirs:
            p = Path(root) / d
            try:
                if not any(p.iterdir()):
                    p.rmdir()
                    logger.info(f"Removed empty directory: {p}")
            except Exception:
                pass


# ---------------------------
# Auto-tuning (workers, buffers, GPU)
# ---------------------------


@dataclass
class TuneProfile:
    workers: int
    hash_chunk: int
    io_bufsize: int
    gpu_backend: str
    gpu_mode: str
    gpu_min_bucket: int
    gpu_max_bucket: int
    gpu_prefilter: float


def recommend_tuning(
    hw: HWProfile,
    user_workers: Optional[int],
    user_gpu_mode: str,
    user_gpu_backend: str,
    user_gpu_min: int,
    user_gpu_max: int,
    user_gpu_pref: float,
    auto_tune: bool,
) -> TuneProfile:
    # Defaults
    workers = user_workers or max(4, min(32, (hw.cpu_count or 4) + 4))
    hash_chunk = 4 * 1024 * 1024
    io_bufsize = 8 * 1024 * 1024

    gpu_backend = user_gpu_backend
    gpu_mode = user_gpu_mode
    gpu_min_bucket = user_gpu_min
    gpu_max_bucket = user_gpu_max
    gpu_prefilter = user_gpu_pref

    if not auto_tune:
        return TuneProfile(
            workers,
            hash_chunk,
            io_bufsize,
            gpu_backend,
            gpu_mode,
            gpu_min_bucket,
            gpu_max_bucket,
            gpu_prefilter,
        )

    # Storage-aware tuning
    if hw.network_fs:
        # NAS/Network: fewer workers, moderate buffers to avoid latency amplification
        if not user_workers:
            workers = max(2, min(8, (hw.cpu_count // 2) or 2))
        io_bufsize = 2 * 1024 * 1024
        hash_chunk = 2 * 1024 * 1024
    else:
        if hw.ssd is True:
            if not user_workers:
                workers = max(6, min(48, (hw.cpu_count + 8)))
            io_bufsize = 8 * 1024 * 1024
            hash_chunk = 8 * 1024 * 1024
        elif hw.ssd is False:  # HDD
            if not user_workers:
                workers = max(2, min(12, max(4, hw.cpu_count // 2)))
            io_bufsize = 1 * 1024 * 1024
            hash_chunk = 1 * 1024 * 1024
        else:  # unknown
            if not user_workers:
                workers = max(4, min(24, (hw.cpu_count + 4)))
            io_bufsize = 4 * 1024 * 1024
            hash_chunk = 4 * 1024 * 1024

    # GPU-aware tuning
    if user_gpu_mode == "off":
        gpu_mode = "off"
        gpu_backend = user_gpu_backend if user_gpu_backend != "auto" else "auto"
    else:
        if hw.gpu_backend:
            gpu_mode = "on" if user_gpu_mode in ("auto", "on") else user_gpu_mode
            if user_gpu_backend == "auto":
                gpu_backend = hw.gpu_backend
            # Adjust bucket ranges by VRAM (conservative)
            vram_gb = max(1, hw.gpu_vram_bytes // (1024**3)) if hw.gpu_vram_bytes else 4
            # Allow larger buckets on bigger VRAM
            gpu_min_bucket = min(user_gpu_min, 30)
            gpu_max_bucket = max(user_gpu_max, 800 * vram_gb)  # e.g., 6GB -> 4800
            # Prefilter cutoff slightly lower for GPU to catch more candidates
            gpu_prefilter = min(user_gpu_pref, 0.60)
        else:
            gpu_mode = "off"
            gpu_backend = "auto"

    return TuneProfile(
        workers,
        hash_chunk,
        io_bufsize,
        gpu_backend,
        gpu_mode,
        gpu_min_bucket,
        gpu_max_bucket,
        gpu_prefilter,
    )


def log_tuning(hw: HWProfile, tune: TuneProfile) -> None:
    ssd_str = "SSD" if hw.ssd is True else ("HDD" if hw.ssd is False else "Unknown")
    gpu_str = (
        f"{hw.gpu_backend or 'none'} ({hw.device_count} device(s), ~{hw.gpu_vram_bytes//(1024**3)}GB)"
        if hw.gpu_backend
        else "none"
    )
    logger.info(
        f"Hardware: OS={hw.os_name}, CPU={hw.cpu_count}, Storage={ssd_str}, NetworkFS={hw.network_fs}, GPU={gpu_str}"
    )
    logger.info(
        f"Auto-tune: workers={tune.workers}, io_buf={tune.io_bufsize//(1024**2)}MB, md5_chunk={tune.hash_chunk//(1024**2)}MB, "
        f"gpu_mode={tune.gpu_mode}, gpu_backend={tune.gpu_backend}, bucket=[{tune.gpu_min_bucket}-{tune.gpu_max_bucket}], prefilter={tune.gpu_prefilter}"
    )


# ---------------------------
# Workers and CLI
# ---------------------------


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Organize PDF/EPUB/CBR/CBZ/ZIP/RAR files into groups by fuzzy-similar names."
    )
    p.add_argument(
        "--source", required=True, type=Path, help="Source directory to scan."
    )
    p.add_argument(
        "--destination",
        required=True,
        type=Path,
        help="Destination directory for organized files.",
    )
    p.add_argument(
        "--threshold",
        type=int,
        default=85,
        help="Similarity threshold (0-100). Default: 85",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be moved without making changes.",
    )
    p.add_argument(
        "--prune-empty",
        action="store_true",
        help="Remove empty directories from source after moving.",
    )
    # Translation control
    tg = p.add_mutually_exclusive_group()
    tg.add_argument(
        "--translate",
        action="store_true",
        help="Translate non-ASCII names to English (if available).",
    )
    tg.add_argument(
        "--no-translate", action="store_true", help="Disable translation explicitly."
    )
    # Dedupe
    p.add_argument(
        "--dedupe", action="store_true", help="Detect duplicates by size and MD5."
    )
    p.add_argument(
        "--dedupe-action",
        choices=["report", "move"],
        default="report",
        help="What to do with duplicates (default: report). 'move' keeps one copy, moves others.",
    )
    p.add_argument(
        "--duplicates-dir",
        type=Path,
        default=None,
        help="Directory to move duplicate copies to (default: DESTINATION/Duplicates).",
    )
    # Number padding
    p.add_argument(
        "--number-pad-width",
        type=int,
        default=4,
        help="Zero-pad numeric sequences to this width (default: 4).",
    )
    # GPU controls
    p.add_argument(
        "--gpu-mode",
        choices=["auto", "on", "off"],
        default="auto",
        help="Use GPU prefilter if available (default: auto).",
    )
    p.add_argument(
        "--gpu-backend",
        choices=["auto", "cupy", "torch"],
        default="auto",
        help="Preferred GPU backend (default: auto).",
    )
    p.add_argument(
        "--gpu-min-bucket",
        type=int,
        default=40,
        help="Min bucket size to trigger GPU prefilter (default: 40).",
    )
    p.add_argument(
        "--gpu-max-bucket",
        type=int,
        default=2000,
        help="Max bucket size to allow GPU prefilter (default: 2000).",
    )
    p.add_argument(
        "--gpu-prefilter",
        type=float,
        default=0.55,
        help="Cosine similarity cutoff (0..1) for GPU prefilter (default: 0.55).",
    )
    # Workers and logging
    p.add_argument(
        "--max-workers",
        type=int,
        default=None,
        help="Max workers for parallel tasks (default: auto).",
    )
    p.add_argument("--verbose", action="store_true", help="Verbose logging.")
    # Tuning on/off
    p.add_argument(
        "--no-auto-tune",
        action="store_true",
        help="Disable hardware-based auto-tuning.",
    )
    # Dependency help
    p.add_argument(
        "--dep-help",
        action="store_true",
        help="Print install suggestions for optional packages and exit.",
    )
    return p.parse_args()


# ---------------------------
# Main
# ---------------------------


def is_subpath(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except Exception:
        return False


def main() -> None:
    args = parse_args()
    setup_logging(args.verbose)

    print_dependency_hints()
    if args.dep_help:
        return

    source_dir = args.source.resolve()
    dest_dir = args.destination.resolve()

    if not source_dir.is_dir():
        logger.error(f"Source directory does not exist: {source_dir}")
        return

    if (
        source_dir == dest_dir
        or is_subpath(dest_dir, source_dir)
        or is_subpath(source_dir, dest_dir)
    ):
        logger.error(
            "Invalid layout: source and destination must not be the same or nested within each other."
        )
        return

    use_translate = bool(args.translate and not args.no_translate)
    if use_translate and translator is None:
        logger.warning(
            "Translation requested but translator not available. Proceeding without translation."
        )
        use_translate = False

    # Detect hardware and compute tuning
    hw = detect_hardware(source_dir)
    tune = recommend_tuning(
        hw=hw,
        user_workers=args.max_workers,
        user_gpu_mode=args.gpu_mode,
        user_gpu_backend=args.gpu_backend,
        user_gpu_min=args.gpu_min_bucket,
        user_gpu_max=args.gpu_max_bucket,
        user_gpu_pref=args.gpu_prefilter,
        auto_tune=not args.no_auto_tune,
    )
    log_tuning(hw, tune)

    # Gather files
    files = [
        p
        for p in source_dir.rglob("*")
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
    ]
    if not files:
        logger.info("No matching files found.")
        return

    logger.info(f"Found {len(files)} files to process.")
    logger.info(
        f"Grouping files using {SIM_BACKEND} at {args.threshold}% similarity..."
    )

    # Optional dedupe
    if args.dedupe:
        logger.info("Scanning for duplicates (size-first, then MD5)...")
        sized = group_by_size(files)
        candidates = [f for group in sized.values() for f in group]
        logger.info(f"Duplicate candidates by size: {len(candidates)}")
        hashes = group_files_by_md5(
            candidates, max_workers=tune.workers, chunk_size=tune.hash_chunk
        )
        dup_groups = list(hashes.values())
        total_dups = sum(len(g) - 1 for g in dup_groups)
        logger.info(
            f"Found {len(dup_groups)} duplicate hash groups ({total_dups} duplicate files)."
        )

        if args.dedupe_action == "move" and dup_groups:
            dup_dir = args.duplicates_dir or (dest_dir / "Duplicates")
            if args.dry_run:
                logger.info(f"[DRY-RUN] Would move duplicates to: {dup_dir}")
            else:
                dup_dir.mkdir(parents=True, exist_ok=True)

            moves = 0
            for group in dup_groups:
                keep = group[0]
                for dup in group[1:]:
                    base_norm = normalize_text(
                        dup.stem,
                        translate=use_translate,
                        pad_width=args.number_pad_width,
                    )
                    new_name = generate_unique_filename(dup_dir, base_norm, dup.suffix)
                    if args.dry_run:
                        logger.debug(
                            f"[DRY-RUN] Move duplicate {dup} -> {dup_dir / new_name}"
                        )
                        moves += 1
                    else:
                        try:
                            fast_move(
                                dup,
                                dup_dir / new_name,
                                os_name=hw.os_name,
                                bufsize=tune.io_bufsize,
                            )
                            moves += 1
                        except Exception as e:
                            logger.warning(f"Failed moving duplicate {dup}: {e}")
            logger.info(
                f"{'[DRY-RUN] ' if args.dry_run else ''}Moved {moves} duplicate files."
            )
        elif args.dedupe_action == "report" and dup_groups:
            limit = 10
            for i, group in enumerate(dup_groups[:limit], 1):
                logger.info(f"Duplicate group #{i}:")
                for pth in group:
                    logger.info(f"  - {pth}")
            if len(dup_groups) > limit:
                logger.info(f"... and {len(dup_groups) - limit} more duplicate groups.")
        # Refresh files (some may have moved)
        files = [
            p
            for p in source_dir.rglob("*")
            if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
        ]

    # Group by similarity
    groups = group_files_by_similarity(
        files=files,
        threshold=args.threshold,
        translate=use_translate,
        pad_width=args.number_pad_width,
        gpu_mode=tune.gpu_mode,
        gpu_backend=tune.gpu_backend,
        gpu_min_bucket=tune.gpu_min_bucket,
        gpu_max_bucket=tune.gpu_max_bucket,
        gpu_prefilter_cutoff=tune.gpu_prefilter,
    )
    logger.info(f"Formed {len(groups)} preliminary groups.")
    groups = [g for g in groups if len(g[0]) >= 2]
    logger.info(f"Processing {len(groups)} groups (ignoring singletons).")

    # Move using ThreadPool (I/O bound), tuned workers if not set by user
    workers = tune.workers
    processed = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = [
            ex.submit(
                process_group,
                g,
                dest_dir,
                use_translate,
                args.number_pad_width,
                hw.os_name,
                tune.io_bufsize,
                args.dry_run,
            )
            for g in groups
        ]
        for fut in as_completed(futures):
            processed += 1
            try:
                msg = fut.result()
                if msg:
                    logger.info(msg)
            except Exception as e:
                logger.warning(f"Group processing error: {e}")
            if processed % 5 == 0 or processed == len(futures):
                logger.debug(f"Progress: {processed}/{len(futures)} groups")

    if args.prune_empty:
        logger.info("Pruning empty directories from source...")
        if args.dry_run:
            logger.info("[DRY-RUN] Skipping actual pruning.")
        else:
            remove_empty_directories(source_dir)

    logger.info("Operation complete.")


if __name__ == "__main__":
    main()
