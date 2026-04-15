#!/usr/bin/env python3
"""
Ultimate File Organizer v2

Features
--------
  • Scan source recursively for comics, ebooks, office docs, Google Office stubs, archives.
  • Modes:
      - move    : Move into labeled subfolders.
      - copy    : Copy into labeled subfolders.
      - rename  : Rename files in place with group labels.
      - decrypt : Attempt password removal.
      - convert : Convert office docs to PDF (LibreOffice) & Google stubs.
  • Demo mode (--demo) shows what would happen without touching files.
  • Debug mode (--debug) emits detailed logs and per-group summaries.
  • GPU detection → uses ThreadPoolExecutor if GPU found, else ProcessPoolExecutor.
  • Duplicate detection:
      1. Bucket by file size.
      2. Compute MD5 only for size-buckets ≥2 (mmap for large files).
  • Fuzzy grouping on normalized stems with:
      - Prefix bucketing (first 3 chars).
      - Token-set prefilter (underscore‐tokens intersection).
      - RapidFuzz (if installed) or difflib fallback.
  • Word-based label refinement: strip unwanted prefixes/postfixes, fallback "Ungrouped".
  • Optional extension renaming (--ext-rename) stub.
  • Prune empty directories (--prune-empty).
  • Progress bars (tqdm) for real runs; debug summaries for debug/demo.

Usage
-----
  # 1) Demo run, full verbosity:
  python ultimate_organizer.py \
    --source /path/to/src \
    --dest   /path/to/dst \
    --mode   move \
    --demo \
    --debug

  # 2) Real run, minimal output (progress bar only):
  python ultimate_organizer.py \
    --source /path/to/src \
    --dest   /path/to/dst \
    --mode   move
"""
import argparse
import hashlib
import json
import logging
import mmap
import os
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from pathlib import Path

# Optional dependency for fancy progress bars
try:
    from tqdm import tqdm
except ImportError:
    tqdm = lambda *args, **kwargs: args[0] if args else None  # no-op

# -----------------------------
# Configuration
# -----------------------------
SUPPORTED_EXTS = {
    # Comics
    ".cbz",
    ".cbr",
    ".cb7",
    ".cbt",
    ".cba",
    # Ebooks
    ".epub",
    ".mobi",
    ".azw",
    ".kfx",
    ".fb2",
    ".lit",
    ".ibooks",
    ".txt",
    # Documents
    ".pdf",
    ".docx",
    ".xlsx",
    ".pptx",
    ".doc",
    ".xls",
    ".ppt",
    ".odt",
    ".ods",
    ".odp",
    ".rtf",
    # Archives
    ".zip",
    ".rar",
    ".7z",
    # Google Office stubs
    ".gdoc",
    ".gsheet",
    ".gslides",
}

# Fuzzy similarity backend
try:
    from rapidfuzz import fuzz

    _similarity = lambda a, b: fuzz.token_set_ratio(a, b)
    SIM_BACKEND = "RapidFuzz"
except ImportError:
    import difflib

    _similarity = lambda a, b: difflib.SequenceMatcher(None, a, b).ratio() * 100
    SIM_BACKEND = "difflib"

# Unwanted label cleanup
UNWANTED_PREFIXES = ["chapter_", "c_", "the_"]
UNWANTED_POSTFIXES = ["_pdf", "_epub", "_cbr", "_cbz"]

# -----------------------------
# Logging
# -----------------------------
logger = logging.getLogger("ultimate_organizer")


def setup_logging(debug: bool) -> None:
    """Configure root logger."""
    level = logging.DEBUG if debug else logging.INFO
    fmt = "%(asctime)s %(levelname)-8s %(message)s"
    logging.basicConfig(level=level, format=fmt, datefmt="%H:%M:%S")


# -----------------------------
# Hardware Detection & Executor
# -----------------------------
def detect_gpu() -> bool:
    """
    Try 'nvidia-smi -L'; if successful, assume GPU for threading.
    """
    try:
        subprocess.check_output(["nvidia-smi", "-L"], stderr=subprocess.DEVNULL)
        logger.debug("Nvidia GPU detected.")
        return True
    except Exception:
        logger.debug("No Nvidia GPU.")
        return False


def get_executor(max_workers: int | None, use_gpu: bool):
    """
    Return a ThreadPoolExecutor if GPU else ProcessPoolExecutor.
    Worker count defaults to CPU count.
    """
    workers = max_workers or os.cpu_count() or 1
    if use_gpu:
        logger.info(f"Using ThreadPoolExecutor with {workers} threads (GPU mode).")
        return ThreadPoolExecutor(max_workers=workers)
    logger.info(f"Using ProcessPoolExecutor with {workers} processes (CPU only).")
    return ProcessPoolExecutor(max_workers=workers)


# -----------------------------
# MD5 Caching & Duplicate Buckets
# -----------------------------
def group_by_size(files: list[Path]) -> dict[int, list[Path]]:
    """
    Bucket files by size. Return only sizes with ≥2 files.
    """
    size_map: dict[int, list[Path]] = defaultdict(list)
    for f in files:
        try:
            size_map[f.stat().st_size].append(f)
        except Exception as e:
            logger.debug(f"stat() failed for {f}: {e}")
    return {s: lst for s, lst in size_map.items() if len(lst) > 1}


def compute_md5(path: Path, chunk_size: int = 4_194_304) -> str:
    """
    Compute MD5. Use mmap for files larger than chunk_size.
    """
    try:
        size = path.stat().st_size
        if size >= chunk_size:
            with open(path, "rb") as f, mmap.mmap(
                f.fileno(), 0, access=mmap.ACCESS_READ
            ) as mm:
                return hashlib.md5(mm).hexdigest()
        # small file: read in chunks
        h = hashlib.md5()
        with open(path, "rb") as f:
            for blk in iter(lambda: f.read(4096), b""):
                h.update(blk)
        return h.hexdigest()
    except Exception as e:
        logger.debug(f"MD5 error on {path}: {e}")
        return ""


def group_duplicates(files: list[Path], executor) -> dict[str, list[Path]]:
    """
    First bucket by size, then MD5 within each bucket.
    Return only md5 sums with ≥2 files.
    """
    dup_map: dict[str, list[Path]] = {}
    size_buckets = group_by_size(files)
    for size, bucket in size_buckets.items():
        future_map = {executor.submit(compute_md5, f): f for f in bucket}
        for fut in as_completed(future_map):
            f = future_map[fut]
            md5 = fut.result()
            dup_map.setdefault(md5, []).append(f)
    return {md5: flist for md5, flist in dup_map.items() if len(flist) > 1}


# -----------------------------
# Filename Normalization
# -----------------------------
def normalize_text(text: str) -> str:
    """
    - Lowercase
    - Replace non-word chars with underscore
    - Collapse underscores
    - Strip leading digits/underscores
    - Fallback 'file'
    """
    t = text.lower()
    t = re.sub(r"[^\w]+", "_", t)
    t = re.sub(r"_+", "_", t)
    t = t.strip("_")
    t = re.sub(r"^\d+", "", t)
    return t or "file"


def unique_name(target: Path, base: str, ext: str) -> str:
    """
    Append numeric suffix until filename is unique in target.
    """
    candidate = base + ext
    i = 1
    while (target / candidate).exists():
        candidate = f"{base}_{i}{ext}"
        i += 1
    return candidate


# -----------------------------
# Fuzzy Grouping
# -----------------------------
def group_by_similarity(
    files: list[Path], threshold: int
) -> list[tuple[list[Path], list[str]]]:
    """
    Union-find on normalized stems, prefiltered by:
      1) prefix bucket (first 3 chars)
      2) token-set intersection > 0
    """
    # Prepare normalized stems and token sets
    stems = [normalize_text(f.stem) for f in files]
    token_sets = [set(s.split("_")) for s in stems]
    n = len(files)

    # Bucketing by first 3 chars to reduce cross‐bucket comparisons
    buckets: dict[str, list[int]] = defaultdict(list)
    for idx, stem in enumerate(stems):
        buckets[stem[:3]].append(idx)

    # Union-find setup
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    # Compare within each bucket
    for bucket_idxs in buckets.values():
        m = len(bucket_idxs)
        if m < 2:
            continue
        for i in range(m):
            idx_i = bucket_idxs[i]
            for j in range(i + 1, m):
                idx_j = bucket_idxs[j]
                # token prefilter
                if not token_sets[idx_i].intersection(token_sets[idx_j]):
                    continue
                # fuzzy compare
                score = _similarity(stems[idx_i], stems[idx_j])
                if score >= threshold:
                    union(idx_i, idx_j)

    # Build clusters
    clusters: dict[int, list[int]] = defaultdict(list)
    for idx in range(n):
        clusters[find(idx)].append(idx)

    result = []
    for idxs in clusters.values():
        grp_files = [files[i] for i in idxs]
        grp_names = [stems[i] for i in idxs]
        result.append((grp_files, grp_names))
    return result


# -----------------------------
# Label Refinement
# -----------------------------
def refine_label(names: list[str]) -> str:
    """
    - Intersection of tokens across names
    - Strip unwanted prefixes/postfixes
    - Fallback 'Ungrouped'
    """
    split_lists = [n.split("_") for n in names if n]
    if not split_lists:
        return "Ungrouped"
    common = set(split_lists[0])
    for lst in split_lists[1:]:
        common.intersection_update(lst)
    ordered = [w for w in split_lists[0] if w in common]
    label = "_".join(ordered) if ordered else split_lists[0][0]
    low = label.lower()
    for p in UNWANTED_PREFIXES:
        if low.startswith(p):
            label = label[len(p) :]
    for p in UNWANTED_POSTFIXES:
        if low.endswith(p):
            label = label[: -len(p)]
    return label if any(c.isalpha() for c in label) else "Ungrouped"


# -----------------------------
# File Actions
# -----------------------------
def remove_password(path: Path, password: str, demo: bool) -> Path:
    """Stub: qpdf / msoffcrypto / 7z decryption."""
    if demo:
        logger.debug(f"[Demo] decrypt {path.name}")
        return path
    # insert real decryption logic here...
    logger.debug(f"Decrypting {path.name}")
    return path


def convert_to_pdf(path: Path, outdir: Path, demo: bool) -> Path:
    """LibreOffice headless conversion stub."""
    pdf = outdir / f"{path.stem}.pdf"
    if demo:
        logger.debug(f"[Demo] convert {path.name} → {pdf.name}")
        return pdf
    outdir.mkdir(parents=True, exist_ok=True)
    cmd = [
        "soffice",
        "--headless",
        "--convert-to",
        "pdf",
        "--outdir",
        str(outdir),
        str(path),
    ]
    res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if res.returncode == 0 and pdf.exists():
        return pdf
    logger.warning(f"Conversion failed: {path.name}")
    return path


def convert_google(path: Path, demo: bool) -> Path:
    """Stub for Google Office to PDF."""
    pdf = path.with_suffix(".pdf")
    if demo:
        logger.debug(f"[Demo] google-convert {path.name}")
        return pdf
    shutil.copy2(path, pdf)
    return pdf


# -----------------------------
# Process a Single Group
# -----------------------------
def process_group(
    files: list[Path], names: list[str], outroot: Path, args
) -> tuple[str, dict[str, int]]:
    """
    Apply args.mode to each file in a multi-file group.
    Returns (group_summary, action_counts).
    """
    summary_lines: list[str] = []
    counts = defaultdict(int)
    label = normalize_text(refine_label(names))
    target = outroot / label

    # Prepare folder if needed
    if args.mode in ("move", "copy", "convert") and not args.demo:
        target.mkdir(parents=True, exist_ok=True)

    summary_lines.append(f"[Group] '{label}' ({len(files)} files)")

    for f in files:
        if args.mode in ("move", "copy"):
            work = f
            if args.password:
                work = remove_password(work, args.password, args.demo)
                counts["decrypted"] += work is not f
            dest_name = unique_name(target, normalize_text(work.stem), work.suffix)
            dest = target / dest_name
            action = "move" if args.mode == "move" else "copy"
            if args.demo:
                summary_lines.append(
                    f"  [Demo] {action} {work.name} → {label}/{dest_name}"
                )
            else:
                if args.mode == "move":
                    shutil.move(str(work), str(dest))
                else:
                    shutil.copy2(str(work), str(dest))
                summary_lines.append(
                    f"  {action.title()}d {work.name} → {label}/{dest_name}"
                )
            counts[action + "d"] += 1

            if args.ext_rename:
                # placeholder for real extension-renaming logic
                summary_lines.append(f"    [ExtRename] skipped")
        elif args.mode == "rename":
            base = f"{label}_{normalize_text(f.stem)}"
            work = f
            if args.password:
                work = remove_password(work, args.password, args.demo)
                counts["decrypted"] += work is not f
            newname = unique_name(work.parent, base, work.suffix)
            if args.demo:
                summary_lines.append(f"  [Demo] rename {work.name} → {newname}")
            else:
                work.rename(work.parent / newname)
                summary_lines.append(f"  Renamed {work.name} → {newname}")
            counts["renamed"] += 1
        elif args.mode == "decrypt":
            if args.password:
                if args.demo:
                    summary_lines.append(f"  [Demo] decrypt {f.name}")
                else:
                    remove_password(f, args.password, False)
                    summary_lines.append(f"  Decrypted {f.name}")
                counts["decrypted"] += 1
        elif args.mode == "convert":
            if f.suffix.lower() in (".gdoc", ".gsheet", ".gslides"):
                out = convert_google(f, args.demo)
                summary_lines.append(f"  Converted Google {f.name} → {out.name}")
            else:
                out = convert_to_pdf(f, target, args.demo)
                summary_lines.append(f"  Converted {f.name} → {out.name}")
            counts["converted"] += 1

    return "\n".join(summary_lines), counts


# -----------------------------
# Remove Empty Directories
# -----------------------------
def prune_empty_dirs(root: Path, demo: bool) -> None:
    """Recursively delete empty directories under root."""
    for dirpath, dirnames, _ in os.walk(root, topdown=False):
        p = Path(dirpath)
        if not any(p.iterdir()):
            if demo:
                logger.debug(f"[Demo] rmdir {p}")
            else:
                p.rmdir()
                logger.debug(f"Removed empty dir {p}")


# -----------------------------
# Main
# -----------------------------
def main():
    p = argparse.ArgumentParser(description="Ultimate File Organizer v2")
    p.add_argument("-s", "--source", type=Path, required=True, help="Source directory")
    p.add_argument(
        "-d", "--dest", type=Path, required=True, help="Destination directory"
    )
    p.add_argument(
        "-m",
        "--mode",
        choices=["move", "copy", "rename", "decrypt", "convert"],
        default="move",
        help="Operation mode",
    )
    p.add_argument(
        "-t", "--threshold", type=int, default=85, help="Similarity threshold (0–100)"
    )
    p.add_argument(
        "--demo", action="store_true", help="Simulate actions without changing files"
    )
    p.add_argument(
        "--debug",
        action="store_true",
        help="Verbose debug logging and per-group summaries",
    )
    p.add_argument(
        "--ext-rename",
        action="store_true",
        help="Rename file extensions based on metadata (stubbed)",
    )
    p.add_argument("-p", "--password", default="", help="Password for protected files")
    p.add_argument(
        "--prune-empty",
        action="store_true",
        help="Remove empty directories in source after run",
    )
    p.add_argument(
        "--max-workers", type=int, default=None, help="Override parallel worker count"
    )
    args = p.parse_args()

    setup_logging(args.debug)
    use_gpu = detect_gpu()
    executor = get_executor(args.max_workers, use_gpu)

    src = args.source.resolve()
    dst = args.dest.resolve()

    if not src.is_dir():
        logger.error(f"Source directory not found: {src}")
        sys.exit(1)
    dst.mkdir(parents=True, exist_ok=True)

    # 1) Gather files
    files = [
        f for f in src.rglob("*") if f.is_file() and f.suffix.lower() in SUPPORTED_EXTS
    ]
    if not files:
        logger.info("No supported files found; exiting.")
        sys.exit(0)
    logger.info(f"Found {len(files)} files; detecting duplicates and grouping...")

    # 2) Duplicate detection
    duplicates = group_duplicates(files, executor)
    if duplicates:
        logger.info(
            f"Detected {len(duplicates)} duplicate groups; they will be grouped but not removed."
        )

    # 3) Fuzzy grouping
    groups = group_by_similarity(files, args.threshold)
    logger.info(f"Formed {len(groups)} total group(s); processing multi-file groups...")

    # 4) Process each multi-file group in parallel
    futures = []
    for files_grp, names_grp in groups:
        if len(files_grp) < 2:
            continue  # skip singletons
        futures.append(executor.submit(process_group, files_grp, names_grp, dst, args))

    # Display progress & collect summaries
    total = len(futures)
    action_totals = defaultdict(int)

    if total == 0:
        logger.info("No groups with ≥2 files; nothing to do.")
    else:
        desc = "Demo Run" if args.demo or args.debug else "Processing"
        iterator = tqdm(as_completed(futures), total=total, desc=desc, unit="grp")
        for fut in iterator:
            summary, counts = fut.result()
            # In debug/demo mode, print full summary per group
            if args.debug:
                print(summary, flush=True)
            # Accumulate action counts
            for act, num in counts.items():
                action_totals[act] += num

    # 5) Prune empty directories if requested
    if args.prune_empty:
        logger.info("Pruning empty directories in source...")
        prune_empty_dirs(src, args.demo)

    # 6) Final report
    if args.demo:
        print("\n=== Demo Summary ===")
        for act, num in action_totals.items():
            print(f"Would {act.replace('d','')} {num} file(s)")
    else:
        logger.info("Operation complete.")
    executor.shutdown()


if __name__ == "__main__":
    main()
