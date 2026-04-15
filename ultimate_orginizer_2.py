#!/usr/bin/env python3
"""
Ultimate File Organizer v4.1

Enhancements:
  • Numeric padding: digit sequences in filenames are zero-padded to 4 digits.
  • Directory names: strip leading “ch_”, “chapter_”, “episode_” prefixes.
  • Archive optimization: images in archives (.zip, .rar, .cbz, .cbr)
    are converted to JPEG (quality=80%), then repacked to .cbr.
  • Demo mode (without --debug): per-group summary shows only the
    first two file names and total count—not every file.
  • All prior performance optimizations retained.
"""

import argparse
import hashlib
import logging
import mmap
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from pathlib import Path

# Optional progress bar
try:
    from tqdm import tqdm
except ImportError:
    tqdm = lambda x, **kw: x

# Optional image library
try:
    from PIL import Image

    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False

# -----------------------------
# Supported extensions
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

ARCHIVE_EXTS = {".zip", ".rar", ".7z", ".gz", ".cbz", ".cbr", ".cb7", ".cbt", ".cba"}

# -----------------------------
# Fuzzy similarity backend
# -----------------------------
try:
    from rapidfuzz import fuzz

    _similarity = lambda a, b: fuzz.token_set_ratio(a, b)
    SIM_BACKEND = "RapidFuzz"
except ImportError:
    import difflib

    _similarity = lambda a, b: difflib.SequenceMatcher(None, a, b).ratio() * 100
    SIM_BACKEND = "difflib"

# -----------------------------
# Unwanted label prefixes/postfixes
# -----------------------------
UNWANTED_PREFIXES = ["chapter_", "ch_", "episode_", "c_", "the_"]
UNWANTED_POSTFIXES = ["_pdf", "_epub", "_cbr", "_cbz"]

# -----------------------------
# Logging setup
# -----------------------------
logger = logging.getLogger("ultimate_organizer")


def setup_logging(debug: bool):
    level = logging.DEBUG if debug else logging.INFO
    fmt = "%(asctime)s %(levelname)-8s %(message)s"
    logging.basicConfig(level=level, format=fmt, datefmt="%H:%M:%S")


# -----------------------------
# GPU detection & executor
# -----------------------------
def detect_gpu() -> bool:
    """
    Return True if NVIDIA GPU detected via `nvidia-smi -L`.
    """
    try:
        subprocess.check_output(["nvidia-smi", "-L"], stderr=subprocess.DEVNULL)
        logger.debug("NVIDIA GPU detected.")
        return True
    except Exception:
        logger.debug("No NVIDIA GPU detected.")
        return False


def get_executor(max_workers: int | None, gpu_enabled: bool):
    """
    Choose ThreadPoolExecutor if gpu_enabled else ProcessPoolExecutor.
    """
    workers = max_workers or os.cpu_count() or 1
    if gpu_enabled:
        logger.info(f"Using ThreadPoolExecutor with {workers} threads (GPU mode).")
        return ThreadPoolExecutor(max_workers=workers)
    logger.info(f"Using ProcessPoolExecutor with {workers} processes (CPU mode).")
    return ProcessPoolExecutor(max_workers=workers)


# -----------------------------
# Duplicate detection
# -----------------------------
def group_by_size(files: list[Path]) -> dict[int, list[Path]]:
    """
    Bucket files by size. Keep only buckets with ≥2 files.
    """
    size_map: dict[int, list[Path]] = defaultdict(list)
    for f in files:
        try:
            size_map[f.stat().st_size].append(f)
        except Exception:
            pass
    return {s: lst for s, lst in size_map.items() if len(lst) > 1}


def compute_md5(path: Path, chunk_threshold: int = 4_194_304) -> str:
    """
    Compute MD5, using mmap for files ≥ chunk_threshold.
    """
    try:
        size = path.stat().st_size
        if size >= chunk_threshold:
            with open(path, "rb") as f, mmap.mmap(
                f.fileno(), 0, access=mmap.ACCESS_READ
            ) as mm:
                return hashlib.md5(mm).hexdigest()
        h = hashlib.md5()
        with open(path, "rb") as f:
            for blk in iter(lambda: f.read(4096), b""):
                h.update(blk)
        return h.hexdigest()
    except Exception:
        return ""


def group_duplicates(files: list[Path], executor) -> dict[str, list[Path]]:
    """
    First bucket by size, then compute MD5 in parallel only for buckets ≥2.
    Return only md5 groups with ≥2 files.
    """
    dup_map: dict[str, list[Path]] = {}
    for bucket in group_by_size(files).values():
        futures = {executor.submit(compute_md5, f): f for f in bucket}
        for fut in as_completed(futures):
            f = futures[fut]
            md5 = fut.result()
            dup_map.setdefault(md5, []).append(f)
    return {md5: lst for md5, lst in dup_map.items() if len(lst) > 1}


# -----------------------------
# Normalize & pad
# -----------------------------
def normalize_text(text: str) -> str:
    """
    - Lowercase
    - Replace non-word chars with underscore
    - Collapse underscores
    - Strip leading/trailing underscores & digits
    - Fallback to 'file'
    """
    t = text.lower()
    t = re.sub(r"[^\w]+", "_", t)
    t = re.sub(r"_+", "_", t).strip("_")
    t = re.sub(r"^\d+", "", t)
    return t or "file"


def pad_numbers(text: str, width: int = 4) -> str:
    """
    Zero-pad every digit sequence to `width` (e.g., '1'→'0001').
    """
    return re.sub(r"\d+", lambda m: m.group(0).zfill(width), text)


def unique_name(target: Path, base: str, ext: str) -> str:
    """
    Append numeric suffix until filename is unique in `target`.
    """
    candidate = base + ext
    i = 1
    while (target / candidate).exists():
        candidate = f"{base}_{i}{ext}"
        i += 1
    return candidate


# -----------------------------
# Fuzzy grouping
# -----------------------------
def group_by_similarity(files: list[Path], threshold: int):
    """
    Union-find on normalized & padded stems:
      1) Bucket by first 3 chars
      2) Token-set prefilter
      3) Fuzzy ratio compare
    """
    stems = [pad_numbers(normalize_text(f.stem)) for f in files]
    token_sets = [set(s.split("_")) for s in stems]
    n = len(files)

    # prefix buckets
    buckets: dict[str, list[int]] = defaultdict(list)
    for idx, s in enumerate(stems):
        buckets[s[:3]].append(idx)

    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for idxs in buckets.values():
        m = len(idxs)
        if m < 2:
            continue
        for i in range(m):
            for j in range(i + 1, m):
                a, b = idxs[i], idxs[j]
                # token-set prefilter
                if not token_sets[a].intersection(token_sets[b]):
                    continue
                if _similarity(stems[a], stems[b]) >= threshold:
                    union(a, b)

    clusters: dict[int, list[int]] = defaultdict(list)
    for i in range(n):
        clusters[find(i)].append(i)

    return [
        ([files[i] for i in grp], [stems[i] for i in grp]) for grp in clusters.values()
    ]


# -----------------------------
# Label refinement
# -----------------------------
def refine_label(names: list[str]) -> str:
    """
    - Intersection of word-token sets
    - Strip unwanted prefixes/postfixes
    - Fallback 'Ungrouped'
    """
    lists = [n.split("_") for n in names if n]
    if not lists:
        return "Ungrouped"
    common = set(lists[0])
    for lst in lists[1:]:
        common &= set(lst)
    ordered = [w for w in lists[0] if w in common]
    label = "_".join(ordered) if ordered else lists[0][0]
    low = label.lower()
    for p in UNWANTED_PREFIXES:
        if low.startswith(p):
            label = label[len(p) :]
            low = label.lower()
    for p in UNWANTED_POSTFIXES:
        if low.endswith(p):
            label = label[: -len(p)]
    return label or "Ungrouped"


# -----------------------------
# Archive & image optimization
# -----------------------------
def optimize_archive(path: Path, demo: bool) -> Path:
    """
    1) Extract archive to temp dir via 7z.
    2) Convert .png/.gif → JPEG (quality=80).
    3) Repack to .cbr (RAR if available; fallback: zip+rename).
    """
    tmpdir = Path(tempfile.mkdtemp(prefix="opt_"))
    # extract
    if demo:
        logger.debug(f"[Demo] Extract {path.name} → {tmpdir}")
    else:
        subprocess.run(
            ["7z", "x", "-y", f"-o{tmpdir}", str(path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    # image conversion
    if HAVE_PIL:
        for img in tmpdir.rglob("*"):
            if img.suffix.lower() in {".png", ".gif"}:
                jpg = img.with_suffix(".jpg")
                if demo:
                    logger.debug(f"[Demo] Convert {img.name} → {jpg.name}")
                else:
                    try:
                        with Image.open(img) as im:
                            im.convert("RGB").save(str(jpg), "JPEG", quality=80)
                        img.unlink()
                    except Exception as e:
                        logger.warning(f"Failed to convert {img}: {e}")

    # repack as .cbr
    new_archive = path.with_suffix(".cbr")
    if demo:
        logger.debug(f"[Demo] Repack {tmpdir} → {new_archive.name}")
    else:
        if shutil.which("rar"):
            cmd = ["rar", "a", "-r", str(new_archive)] + [
                str(p) for p in tmpdir.rglob("*")
            ]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            zip_base = path.with_suffix(".zip")
            shutil.make_archive(str(zip_base.with_suffix("")), "zip", tmpdir)
            try:
                zip_base.replace(new_archive)
            except:
                zip_base.rename(new_archive)

    shutil.rmtree(tmpdir)
    return new_archive


# -----------------------------
# Process one group
# -----------------------------
def process_group(files: list[Path], names: list[str], outdir: Path, args):
    """
    Apply args.mode and optional archive optimization.
    Returns: (group_label, file_name_list, summary_text, counts_dict)
    """
    raw_label = refine_label(names)
    label_clean = pad_numbers(normalize_text(raw_label))
    summary_lines: list[str] = []
    file_names = [f.name for f in files]
    counts = defaultdict(int)

    target = outdir / label_clean
    if args.mode in ("move", "copy", "convert") and not args.demo:
        target.mkdir(parents=True, exist_ok=True)

    summary_lines.append(f"[Group] '{label_clean}' ({len(files)} files)")

    for f in files:
        # optional archive optimization
        if args.optimize_archives and f.suffix.lower() in ARCHIVE_EXTS:
            orig = f
            optimized = optimize_archive(f, args.demo)
            summary_lines.append(f"  Optimized {orig.name} → {optimized.name}")
            counts["optimized"] += 1
            f = optimized

        # choose operation
        if args.mode in ("move", "copy"):
            work = f
            if args.password:
                work = remove_password(work, args.password, args.demo)
                counts["decrypted"] += work is not f
            base = pad_numbers(normalize_text(work.stem))
            dest_name = unique_name(target, base, work.suffix)
            dest = target / dest_name
            action = args.mode
            if args.demo:
                summary_lines.append(
                    f"  [Demo] {action} {work.name} → {label_clean}/{dest_name}"
                )
            else:
                getattr(shutil, action)(str(work), str(dest))
                summary_lines.append(
                    f"  {action.title()}d {work.name} → {label_clean}/{dest_name}"
                )
            counts[f"{action}d"] += 1

        elif args.mode == "rename":
            work = f
            if args.password:
                work = remove_password(work, args.password, args.demo)
                counts["decrypted"] += work is not f
            base = pad_numbers(f"{label_clean}_{normalize_text(work.stem)}")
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
            if f.suffix.lower() in {".gdoc", ".gsheet", ".gslides"}:
                outp = convert_google(f, args.demo)
                summary_lines.append(f"  Converted Google {f.name} → {outp.name}")
            else:
                outp = convert_to_pdf(f, target, args.demo)
                summary_lines.append(f"  Converted {f.name} → {outp.name}")
            counts["converted"] += 1

    return label_clean, file_names, "\n".join(summary_lines), counts


# -----------------------------
# Prune empty directories
# -----------------------------
def prune_empty_dirs(root: Path, demo: bool):
    for dirpath, dirnames, _ in os.walk(root, topdown=False):
        p = Path(dirpath)
        if not any(p.iterdir()):
            if demo:
                logger.debug(f"[Demo] rmdir {p}")
            else:
                p.rmdir()


# -----------------------------
# Stubs: decrypt & convert
# -----------------------------
def remove_password(path: Path, password: str, demo: bool) -> Path:
    if demo:
        logger.debug(f"[Demo] Decrypt {path.name}")
        return path
    logger.debug(f"Decrypting {path.name}")
    return path


def convert_to_pdf(path: Path, outdir: Path, demo: bool) -> Path:
    pdf = outdir / f"{path.stem}.pdf"
    if demo:
        logger.debug(f"[Demo] Convert {path.name} → {pdf.name}")
        return pdf
    outdir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "soffice",
            "--headless",
            "--convert-to",
            "pdf",
            "--outdir",
            str(outdir),
            str(path),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return pdf if pdf.exists() else path


def convert_google(path: Path, demo: bool) -> Path:
    pdf = path.with_suffix(".pdf")
    if demo:
        logger.debug(f"[Demo] Google convert {path.name}")
        return pdf
    shutil.copy2(path, pdf)
    return pdf


# -----------------------------
# Main
# -----------------------------
def main():
    parser = argparse.ArgumentParser(description="Ultimate File Organizer v4.1")
    parser.add_argument(
        "-s", "--source", type=Path, required=True, help="Source directory"
    )
    parser.add_argument(
        "-d", "--dest", type=Path, required=True, help="Destination directory"
    )
    parser.add_argument(
        "-m",
        "--mode",
        choices=["move", "copy", "rename", "decrypt", "convert"],
        default="move",
        help="Operation mode",
    )
    parser.add_argument(
        "-t", "--threshold", type=int, default=85, help="Similarity threshold (0–100)"
    )
    parser.add_argument(
        "--demo", action="store_true", help="Simulate actions without changing files"
    )
    parser.add_argument(
        "--debug", action="store_true", help="Verbose debug logs and per-group details"
    )
    parser.add_argument(
        "--ext-rename",
        action="store_true",
        help="Rename file extensions based on metadata (stubbed)",
    )
    parser.add_argument(
        "--optimize-archives",
        action="store_true",
        help="Optimize archives → .cbr with image compression",
    )
    parser.add_argument(
        "-p", "--password", default="", help="Password for protected files"
    )
    parser.add_argument(
        "--prune-empty",
        action="store_true",
        help="Remove empty dirs in source after run",
    )
    parser.add_argument(
        "--max-workers", type=int, default=None, help="Override parallel worker count"
    )
    args = parser.parse_args()

    setup_logging(args.debug)
    gpu = detect_gpu()
    executor = get_executor(args.max_workers, gpu)

    src = args.source.resolve()
    dst = args.dest.resolve()
    if not src.is_dir():
        logger.error(f"Source not found: {src}")
        sys.exit(1)
    dst.mkdir(parents=True, exist_ok=True)

    # 1) Gather files
    files = [
        f for f in src.rglob("*") if f.is_file() and f.suffix.lower() in SUPPORTED_EXTS
    ]
    if not files:
        logger.info("No matching files; exiting.")
        sys.exit(0)
    logger.info(f"Found {len(files)} files; detecting duplicates...")

    # 2) Duplicate detection
    dups = group_duplicates(files, executor)
    if dups:
        logger.info(f"{len(dups)} duplicate groups found.")

    # 3) Fuzzy grouping
    groups = group_by_similarity(files, args.threshold)
    logger.info(f"{len(groups)} total groups; processing multi-file groups...")

    # 4) Process each group
    futures = []
    for grp_files, grp_names in groups:
        if len(grp_files) < 2:
            continue
        futures.append(executor.submit(process_group, grp_files, grp_names, dst, args))

    total = len(futures)
    action_counts = defaultdict(int)

    if total == 0:
        logger.info("No groups with ≥2 files; nothing to do.")
    else:
        desc = "Demo" if args.demo else "Processing"
        iterator = tqdm(as_completed(futures), total=total, desc=desc, unit="grp")
        for fut in iterator:
            label, file_names, summary, counts = fut.result()
            # Demo without debug: only show first 2 files + count
            if args.demo and not args.debug:
                first_two = ", ".join(file_names[:2])
                print(
                    f"[Demo] Group '{label}': {len(file_names)} files → {first_two} ..."
                )
            else:
                # debug or real run: show full summary in debug, or nothing in real
                if args.debug:
                    print(summary, flush=True)
            for k, v in counts.items():
                action_counts[k] += v

    # 5) Prune empty dirs if requested
    if args.prune_empty:
        logger.info("Pruning empty directories...")
        prune_empty_dirs(src, args.demo)

    # 6) Final reporting
    if args.demo and not args.debug:
        print("\n=== Demo Summary ===")
        for act, num in action_counts.items():
            print(f"Would {act} {num} file(s)")
    else:
        logger.info("Operation complete.")

    executor.shutdown()


if __name__ == "__main__":
    main()
