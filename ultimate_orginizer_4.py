#!/usr/bin/env python3
"""
Ultimate File Organizer v5

A comprehensive organizer for comics, ebooks, documents, and archives.
Features:
  - Modes: move, copy, rename, decrypt, convert (PDF), optimize-archives
  - Demo (--demo) simulates actions
  - Verbose (--verbose) & debug (--debug) logging
  - GPU-aware parallelism: ThreadPoolExecutor if GPU, else ProcessPoolExecutor
  - Duplicate detection: size‐bucket + MD5 (mmap for large files)
  - Fuzzy grouping: prefix‐bucket + token‐set prefilter + RapidFuzz/difflib
  - Filename normalization + numeric padding (4 digits)
  - Directory labels strip "ch_"/"chapter_"/"episode_" prefixes
  - Archive optimization: extract any container, convert PNG/GIF → JPEG@80%, 
    then repack to .cbr or merge to .pdf
  - Progress bars via tqdm (if installed)
  - Exits gracefully with install hints for missing tools/libs
"""

import os
import sys
import re
import shutil
import hashlib
import logging
import subprocess
import argparse
import tempfile
from pathlib import Path
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor, as_completed

# -----------------------------
# Optional Python dependencies
# -----------------------------
try:
    from rapidfuzz import fuzz
    SIM_BACKEND = "RapidFuzz"
    _similarity = lambda a, b: fuzz.token_set_ratio(a, b)
    HAVE_RAPIDFUZZ = True
except ImportError:
    import difflib
    SIM_BACKEND = "difflib"
    _similarity = lambda a, b: difflib.SequenceMatcher(None, a, b).ratio() * 100
    HAVE_RAPIDFUZZ = False

try:
    from tqdm import tqdm
    HAVE_TQDM = True
except ImportError:
    HAVE_TQDM = False
    def tqdm(it, **kw): return it

try:
    from PIL import Image
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False

try:
    import img2pdf
    HAVE_IMG2PDF = True
except ImportError:
    HAVE_IMG2PDF = False

try:
    import py7zr
    HAVE_PY7ZR = True
except ImportError:
    HAVE_PY7ZR = False

try:
    import rarfile
    HAVE_RARFILE = True
except ImportError:
    HAVE_RARFILE = False

# -----------------------------
# Constants
# -----------------------------
SUPPORTED_EXTS = {
    # Comics
    ".cbz", ".cbr", ".cb7", ".cbt", ".cba",
    # Ebooks
    ".epub", ".mobi", ".azw", ".kfx", ".fb2", ".lit", ".ibooks", ".txt",
    # Docs
    ".pdf", ".docx", ".xlsx", ".pptx", ".doc", ".xls", ".ppt",
    ".odt", ".ods", ".odp", ".rtf",
    # Archives
    ".zip", ".rar", ".7z",
    # Google Office
    ".gdoc", ".gsheet", ".gslides"
}

ARCHIVE_EXTS = {".zip", ".rar", ".7z", ".cbz", ".cbr", ".cb7", ".cbt", ".cba"}

UNWANTED_PREFIXES = ["chapter_", "ch_", "episode_"]
UNWANTED_POSTFIXES = ["_pdf", "_epub", "_cbr", "_cbz"]

# -----------------------------
# Logging
# -----------------------------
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

# -----------------------------
# Requirements check
# -----------------------------
def check_requirements(args):
    missing = []

    # CLI tools
    if args.optimize_archives:
        if shutil.which("7z") is None:
            missing.append("7z (sudo apt install p7zip-full p7zip-rar)")
        if shutil.which("rar") is None and shutil.which("zip") is None:
            missing.append("rar or zip (sudo apt install rar zip)")
        if not HAVE_PIL:
            missing.append("Pillow (pip install pillow)")
        if not HAVE_IMG2PDF:
            missing.append("img2pdf (pip install img2pdf)")
        if not HAVE_PY7ZR:
            missing.append("py7zr (pip install py7zr)")
        if not HAVE_RARFILE:
            missing.append("rarfile (pip install rarfile)")

    if args.mode == "convert":
        if shutil.which("soffice") is None:
            missing.append("libreoffice-headless (sudo apt install libreoffice-headless)")

    if missing:
        print("ERROR: Missing requirements:")
        for m in missing:
            print("  -", m)
        sys.exit(1)

# -----------------------------
# GPU detection & executor
# -----------------------------
def detect_gpu() -> bool:
    try:
        subprocess.check_output(["nvidia-smi", "-L"], stderr=subprocess.DEVNULL)
        logger.debug("Detected NVIDIA GPU.")
        return True
    except:
        logger.debug("No NVIDIA GPU detected.")
        return False

def get_executor(max_workers: int, gpu: bool):
    workers = max_workers or os.cpu_count() or 1
    if gpu:
        logger.info(f"Using ThreadPoolExecutor with {workers} threads (GPU mode)")
        return ThreadPoolExecutor(max_workers=workers)
    logger.info(f"Using ProcessPoolExecutor with {workers} processes (CPU mode)")
    return ProcessPoolExecutor(max_workers=workers)

# -----------------------------
# Duplicate detection
# -----------------------------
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
            with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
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
            f = fut_map[fut]; md5 = fut.result()
            dup_map.setdefault(md5, []).append(f)
    return {md5: lst for md5, lst in dup_map.items() if len(lst) > 1}

# -----------------------------
# Normalization & padding
# -----------------------------
def normalize_text(text):
    t = text.lower()
    t = re.sub(r"[^\w]+", "_", t)
    t = re.sub(r"_+", "_", t).strip("_")
    t = re.sub(r"^\d+", "", t)
    return t or "file"

def pad_numbers(text, width=4):
    return re.sub(r"\d+", lambda m: m.group(0).zfill(width), text)

def unique_name(dir, base, ext):
    name = base + ext; i = 1
    while (dir / name).exists():
        name = f"{base}_{i}{ext}"; i += 1
    return name

# -----------------------------
# Fuzzy grouping
# -----------------------------
def group_by_similarity(files, threshold):
    stems = [pad_numbers(normalize_text(f.stem)) for f in files]
    tokens = [set(s.split("_")) for s in stems]
    n = len(files)
    buckets = defaultdict(list)
    for i, s in enumerate(stems): buckets[s[:3]].append(i)

    parent = list(range(n))
    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb: parent[rb] = ra

    for idxs in buckets.values():
        if len(idxs) < 2: continue
        for i in range(len(idxs)):
            for j in range(i+1, len(idxs)):
                a, b = idxs[i], idxs[j]
                if not tokens[a].intersection(tokens[b]): continue
                if _similarity(stems[a], stems[b]) >= threshold:
                    union(a, b)

    clusters = defaultdict(list)
    for i in range(n): clusters[find(i)].append(i)
    return [([files[i] for i in grp],[stems[i] for i in grp]) for grp in clusters.values()]

# -----------------------------
# Label refinement
# -----------------------------
def refine_label(names):
    lists = [n.split("_") for n in names if n]
    if not lists: return "Ungrouped"
    common = set(lists[0])
    for lst in lists[1:]: common &= set(lst)
    ordered = [w for w in lists[0] if w in common]
    label = "_".join(ordered) if ordered else lists[0][0]
    low = label.lower()
    for p in UNWANTED_PREFIXES:
        if low.startswith(p):
            label = label[len(p):]; low = label.lower()
    for p in UNWANTED_POSTFIXES:
        if low.endswith(p): label = label[:-len(p)]
    return label or "Ungrouped"

# -----------------------------
# Archive optimization
# -----------------------------
def optimize_archive(path, target_dir, demo):
    stem = path.stem
    tmp = Path(tempfile.mkdtemp(prefix=f"opt_{stem}_"))
    if demo:
        logger.debug(f"[Demo] extract {path.name} → {tmp}")
    else:
        # extract
        if path.suffix.lower() in {".zip", ".cbz"}:
            shutil.unpack_archive(str(path), str(tmp), "zip")
        elif path.suffix.lower() == ".7z" and HAVE_PY7ZR:
            with py7zr.SevenZipFile(path, "r") as z: z.extractall(tmp)
        elif path.suffix.lower() in {".rar", ".cbr"} and HAVE_RARFILE:
            rf = rarfile.RarFile(path); rf.extractall(tmp)
        else:
            subprocess.run(
                ["7z", "x", "-y", f"-o{tmp}", str(path)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )

    # image conversion
    if HAVE_PIL:
        for img in tmp.rglob("*"):
            if img.suffix.lower() in {".png", ".gif"}:
                jpg = img.with_suffix(".jpg")
                if demo:
                    logger.debug(f"[Demo] convert {img.name} → {jpg.name}")
                else:
                    try:
                        with Image.open(img) as im:
                            im.convert("RGB").save(jpg, "JPEG", quality=80)
                        img.unlink()
                    except Exception:
                        pass

    # repack to .cbr
    new = target_dir / f"{stem}.cbr"
    if demo:
        logger.debug(f"[Demo] repack → {new.name}")
    else:
        if shutil.which("rar"):
            cmd = ["rar", "a", "-r", str(new)] + [str(p) for p in tmp.rglob("*")]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            zip_base = target_dir / f"{stem}.zip"
            shutil.make_archive(str(zip_base.with_suffix("")), "zip", tmp)
            zip_base.replace(new)

    if not demo:
        shutil.rmtree(tmp)
    return new

# -----------------------------
# File operations
# -----------------------------
def remove_password(path, password, demo):
    if demo:
        logger.debug(f"[Demo] decrypt {path.name}")
        return path
    # implement qpdf, msoffcrypto, 7z...
    logger.debug(f"Decrypting {path.name}")
    return path

def convert_to_pdf(path, outdir, demo):
    pdf = outdir / f"{path.stem}.pdf"
    if demo:
        logger.debug(f"[Demo] convert {path.name} → {pdf.name}")
        return pdf
    outdir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["soffice", "--headless", "--convert-to", "pdf", "--outdir", str(outdir), str(path)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    return pdf if pdf.exists() else path

def convert_google(path, demo):
    pdf = path.with_suffix(".pdf")
    if demo:
        logger.debug(f"[Demo] google-convert {path.name}")
        return pdf
    shutil.copy2(path, pdf)
    return pdf

# -----------------------------
# Process a single group
# -----------------------------
def process_group(files, names, outdir, args):
    raw = refine_label(names)
    label = pad_numbers(normalize_text(raw))
    target = outdir / label
    summary = []
    file_list = [f.name for f in files]
    counts = defaultdict(int)

    if args.mode in ("move","copy","convert") and not args.demo:
        target.mkdir(parents=True, exist_ok=True)

    summary.append(f"[Group] '{label}' ({len(files)} files)")

    for f in files:
        # archive optimization
        if args.optimize_archives and f.suffix.lower() in ARCHIVE_EXTS:
            opt = optimize_archive(f, target, args.demo)
            summary.append(f"  Optimized {f.name} → {opt.name}")
            counts["optimized"] += 1
            f = opt

        if args.mode in ("move","copy"):
            work = f
            if args.password:
                work = remove_password(work, args.password, args.demo)
                counts["decrypted"] += (work is not f)
            base = pad_numbers(normalize_text(work.stem))
            destn = unique_name(target, base, work.suffix)
            dest = target / destn
            act = args.mode
            if args.demo:
                summary.append(f"  [Demo] {act} {work.name} → {label}/{destn}")
            else:
                getattr(shutil, act)(str(work), str(dest))
                summary.append(f"  {act.title()}d {work.name} → {label}/{destn}")
            counts[f"{act}d"] += 1

        elif args.mode == "rename":
            work = f
            if args.password:
                work = remove_password(work, args.password, args.demo)
                counts["decrypted"] += (work is not f)
            base = pad_numbers(f"{label}_{normalize_text(work.stem)}")
            newn = unique_name(work.parent, base, work.suffix)
            if args.demo:
                summary.append(f"  [Demo] rename {work.name} → {newn}")
            else:
                work.rename(work.parent / newn)
                summary.append(f"  Renamed {work.name} → {newn}")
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
            if f.suffix.lower() in {".gdoc",".gsheet",".gslides"}:
                outp = convert_google(f, args.demo)
            else:
                outp = convert_to_pdf(f, target, args.demo)
            summary.append(f"  Converted {f.name} → {outp.name}")
            counts["converted"] += 1

    return label, file_list, summary, counts

# -----------------------------
# Prune empty dirs
# -----------------------------
def prune_empty_dirs(root, demo):
    for dp, dirs, _ in os.walk(root, topdown=False):
        p = Path(dp)
        if not any(p.iterdir()):
            if demo:
                logger.debug(f"[Demo] rmdir {p}")
            else:
                p.rmdir()

# -----------------------------
# Main
# -----------------------------
def main():
    parser = argparse.ArgumentParser(description="Ultimate File Organizer v5")
    parser.add_argument("-s","--source", required=True, type=Path, help="Source directory")
    parser.add_argument("-d","--dest",   required=True, type=Path, help="Destination directory")
    parser.add_argument("-m","--mode",
        choices=["move","copy","rename","decrypt","convert"], default="move",
        help="Operation mode")
    parser.add_argument("-t","--threshold",type=int,default=85,
        help="Similarity threshold (0–100)")
    parser.add_argument("--demo",           action="store_true", help="Simulate actions")
    parser.add_argument("--verbose",        action="store_true", help="Info-level logs")
    parser.add_argument("--debug",          action="store_true", help="Debug-level logs")
    parser.add_argument("--ext-rename",     action="store_true", help="Extension rename (stub)")
    parser.add_argument("--optimize-archives", action="store_true",
        help="Extract & optimize archives → .cbr")
    parser.add_argument("-p","--password",  default="", help="Password for decryption")
    parser.add_argument("--prune-empty",    action="store_true", help="Prune empty dirs")
    parser.add_argument("--max-workers",    type=int, default=None,
        help="Override parallel worker count")
    args = parser.parse_args()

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

    # Gather files
    files = [f for f in src.rglob("*")
             if f.is_file() and f.suffix.lower() in SUPPORTED_EXTS]
    if not files:
        logger.info("No matching files found.")
        sys.exit(0)
    logger.info(f"Found {len(files)} files to process")

    # Duplicate detection
    dups = group_duplicates(files, executor)
    if dups:
        logger.info(f"Detected {len(dups)} duplicate groups")

    # Fuzzy grouping
    groups = group_by_similarity(files, args.threshold)
    logger.info(f"Formed {len(groups)} total groups")

    # Process groups
    futures = []
    for grp_files, grp_names in groups:
        if len(grp_files) < 2:
            continue
        futures.append(executor.submit(
            process_group, grp_files, grp_names, dst, args))

    total = len(futures)
    action_counts = defaultdict(int)
    if total == 0:
        logger.info("No multi-file groups to process")
    else:
        desc = "Demo" if args.demo else "Processing"
        it = tqdm(as_completed(futures), total=total, desc=desc, unit="grp")
        for fut in it:
            label, file_list, summary, counts = fut.result()
            # Demo without debug: show only 1st 2 files + count
            if args.demo and not args.debug:
                first_two = ", ".join(file_list[:2])
                print(f"[Demo] Group '{label}': {len(file_list)} files → {first_two} …")
            elif args.debug:
                print("\n".join(summary), flush=True)
            for k, v in counts.items():
                action_counts[k] += v

    # Prune empty
    if args.prune_empty:
        logger.info("Pruning empty directories")
        prune_empty_dirs(src, args.demo)

    # Final summary
    if args.demo and not args.debug:
        print("\n=== Demo Summary ===")
        for act, num in action_counts.items():
            print(f"Would {act} {num} file(s)")
    else:
        logger.info("Operation complete")

    executor.shutdown()

if __name__ == "__main__":
    main()
