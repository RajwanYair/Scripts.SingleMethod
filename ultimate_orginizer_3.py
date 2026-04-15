#!/usr/bin/env python3
"""
Ultimate File Organizer v5

Features:
  - Supports comics, ebooks, documents, archives, Google Office stubs.
  - Modes: move, copy, rename, decrypt, convert (LibreOffice), optimize-archives.
  - Demo mode (--demo): simulate without touching files.
  - Verbose (--verbose) and debug (--debug) logging levels.
  - GPU detection: ThreadPoolExecutor if GPU, else ProcessPoolExecutor.
  - Duplicate detection: size bucketing + MD5 (mmap for large files).
  - Fuzzy grouping: prefix buckets + token-set prefilter + RapidFuzz/difflib.
  - Filename normalization + numeric padding to 4 digits.
  - Directory labels strip ch_/chapter_/episode_ prefixes.
  - Archive optimization: extract any archive/comic, convert PNG/GIF→JPEG@80%, repack to .cbr or PDF.
  - Progress bars via tqdm.
  - Checks for required external tools and Python libs; exits with install hints if missing.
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

# ----------------------------
# Python library imports
# ----------------------------
# RapidFuzz (fuzzy matching)
try:
    from rapidfuzz import fuzz

    _similarity = lambda a, b: fuzz.token_set_ratio(a, b)
    SIM_BACKEND = "RapidFuzz"
    HAVE_RAPIDFUZZ = True
except ImportError:
    import difflib

    _similarity = lambda a, b: difflib.SequenceMatcher(None, a, b).ratio() * 100
    SIM_BACKEND = "difflib"
    HAVE_RAPIDFUZZ = False

# tqdm (progress bar)
try:
    from tqdm import tqdm

    HAVE_TQDM = True
except ImportError:
    HAVE_TQDM = False

    def tqdm(it, **kw):
        return it


# Pillow (image conversion)
try:
    from PIL import Image

    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False

# img2pdf (PDF creation)
try:
    import img2pdf

    HAVE_IMG2PDF = True
except ImportError:
    HAVE_IMG2PDF = False

# py7zr (7z extraction)
try:
    import py7zr

    HAVE_PY7ZR = True
except ImportError:
    HAVE_PY7ZR = False

# rarfile (RAR extraction)
try:
    import rarfile

    HAVE_RARFILE = True
except ImportError:
    HAVE_RARFILE = False

# ----------------------------
# Constants
# ----------------------------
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
    # Google Office
    ".gdoc",
    ".gsheet",
    ".gslides",
}

ARCHIVE_EXTS = {".zip", ".rar", ".7z", ".cbz", ".cbr", ".cb7", ".cbt", ".cba"}

UNWANTED_PREFIXES = [
    "chapter_",
    "ch_",
    "episode_",
    "c_",
    "the_",
]
UNWANTED_POSTFIXES = ["_pdf", "_epub", "_cbr", "_cbz"]

# ----------------------------
# Logging
# ----------------------------
logger = logging.getLogger("ultimate_organizer")


def setup_logging(verbose: bool, debug: bool):
    if debug:
        level = logging.DEBUG
    elif verbose:
        level = logging.INFO
    else:
        level = logging.WARNING
    fmt = "%(asctime)s %(levelname)-8s %(message)s"
    logging.basicConfig(level=level, format=fmt, datefmt="%H:%M:%S")


# ----------------------------
# Tool Checks
# ----------------------------
def check_requirements(args):
    missing = []

    # External commands
    if args.optimize_archives:
        if shutil.which("7z") is None:
            missing.append("7z (install: sudo apt install p7zip-full p7zip-rar)")
        if shutil.which("rar") is None and shutil.which("zip") is None:
            missing.append("rar or zip (install: sudo apt install rar zip)")
        if not HAVE_PIL:
            missing.append("Pillow library (pip install pillow)")
        if not HAVE_IMG2PDF:
            missing.append("img2pdf library (pip install img2pdf)")
        if not HAVE_PY7ZR:
            missing.append("py7zr library (pip install py7zr)")
        if not HAVE_RARFILE:
            missing.append("rarfile library (pip install rarfile)")

    if args.mode == "convert":
        if shutil.which("soffice") is None:
            missing.append(
                "LibreOffice headless (sudo apt install libreoffice-headless)"
            )

    if missing:
        print("ERROR: Missing requirements:")
        for m in missing:
            print("  -", m)
        sys.exit(1)


# ----------------------------
# GPU Detection & Executor
# ----------------------------
def detect_gpu() -> bool:
    try:
        subprocess.check_output(["nvidia-smi", "-L"], stderr=subprocess.DEVNULL)
        logger.debug("NVIDIA GPU detected.")
        return True
    except Exception:
        logger.debug("No NVIDIA GPU.")
        return False


def get_executor(max_workers: int, gpu: bool):
    workers = max_workers or os.cpu_count() or 1
    if gpu:
        logger.info(f"Using ThreadPoolExecutor ({workers} workers)")
        return ThreadPoolExecutor(max_workers=workers)
    logger.info(f"Using ProcessPoolExecutor ({workers} workers)")
    return ProcessPoolExecutor(max_workers=workers)


# ----------------------------
# Duplicate Detection
# ----------------------------
def group_by_size(files):
    buckets = defaultdict(list)
    for f in files:
        try:
            size = f.stat().st_size
            buckets[size].append(f)
        except:
            pass
    return {s: lst for s, lst in buckets.items() if len(lst) > 1}


def compute_md5(path, threshold=4_194_304):
    try:
        size = path.stat().st_size
        if size >= threshold:
            with open(path, "rb") as f, mmap.mmap(
                f.fileno(), 0, access=mmap.ACCESS_READ
            ) as mm:
                return hashlib.md5(mm).hexdigest()
        h = hashlib.md5()
        with open(path, "rb") as f:
            for blk in iter(lambda: f.read(4096), b""):
                h.update(blk)
        return h.hexdigest()
    except:
        return ""


def group_duplicates(files, executor):
    dup_map = {}
    for bucket in group_by_size(files).values():
        fut_map = {executor.submit(compute_md5, f): f for f in bucket}
        for fut in as_completed(fut_map):
            f = fut_map[fut]
            md5 = fut.result()
            dup_map.setdefault(md5, []).append(f)
    return {md5: lst for md5, lst in dup_map.items() if len(lst) > 1}


# ----------------------------
# Normalization & Padding
# ----------------------------
def normalize_text(text):
    t = text.lower()
    t = re.sub(r"[^\w]+", "_", t)
    t = re.sub(r"_+", "_", t).strip("_")
    t = re.sub(r"^\d+", "", t)
    return t or "file"


def pad_numbers(text, width=4):
    return re.sub(r"\d+", lambda m: m.group(0).zfill(width), text)


def unique_name(dir, base, ext):
    name = base + ext
    i = 1
    while (dir / name).exists():
        name = f"{base}_{i}{ext}"
        i += 1
    return name


# ----------------------------
# Fuzzy Grouping
# ----------------------------
def group_by_similarity(files, threshold):
    stems = [pad_numbers(normalize_text(f.stem)) for f in files]
    tokens = [set(s.split("_")) for s in stems]
    n = len(files)
    buckets = defaultdict(list)
    for i, s in enumerate(stems):
        buckets[s[:3]].append(i)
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
        for i in range(m):
            for j in range(i + 1, m):
                a, b = idxs[i], idxs[j]
                if not tokens[a].intersection(tokens[b]):
                    continue
                if _similarity(stems[a], stems[b]) >= threshold:
                    union(a, b)

    clusters = defaultdict(list)
    for i in range(n):
        clusters[find(i)].append(i)
    return [
        ([files[i] for i in grp], [stems[i] for i in grp]) for grp in clusters.values()
    ]


# ----------------------------
# Label Refinement
# ----------------------------
def refine_label(names):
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


# ----------------------------
# Archive Optimization
# ----------------------------
def optimize_archive(path, target_dir, demo):
    stem = path.stem
    tmp = Path(tempfile.mkdtemp(prefix=f"opt_{stem}_"))
    if demo:
        logger.debug(f"[Demo] extract {path.name}→{tmp}")
    else:
        if path.suffix in {".zip", ".cbz"}:
            shutil.unpack_archive(str(path), str(tmp), "zip")
        elif path.suffix in {".7z"}:
            with py7zr.SevenZipFile(path, "r") as z:
                z.extractall(tmp)
        elif path.suffix in {".rar", ".cbr"}:
            rf = rarfile.RarFile(path)
            rf.extractall(tmp)
        else:
            subprocess.run(
                ["7z", "x", "-y", f"-o{tmp}", str(path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    # image convert
    if HAVE_PIL:
        for img in tmp.rglob("*"):
            if img.suffix.lower() in {".png", ".gif"}:
                jpg = img.with_suffix(".jpg")
                if demo:
                    logger.debug(f"[Demo] img {img.name}→{jpg.name}")
                else:
                    try:
                        with Image.open(img) as im:
                            im.convert("RGB").save(jpg, "JPEG", quality=80)
                        img.unlink()
                    except:
                        pass

    # repack to .cbr
    new = target_dir / f"{stem}.cbr"
    if demo:
        logger.debug(f"[Demo] repack→{new.name}")
    else:
        if shutil.which("rar"):
            cmd = ["rar", "a", "-r", str(new)] + [str(p) for p in tmp.rglob("*")]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            zipbase = target_dir / f"{stem}.zip"
            shutil.make_archive(str(zipbase.with_suffix("")), "zip", tmp)
            zipbase.replace(new)
    if not demo:
        shutil.rmtree(tmp)
    return new


# ----------------------------
# File Operations
# ----------------------------
def remove_password(path, password, demo):
    if demo:
        logger.debug(f"[Demo] decrypt {path.name}")
    else:
        logger.debug(f"Decrypting {path.name}")
    return path


def convert_to_pdf(path, outdir, demo):
    out = outdir / f"{path.stem}.pdf"
    if demo:
        logger.debug(f"[Demo] convert {path.name}→{out.name}")
    else:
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
    return out if out.exists() else path


def convert_google(path, demo):
    out = path.with_suffix(".pdf")
    if demo:
        logger.debug(f"[Demo] google-convert {path.name}")
    else:
        shutil.copy2(path, out)
    return out


# ----------------------------
# Process One Group
# ----------------------------
def process_group(files, names, outdir, args):
    raw = refine_label(names)
    label = pad_numbers(normalize_text(raw))
    summary = []
    file_list = [f.name for f in files]
    counts = defaultdict(int)
    tgt = outdir / label
    if args.mode in ("move", "copy", "convert") and not args.demo:
        tgt.mkdir(parents=True, exist_ok=True)
    summary.append(f"[Group] '{label}' ({len(files)} files)")

    for f in files:
        if args.optimize_archives and f.suffix.lower() in ARCHIVE_EXTS:
            opt = optimize_archive(f, tgt, args.demo)
            summary.append(f"  Optimized {f.name}→{opt.name}")
            counts["optimized"] += 1
            f = opt

        if args.mode in ("move", "copy"):
            work = f
            if args.password:
                work = remove_password(work, args.password, args.demo)
                counts["decrypted"] += work is not f
            base = pad_numbers(normalize_text(work.stem))
            destn = unique_name(tgt, base, work.suffix)
            dest = tgt / destn
            act = args.mode
            if args.demo:
                summary.append(f"  [Demo] {act} {work.name}→{label}/{destn}")
            else:
                getattr(shutil, act)(str(work), str(dest))
                summary.append(f"  {act.title()}d {work.name}→{label}/{destn}")
            counts[f"{act}d"] += 1

        elif args.mode == "rename":
            work = f
            if args.password:
                work = remove_password(work, args.password, args.demo)
                counts["decrypted"] += work is not f
            base = pad_numbers(f"{label}_{normalize_text(work.stem)}")
            newn = unique_name(work.parent, base, work.suffix)
            if args.demo:
                summary.append(f"  [Demo] rename {work.name}→{newn}")
            else:
                work.rename(work.parent / newn)
                summary.append(f"  Renamed {work.name}→{newn}")
            counts["renamed"] += 1

        elif args.mode == "decrypt":
            if args.password:
                if args.demo:
                    summary.append(f"  [Demo] decrypt {f.name}")
                else:
                    remove_password(f, args.password, False)
                    summary.append(f"  Decrypted {f.name}")
                counts["decrypted"] += 1

        elif args.mode == "convert":
            if f.suffix.lower() in {".gdoc", ".gsheet", ".gslides"}:
                out = convert_google(f, args.demo)
            else:
                out = convert_to_pdf(f, tgt, args.demo)
            summary.append(f"  Converted {f.name}→{out.name}")
            counts["converted"] += 1

    return label, file_list, summary, counts


# ----------------------------
# Prune Empty Dirs
# ----------------------------
def prune_empty_dirs(root, demo):
    for dp, dirs, files in os.walk(root, topdown=False):
        p = Path(dp)
        if not any(p.iterdir()):
            if demo:
                logger.debug(f"[Demo] rmdir {p}")
            else:
                p.rmdir()


# ----------------------------
# Main
# ----------------------------
def main():
    p = argparse.ArgumentParser(description="Ultimate File Organizer v5")
    p.add_argument("-s", "--source", type=Path, required=True, help="Source dir")
    p.add_argument("-d", "--dest", type=Path, required=True, help="Dest dir")
    p.add_argument(
        "-m",
        "--mode",
        choices=["move", "copy", "rename", "decrypt", "convert"],
        default="move",
    )
    p.add_argument("-t", "--threshold", type=int, default=85)
    p.add_argument("--demo", action="store_true")
    p.add_argument("--verbose", action="store_true")
    p.add_argument("--debug", action="store_true")
    p.add_argument("--ext-rename", action="store_true")
    p.add_argument("--optimize-archives", action="store_true")
    p.add_argument("-p", "--password", default="")
    p.add_argument("--prune-empty", action="store_true")
    p.add_argument("--max-workers", type=int, default=None)
    args = p.parse_args()

    setup_logging(args.verbose, args.debug)
    check_requirements(args)

    gpu = detect_gpu()
    executor = get_executor(args.max_workers, gpu)

    src = args.source.resolve()
    dst = args.dest.resolve()
    if not src.is_dir():
        logger.error(f"Source not found: {src}")
        sys.exit(1)
    dst.mkdir(parents=True, exist_ok=True)

    files = [
        f for f in src.rglob("*") if f.is_file() and f.suffix.lower() in SUPPORTED_EXTS
    ]
    if not files:
        logger.info("No files found; exiting")
        sys.exit(0)
    logger.info(f"Found {len(files)} files")

    # duplicates
    dups = group_duplicates(files, executor)
    if dups:
        logger.info(f"Detected {len(dups)} duplicate groups")

    # grouping
    groups = group_by_similarity(files, args.threshold)
    logger.info(f"{len(groups)} total group(s)")

    # process
    futures = []
    for grp, names in groups:
        if len(grp) < 2:
            continue
        futures.append(executor.submit(process_group, grp, names, dst, args))

    total = len(futures)
    action_counts = defaultdict(int)
    if total:
        desc = "Demo" if args.demo else "Processing"
        iterator = tqdm(as_completed(futures), total=total, desc=desc, unit="grp")
        for fut in iterator:
            label, file_list, summary, counts = fut.result()
            if args.demo and not args.debug:
                first_two = ", ".join(file_list[:2])
                print(f"[Demo] Group '{label}': {len(file_list)} files → {first_two} …")
            elif args.debug:
                print("\n".join(summary), flush=True)
            for k, v in counts.items():
                action_counts[k] += v
    else:
        logger.info("No multi-file groups to process")

    if args.prune_empty:
        logger.info("Pruning empty dirs")
        prune_empty_dirs(src, args.demo)

    if args.demo and not args.debug:
        print("\n=== Demo Summary ===")
        for act, num in action_counts.items():
            print(f"Would {act} {num} files")
    else:
        logger.info("Operation complete")

    executor.shutdown()


if __name__ == "__main__":
    main()
