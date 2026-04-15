#!/usr/bin/env python3
"""
Fast File Organizer – Word-Based Grouping (v3.3)
================================================

Key features
------------
- Robust translation handling (avoids "'coroutine' object has no attribute 'text'").
- Optional English translation (off by default), graceful fallback on errors.
- Zero-padding of numeric sequences for natural sorting (configurable width).
- Fuzzy grouping via RapidFuzz (fallback to difflib).
- Bucketing + union-find to scale grouping.
- Optional GPU prefilter for large buckets using CuPy or PyTorch (CUDA/ROCm/Intel XPU/MPS).
- Explicit removal of noisy prefixes, including "arhp_club_".
- Dedupe by size then MD5 (optional).
- Dependency hints: prints how to install missing optional packages.
- Safer moves, dry-run, verbose logging.

Usage
-----
    python fast_file_organizer.py \
        --source /path/to/source --destination /path/to/dest \
        [--threshold 85] [--dry-run] [--prune-empty] \
        [--translate | --no-translate] \
        [--dedupe] [--dedupe-action report|move] [--duplicates-dir /path/to/dupes] \
        [--number-pad-width 4] \
        [--gpu-mode auto|on|off] [--gpu-backend auto|cupy|torch] \
        [--gpu-min-bucket 40] [--gpu-max-bucket 1500] [--gpu-prefilter 0.55] \
        [--max-workers N] [--verbose] [--dep-help]

Supported extensions: .pdf, .epub, .cbr, .cbz, .zip, .rar
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import inspect
import logging
import os
import re
import shutil
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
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

# Optional translation (controlled by --translate / --no-translate)
try:
    from googletrans import Translator  # type: ignore

    translator = Translator()
    HAVE_GOOGLETRANS = True
except Exception:
    translator = None
    HAVE_GOOGLETRANS = False

# Optional slugify for normalization (preferred)
try:
    from slugify import slugify  # type: ignore

    HAVE_SLUGIFY = True
except Exception:
    HAVE_SLUGIFY = False

# Optional GPU prefilter via CuPy
try:
    import cupy as cp  # type: ignore

    HAVE_CUPY = True
except Exception:
    HAVE_CUPY = False

# Optional GPU prefilter via PyTorch (CUDA/ROCm/Apple MPS/Intel XPU)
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
    """
    Print install suggestions for missing optional packages to improve speed/features.
    """
    logger.info("Dependency check:")
    # RapidFuzz
    if HAVE_RAPIDFUZZ:
        logger.info("  - rapidfuzz: OK (fast fuzzy matching).")
    else:
        logger.info(
            "  - rapidfuzz: MISSING. Install for faster/better matching: pip install rapidfuzz"
        )

    # googletrans
    if HAVE_GOOGLETRANS:
        logger.info("  - googletrans: OK (optional translation).")
    else:
        logger.info(
            "  - googletrans: MISSING. Install (recommended pinned version): pip install googletrans==4.0.0-rc1"
        )

    # slugify
    if HAVE_SLUGIFY:
        logger.info("  - python-slugify: OK (cleaner normalization).")
    else:
        logger.info(
            "  - python-slugify: MISSING. Install for better normalization: pip install python-slugify"
        )

    # CuPy
    if HAVE_CUPY:
        try:
            ndev = cp.cuda.runtime.getDeviceCount()  # type: ignore
            logger.info(f"  - CuPy: OK (devices: {ndev}).")
        except Exception as e:
            logger.info(f"  - CuPy: present but no active device ({e}).")
    else:
        logger.info(
            "  - CuPy: MISSING. Optional GPU prefilter (NVIDIA/AMD ROCm). Examples:"
        )
        logger.info("      • NVIDIA CUDA 12.x: pip install cupy-cuda12x")
        logger.info("      • NVIDIA CUDA 11.x: pip install cupy-cuda11x")
        logger.info("      • AMD ROCm (e.g., 6.0): pip install cupy-rocm-6-0")
        logger.info(
            "      • If unsure, see your CUDA/ROCm version and pick the matching CuPy build."
        )

    # PyTorch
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
        logger.info(f"  - PyTorch: OK ({', '.join(devs) if devs else 'CPU-only'}).")
    else:
        logger.info("  - PyTorch: MISSING. Optional GPU prefilter. Examples:")
        logger.info("      • CPU-only: pip install torch torchvision torchaudio")
        logger.info(
            "      • NVIDIA CUDA 12.1: pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu121"
        )
        logger.info(
            "      • AMD ROCm 6.0: pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/rocm6.0"
        )
        logger.info(
            "      • Intel GPU: pip install torch; then install Intel Extension for PyTorch (IPEX) per Intel docs."
        )


# ---------------------------
# Utility: path safety
# ---------------------------


def is_subpath(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except Exception:
        return False


# ---------------------------
# Translation helper (robust)
# ---------------------------


async def _maybe_await(coro):
    if inspect.isawaitable(coro):
        return await coro
    return coro


def _run_awaitable(result):
    # Safely handle awaitables even if an event loop is already running
    if not inspect.isawaitable(result):
        return result
    try:
        return asyncio.run(_maybe_await(result))
    except RuntimeError:
        # Fallback if we're inside an existing loop
        loop = asyncio.get_event_loop()
        if loop.is_running():
            fut = asyncio.ensure_future(_maybe_await(result))
            # This is a synchronous context; we can't block properly here.
            # Best-effort: return original text by signaling failure to caller.
            return fut  # caller will detect it's still awaitable and fallback
        else:
            return loop.run_until_complete(_maybe_await(result))


def safe_translate_to_en(text: str) -> str:
    """
    Attempt to translate text to English using a translator that may be sync or async.
    If translation fails or returns unexpected types, fall back to original text.
    """
    if translator is None:
        return text
    try:
        result = translator.translate(text, dest="en")
        result = _run_awaitable(result)
        # If still awaitable (couldn't resolve), fallback
        if inspect.isawaitable(result):
            logger.debug(
                "Translation returned unresolved awaitable; falling back to original."
            )
            return text
        if isinstance(result, str):
            return result
        if hasattr(result, "text") and isinstance(result.text, str):
            return result.text
        logger.debug(f"Unexpected translate() return type: {type(result)}")
        return text
    except Exception as e:
        logger.debug(f"Translation error for '{text}': {e}")
        return text


# ---------------------------
# Normalization and padding
# ---------------------------


def pad_numbers(text: str, width: int) -> str:
    def repl(m):
        s = m.group(0)
        return s if len(s) >= width else s.zfill(width)

    return re.sub(r"\d+", repl, text)


def normalize_text(text: str, translate: bool = False, pad_width: int = 4) -> str:
    original = text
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


def compute_md5(file_path: Path, chunk_size: int = 256 * 1024) -> str:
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
        except Exception as e:
            logger.debug(f"Stat error for {f}: {e}")
    return {s: flist for s, flist in by_size.items() if len(flist) > 1}


def group_files_by_md5(
    files: Sequence[Path], max_workers: Optional[int] = None
) -> Dict[str, List[Path]]:
    md5_dict: Dict[str, List[Path]] = defaultdict(list)
    with ProcessPoolExecutor(max_workers=max_workers or os.cpu_count() or 1) as ex:
        future_to_file = {ex.submit(compute_md5, f): f for f in files}
        for fut in as_completed(future_to_file):
            file = future_to_file[fut]
            md5 = fut.result()
            if md5:
                md5_dict[md5].append(file)
    return {h: paths for h, paths in md5_dict.items() if len(paths) > 1}


# ---------------------------
# Group label construction
# ---------------------------

UNWANTED_POSTFIXES = ("_epub", "__pdf", "_cbr", "_cbz")
_CHAPTER_PREFIX = re.compile(r"^(?:chapter|chap|c)\s*\d+_?", re.I)
_KNOWN_PREFIXES = [
    "animisho",
    "arhp_club",
    "the",
]


def strip_chapter_prefix(label: str) -> str:
    return _CHAPTER_PREFIX.sub("", label)


def strip_known_prefixes(label: str) -> str:
    low = label.lower()
    for pref in _KNOWN_PREFIXES:
        if low.startswith(pref):
            return label[len(pref) :]
    return label


def get_group_label(norm_names: Sequence[str]) -> str:
    split_names = [name.split("_") for name in norm_names if name]
    if not split_names:
        return "Ungrouped"

    common = set(split_names[0])
    for words in split_names[1:]:
        common &= set(words)

    ordered_common = [w for w in split_names[0] if w in common]
    label = "_".join(ordered_common) if ordered_common else split_names[0][0]

    label = strip_chapter_prefix(label)
    label = strip_known_prefixes(label)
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
    translate: bool = False,
    pad_width: int = 4,
    gpu_mode: str = "auto",  # 'auto' | 'on' | 'off'
    gpu_backend: str = "auto",  # 'auto' | 'cupy' | 'torch'
    gpu_min_bucket: int = 40,  # only use GPU prefilter if bucket >= this
    gpu_max_bucket: int = 1500,  # avoid huge O(m^2) memory
    gpu_prefilter_cutoff: float = 0.55,  # cosine prefilter cutoff (0..1)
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
# Move/rename per group
# ---------------------------


def process_group(
    group_tuple: Tuple[List[Path], List[str]],
    dest_dir: Path,
    translate: bool,
    pad_width: int,
    dry_run: bool = False,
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

    target_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    for src, dst in planned:
        try:
            shutil.move(str(src), str(dst))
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
            except Exception as e:
                logger.debug(f"Prune error for {p}: {e}")


# ---------------------------
# Main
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
        default=1500,
        help="Max bucket size to allow GPU prefilter (default: 1500).",
    )
    p.add_argument(
        "--gpu-prefilter",
        type=float,
        default=0.55,
        help="Cosine similarity cutoff (0..1) for GPU prefilter (default: 0.55).",
    )
    # Workers and logging
    p.add_argument(
        "--max-workers", type=int, default=None, help="Max workers for parallel tasks."
    )
    p.add_argument("--verbose", action="store_true", help="Verbose logging.")
    # Dependency help
    p.add_argument(
        "--dep-help",
        action="store_true",
        help="Print install suggestions for optional packages and exit.",
    )
    return p.parse_args()


def main() -> None:
    args = parse_args()
    setup_logging(args.verbose)

    # Always print dependency hints at startup; allow early exit with --dep-help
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

    # Determine translation intent (default off)
    use_translate = bool(args.translate and not args.no_translate)
    if use_translate and translator is None:
        logger.warning(
            "Translation requested but no translator available. Proceeding without translation."
        )
        use_translate = False

    # GPU info
    if args.gpu_mode in ("auto", "on"):
        msg = []
        if HAVE_CUPY:
            try:
                ndev = cp.cuda.runtime.getDeviceCount()  # type: ignore
                msg.append(f"CuPy devices: {ndev}")
            except Exception as e:
                msg.append(f"CuPy present (no device: {e})")
        if HAVE_TORCH:
            dev = _torch_best_device()
            msg.append(f"PyTorch device: {dev or 'none'}")
        if msg:
            logger.info("GPU availability: " + "; ".join(msg))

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
        hashes = group_files_by_md5(candidates, max_workers=args.max_workers)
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
                            shutil.move(str(dup), str(dup_dir / new_name))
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
                for p in group:
                    logger.info(f"  - {p}")
            if len(dup_groups) > limit:
                logger.info(f"... and {len(dup_groups) - limit} more duplicate groups.")
        files = [
            p
            for p in source_dir.rglob("*")
            if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
        ]

    # Group by similarity (with optional GPU prefilter)
    groups = group_files_by_similarity(
        files,
        threshold=args.threshold,
        translate=use_translate,
        pad_width=args.number_pad_width,
        gpu_mode=args.gpu_mode,
        gpu_backend=args.gpu_backend,
        gpu_min_bucket=args.gpu_min_bucket,
        gpu_max_bucket=args.gpu_max_bucket,
        gpu_prefilter_cutoff=args.gpu_prefilter,
    )
    logger.info(f"Formed {len(groups)} preliminary groups.")
    groups = [g for g in groups if len(g[0]) >= 2]
    logger.info(f"Processing {len(groups)} groups (ignoring singletons).")

    processed = 0
    with ThreadPoolExecutor(
        max_workers=args.max_workers or (os.cpu_count() or 4)
    ) as ex:
        futures = [
            ex.submit(
                process_group,
                g,
                dest_dir,
                use_translate,
                args.number_pad_width,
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
