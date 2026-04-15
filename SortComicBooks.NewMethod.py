#!/usr/bin/env python3
"""
Fast File Organizer – Word-Based Grouping (v3.0)
================================================

What’s new in v3.0
------------------
- Consistent, user-settable similarity threshold via --threshold (default: 85)
- Better fuzzy matching using RapidFuzz token_set_ratio when available
- Bucketing to reduce O(n^2) comparisons (by first token)
- Safer execution:
  * --dry-run (no changes, just reports)
  * --prune-empty (opt-in empty dir removal)
  * Validation that source/destination are not nested
- Optional translation (--translate) and improved normalization (uses python-slugify if available)
- Logging instead of prints; --verbose for detailed progress
- Fixed dedupe helper and added optional --dedupe (size-first + MD5) with --dedupe-action (report|move)
- Removed misleading GPU detection; uses ThreadPool for I/O and ProcessPool for heavy CPU tasks

Usage
-----
    python fast_file_organizer.py --source /path/to/source --destination /path/to/dest \
        [--threshold 85] [--dry-run] [--prune-empty] [--translate] [--dedupe] \
        [--dedupe-action report|move] [--duplicates-dir /path/to/dupes] [--max-workers N] [--verbose]

Supported extensions: .pdf, .epub, .cbr, .cbz, .zip, .rar
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import re
import shutil
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, Iterable, List, Sequence, Tuple

# ---------------------------
# Configuration and backends
# ---------------------------

SUPPORTED_EXTENSIONS = {".pdf", ".epub", ".cbr", ".cbz", ".zip", ".rar"}

# Fuzzy similarity backend
try:
    from rapidfuzz import fuzz
    compare_similarity = lambda a, b: fuzz.token_set_ratio(a, b)  # 0..100
    SIM_BACKEND = "RapidFuzz token_set_ratio"
except Exception:
    import difflib
    compare_similarity = lambda a, b: difflib.SequenceMatcher(None, a, b).ratio() * 100.0
    SIM_BACKEND = "difflib ratio"

# Optional translation (controlled by --translate)
try:
    from googletrans import Translator
    translator = Translator()
except Exception:
    translator = None

# Optional slugify for normalization (preferred)
try:
    from slugify import slugify
    HAVE_SLUGIFY = True
except Exception:
    HAVE_SLUGIFY = False


# ---------------------------
# Logging
# ---------------------------

logger = logging.getLogger("fast_file_organizer")


def setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(level=level, format="%(levelname)s: %(message)s")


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
# Normalization
# ---------------------------

def normalize_text(text: str, translate: bool = False) -> str:
    """
    Normalize a filename stem into a safe, ASCII-ish, underscore-delimited token string.
    - If python-slugify is available, prefer it.
    - Optionally translate non-ASCII text to English when --translate is provided (and translator is available).
    """
    original = text
    if translate and translator and not text.isascii():
        try:
            text = translator.translate(text, dest="en").text
        except Exception as e:
            logger.debug(f"Translation error for '{original}': {e}")

    if HAVE_SLUGIFY:
        # slugify handles unicode → ascii, punctuation, spacing, and lowercasing
        base = slugify(text, separator="_")
    else:
        # Fallback normalization
        t = text.lower()
        t = re.sub(r"[^\w\s-]+", " ", t)  # remove punctuation
        t = re.sub(r"[\s~\-]+", "_", t)   # spaces/tilde/dash → underscore
        t = re.sub(r"_+", "_", t)
        base = t.strip("_")

    # Drop leading digits
    base = re.sub(r"^\d+", "", base).strip("_")
    return base or "file"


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


def group_files_by_md5(files: Sequence[Path], max_workers: int | None = None) -> Dict[str, List[Path]]:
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

UNWANTED_POSTFIXES = ("_epub", "_pdf", "_cbr", "_cbz")

_CHAPTER_PREFIX = re.compile(r"^(?:chapter|chap|c)\s*\d+_?", re.I)


def strip_chapter_prefix(label: str) -> str:
    return _CHAPTER_PREFIX.sub("", label)


def get_group_label(norm_names: Sequence[str]) -> str:
    """
    Compute a group label from the intersection of underscore-separated words across names.
    Then strip chapter-like prefixes and unwanted postfixes. If no alphabetic char remains, return 'Ungrouped'.
    """
    split_names = [name.split("_") for name in norm_names if name]
    if not split_names:
        return "Ungrouped"

    common = set(split_names[0])
    for words in split_names[1:]:
        common &= set(words)

    ordered_common = [w for w in split_names[0] if w in common]
    label = "_".join(ordered_common) if ordered_common else split_names[0][0]

    label = strip_chapter_prefix(label)
    low = label.lower()
    for pf in UNWANTED_POSTFIXES:
        if low.endswith(pf):
            label = label[: -len(pf)]
            break

    if not any(ch.isalpha() for ch in label):
        return "Ungrouped"

    return label.strip("_") or "Ungrouped"


# ---------------------------
# Fuzzy grouping with bucketing
# ---------------------------

def bucket_key(name: str) -> str:
    """
    Simple bucketing to reduce comparisons: first token of normalized name.
    """
    tokens = name.split("_")
    return tokens[0] if tokens else name


def group_files_by_similarity(
    files: Sequence[Path],
    threshold: int,
    translate: bool = False,
) -> List[Tuple[List[Path], List[str]]]:
    """
    Group files by fuzzy similarity on their normalized names at the specified threshold.
    Uses a simple bucket on first token to limit comparisons.
    Returns list of (files_in_group, normalized_names_in_group).
    """
    normalized_names = [normalize_text(f.stem, translate=translate) for f in files]
    buckets: Dict[str, List[Tuple[int, Path, str]]] = defaultdict(list)
    for idx, (f, n) in enumerate(zip(files, normalized_names)):
        buckets[bucket_key(n)].append((idx, f, n))

    result: List[Tuple[List[Path], List[str]]] = []

    for bucket, items in buckets.items():
        if len(items) == 1:
            # still emit singleton for consistency; we will filter later
            idx, f, n = items[0]
            result.append(([f], [n]))
            continue

        # Union-find within bucket
        count = len(items)
        parent = list(range(count))
        rank = [0] * count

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

        # Pairwise compare
        for i in range(count):
            for j in range(i + 1, count):
                ni = items[i][2]
                nj = items[j][2]
                sim = compare_similarity(ni, nj)
                if sim >= threshold:
                    union(i, j)

        # Collect groups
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
    dry_run: bool = False,
) -> str:
    files, norm_names = group_tuple
    if len(files) < 2:
        return ""

    label = get_group_label(norm_names)
    # Use normalized form for directory name, but avoid over-stripping tokens twice
    dir_name = normalize_text(label, translate=False)
    if not dir_name or dir_name.lower() == "file":
        dir_name = "Ungrouped"

    target_dir = dest_dir / dir_name
    count = 0

    planned = []

    for file in files:
        base_norm = normalize_text(file.stem, translate=translate)
        new_name = generate_unique_filename(target_dir, base_norm, file.suffix)
        planned.append((file, target_dir / new_name))

    if dry_run:
        return f"[DRY-RUN] {dir_name}: {len(files)} files would be moved"

    # Perform moves
    target_dir.mkdir(parents=True, exist_ok=True)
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
    # Walk bottom-up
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
    p.add_argument("--source", required=True, type=Path, help="Source directory to scan.")
    p.add_argument("--destination", required=True, type=Path, help="Destination directory for organized files.")
    p.add_argument("--threshold", type=int, default=85, help="Similarity threshold (0-100). Default: 85")
    p.add_argument("--dry-run", action="store_true", help="Show what would be moved without making changes.")
    p.add_argument("--prune-empty", action="store_true", help="Remove empty directories from source after moving.")
    p.add_argument("--translate", action="store_true", help="Translate non-ASCII names to English (if googletrans available).")
    p.add_argument("--dedupe", action="store_true", help="Detect duplicates by size and MD5.")
    p.add_argument("--dedupe-action", choices=["report", "move"], default="report",
                   help="What to do with duplicates (default: report). 'move' keeps one copy, moves others.")
    p.add_argument("--duplicates-dir", type=Path, default=None,
                   help="Directory to move duplicate copies to (default: DESTINATION/Duplicates).")
    p.add_argument("--max-workers", type=int, default=None, help="Max workers for parallel tasks.")
    p.add_argument("--verbose", action="store_true", help="Verbose logging.")
    return p.parse_args()


def main() -> None:
    args = parse_args()
    setup_logging(args.verbose)

    source_dir = args.source.resolve()
    dest_dir = args.destination.resolve()

    if not source_dir.is_dir():
        logger.error(f"Source directory does not exist: {source_dir}")
        return

    # Safety: avoid nested paths that can cause runaway scans or self-moves
    if source_dir == dest_dir or is_subpath(dest_dir, source_dir) or is_subpath(source_dir, dest_dir):
        logger.error("Invalid layout: source and destination must not be the same or nested within each other.")
        return

    # Translator availability notice if requested
    if args.translate and translator is None:
        logger.warning("Translation requested but 'googletrans' not available. Proceeding without translation.")

    # Gather files
    files = [p for p in source_dir.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS]
    if not files:
        logger.info("No matching files found.")
        return

    logger.info(f"Found {len(files)} files to process.")
    logger.info(f"Grouping files using {SIM_BACKEND} at {args.threshold}% similarity...")

    # Optional dedupe (before grouping)
    if args.dedupe:
        logger.info("Scanning for duplicates (size-first, then MD5)...")
        sized = group_by_size(files)
        candidates = [f for group in sized.values() for f in group]
        logger.info(f"Duplicate candidates by size: {len(candidates)}")
        hashes = group_files_by_md5(candidates, max_workers=args.max_workers)
        dup_groups = list(hashes.values())
        total_dups = sum(len(g) - 1 for g in dup_groups)
        logger.info(f"Found {len(dup_groups)} duplicate hash groups ({total_dups} duplicate files).")

        if args.dedupe_action == "move":
            dup_dir = args.duplicates_dir or (dest_dir / "Duplicates")
            if args.dry_run:
                logger.info(f"[DRY-RUN] Would move duplicates to: {dup_dir}")
            else:
                dup_dir.mkdir(parents=True, exist_ok=True)

            moves = 0
            for group in dup_groups:
                keep = group[0]
                for dup in group[1:]:
                    base_norm = normalize_text(dup.stem, translate=args.translate)
                    new_name = generate_unique_filename(dup_dir, base_norm, dup.suffix)
                    if args.dry_run:
                        logger.debug(f"[DRY-RUN] Move duplicate {dup} -> {dup_dir / new_name}")
                        moves += 1
                    else:
                        try:
                            shutil.move(str(dup), str(dup_dir / new_name))
                            moves += 1
                        except Exception as e:
                            logger.warning(f"Failed moving duplicate {dup}: {e}")
            logger.info(f"{'[DRY-RUN] ' if args.dry_run else ''}Moved {moves} duplicate files.")
        else:
            # Report only
            limit = 10
            for i, group in enumerate(dup_groups[:limit], 1):
                logger.info(f"Duplicate group #{i}:")
                for p in group:
                    logger.info(f"  - {p}")
            if len(dup_groups) > limit:
                logger.info(f"... and {len(dup_groups) - limit} more duplicate groups.")
        # Refresh file list (some duplicates may have been moved)
        files = [p for p in source_dir.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS]

    # Group by similarity
    groups = group_files_by_similarity(files, threshold=args.threshold, translate=args.translate)
    logger.info(f"Formed {len(groups)} preliminary groups.")
    groups = [g for g in groups if len(g[0]) >= 2]
    logger.info(f"Processing {len(groups)} groups (ignoring singletons).")

    # Move using ThreadPool (I/O bound)
    processed = 0
    successes = 0
    with ThreadPoolExecutor(max_workers=args.max_workers or (os.cpu_count() or 4)) as ex:
        futures = [ex.submit(process_group, g, dest_dir, args.translate, args.dry_run) for g in groups]
        for fut in as_completed(futures):
            processed += 1
            try:
                msg = fut.result()
                if msg:
                    successes += 1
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
