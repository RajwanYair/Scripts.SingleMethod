#!/usr/bin/env python3
"""
Sort Media — Fast, Safe, and Reviewable

Organizes images (and optionally other media) by type and date taken.
- Extracts dates from EXIF/containers (exiftool/mediainfo/Pillow/hachoir).
- Normalizes names safely (optional translation).
- Optional password removal (PDF/Office/ZIP) when explicitly enabled.
- Copies or moves, with collision-safe renaming and duplicate checks (MD5 only on collision).
- Dry-run mode with a manifest to preview all planned actions.
- Threaded by default; processes optional.
- Optional grouping of similar filenames into series folders (union-find).

Dependencies:
  - Required: Python 3.8+
  - Optional tools: exiftool, mediainfo, qpdf, msoffcrypto-cli, 7z
  - Optional modules: Pillow, tqdm, hachoir
Install (Linux):
  sudo apt-get update
  sudo apt-get install -y libimage-exiftool-perl mediainfo qpdf p7zip-full
  pip install pillow tqdm hachoir

Windows (PowerShell, with Chocolatey):
  choco install exiftool mediainfo ffmpeg 7zip.install
  pip install pillow tqdm hachoir
"""

import os
import re
import sys
import json
import shutil
import argparse
import hashlib
import subprocess
import threading
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Optional modules
try:
    from PIL import Image, ExifTags
    PIL_AVAILABLE = True
except Exception:
    PIL_AVAILABLE = False

try:
    from hachoir.parser import createParser
    from hachoir.metadata import extractMetadata
    HACHOIR_AVAILABLE = True
except Exception:
    HACHOIR_AVAILABLE = False

try:
    from tqdm import tqdm
    TQDM_AVAILABLE = True
except Exception:
    TQDM_AVAILABLE = False

# -----------------------------
# Configuration and categories
# -----------------------------

SAFE_ALIAS_EXT = {
    # Safe aliasing only (container-compatible or purely cosmetic)
    "jpeg": "jpg",
    "tiff": "tif",
    # do NOT auto-convert doc/xls/ppt/cbr/cbz — unsafe without conversion
}

IMAGE_EXT = {
    "jpg", "jpeg", "png", "gif", "bmp", "tif", "tiff", "webp", "heic",
    "cr2", "nef", "arw", "dng", "rf2", "raf", "rw2", "orf", "pef", "srw"
}
VIDEO_EXT = {"mp4", "mov", "avi", "mkv", "wmv", "flv", "webm", "m4v", "3gp", "mts", "mxf"}
AUDIO_EXT = {"mp3", "wav", "flac", "aac", "m4a", "ogg", "wma", "alac"}
ARCHIVE_EXT = {"zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso"}
DOC_EXT = {"pdf", "docx", "doc", "pptx", "ppt", "xlsx", "xls", "odt", "ods", "odp", "epub", "rtf", "txt", "csv"}

PASSWORD_PROTECTED_EXT = {"pdf", "docx", "xlsx", "pptx", "zip"}
DEFAULT_PASSWORDS = ["@Manhwa_Arena", r"\@Manhwa_Arena"]

DEFAULT_DEST = Path("/mnt/t/newPictures")

# -----------------------------
# Args
# -----------------------------

def parse_args():
    p = argparse.ArgumentParser(description="Sort media by type and capture date with dry-run and verbose options.")
    p.add_argument("--source", type=str, default=str(Path.cwd()), help="Source directory to scan (default: CWD)")
    p.add_argument("--dest", type=str, default=str(DEFAULT_DEST), help="Destination directory")
    p.add_argument("--action", choices=["copy", "move"], default="copy", help="Transfer mode (default: copy)")
    p.add_argument("--threads", type=int, default=0, help="Number of worker threads/processes (default: auto)")
    p.add_argument("--executor", choices=["thread", "process"], default="thread", help="Concurrency model (default: thread)")
    p.add_argument("--dry-run", action="store_true", help="Preview actions without changing files")
    p.add_argument("--verbose", action="store_true", help="Print detailed logs to console")
    p.add_argument("--logfile", type=str, default="", help="Path to log file (default: dest/sort_media.log)")
    p.add_argument("--group", action="store_true", help="Group similar filenames into series folders")
    p.add_argument("--group-threshold", type=float, default=0.90, help="Similarity threshold for grouping (0-1)")
    p.add_argument("--undated-policy", choices=["skip", "use-mtime", "put-undated"], default="use-mtime",
                   help="How to handle files with no date metadata (default: use-mtime)")
    p.add_argument("--images-only", action="store_true", default=True, help="Process only image files (default: true)")
    p.add_argument("--all", action="store_true", help="Process all known types (images, video, audio, docs, archives)")
    p.add_argument("--include-ext", type=str, default="", help="Comma-separated list of extra extensions to include")
    p.add_argument("--translate-name", action="store_true", help="Attempt to translate filename words to English")
    p.add_argument("--remove-passwords", action="store_true", help="Attempt to remove passwords from protected files")
    p.add_argument("--passwords", type=str, default="", help="Comma-separated password candidates")
    return p.parse_args()

# -----------------------------
# Utilities and logging
# -----------------------------

def command_exists(cmd: str) -> bool:
    return shutil.which(cmd) is not None

class Logger:
    def __init__(self, logfile: Path, verbose: bool):
        self.logfile = logfile
        self.verbose = verbose
        self.lock = threading.Lock()
        if logfile:
            logfile.parent.mkdir(parents=True, exist_ok=True)
            with open(logfile, "w", encoding="utf-8") as f:
                f.write("=== Sort Media Log ===\n")

    def log(self, msg: str):
        ts = datetime.now().strftime("[%Y-%m-%d %H:%M:%S]")
        line = f"{ts} {msg}"
        with self.lock:
            if self.verbose:
                print(line)
            if self.logfile:
                with open(self.logfile, "a", encoding="utf-8") as f:
                    f.write(line + "\n")

# -----------------------------
# Normalization and parsing
# -----------------------------

def normalize_ext(ext: str) -> str:
    e = ext.lower().lstrip(".")
    if e in SAFE_ALIAS_EXT:
        return SAFE_ALIAS_EXT[e]
    return e

def clean_filename(name: str) -> str:
    # Keep alnum, unicode word, dot, dash, underscore; collapse multiple underscores.
    name = re.sub(r"[^\w\.-]+", "_", name)
    name = re.sub(r"_+", "_", name)
    return name.strip("_")

def detect_category(ext: str) -> str:
    e = normalize_ext(ext)
    if e in IMAGE_EXT:
        return "images"
    if e in VIDEO_EXT:
        return "videos"
    if e in AUDIO_EXT:
        return "audio"
    if e in DOC_EXT:
        return "documents"
    if e in ARCHIVE_EXT:
        return "archives"
    return "other"

def parse_any_date(s: str) -> Optional[Tuple[str, str, str]]:
    """
    Return (YYYY, MM, DD) if parsable from various formats.
    """
    # Common forms: 2020:03:12 15:23:11+02:00, 2020-03-12, 20200312, 12-03-2020, etc.
    if not s:
        return None
    s = s.strip()
    # 1) ISO or EXIF with separators
    m = re.search(r"(?P<Y>\d{4})[:\-\/](?P<M>\d{2})[:\-\/](?P<D>\d{2})", s)
    if m:
        Y, M, D = m.group("Y"), m.group("M"), m.group("D")
        return Y, M, D
    # 2) Compact yyyymmdd
    m = re.search(r"(?P<Y>\d{4})(?P<M>\d{2})(?P<D>\d{2})", s)
    if m:
        return m.group("Y"), m.group("M"), m.group("D")
    # 3) dd-mm-yyyy or dd_mm_yyyy
    m = re.search(r"(?P<D>\d{2})[-_\s\/](?P<M>\d{2})[-_\s\/](?P<Y>\d{4})", s)
    if m:
        return m.group("Y"), m.group("M"), m.group("D")
    return None

def safe_join(*parts) -> Path:
    return Path(*parts)

# -----------------------------
# External metadata extraction
# -----------------------------

def exiftool_dates(path: Path) -> Optional[str]:
    """
    Try to extract date strings using exiftool in a single call.
    Returns a raw date string if found.
    """
    if not command_exists("exiftool"):
        return None
    try:
        out = subprocess.check_output(
            [
                "exiftool", "-fast", "-fast2", "-s", "-s", "-s", "-json",
                "-DateTimeOriginal", "-CreateDate", "-MediaCreateDate",
                "-QuickTime:CreateDate", "-FileModifyDate",
                str(path)
            ],
            stderr=subprocess.DEVNULL
        )
        data = json.loads(out.decode("utf-8", errors="ignore"))
        if not data or not isinstance(data, list):
            return None
        md = data[0]
        for key in ("DateTimeOriginal", "CreateDate", "MediaCreateDate", "QuickTime:CreateDate", "FileModifyDate"):
            if key in md and md[key]:
                return str(md[key])
    except Exception:
        return None
    return None

def mediainfo_dates(path: Path) -> Optional[str]:
    if not command_exists("mediainfo"):
        return None
    try:
        out = subprocess.check_output(
            ["mediainfo", "--Output=JSON", str(path)],
            stderr=subprocess.DEVNULL
        )
        data = json.loads(out.decode("utf-8", errors="ignore"))
        for track in data.get("media", {}).get("track", []):
            for key in ("Encoded_Date", "Tagged_Date", "Mastered_date", "Recorded_Date"):
                val = track.get(key)
                if val:
                    return str(val)
    except Exception:
        return None
    return None

def pillow_dates(path: Path) -> Optional[str]:
    if not PIL_AVAILABLE:
        return None
    try:
        img = Image.open(path)
        exif = img._getexif()
        if not exif:
            return None
        for tag, value in exif.items():
            name = ExifTags.TAGS.get(tag, tag)
            if name in ("DateTimeOriginal", "DateTime"):
                return str(value)
    except Exception:
        return None
    return None

def hachoir_dates(path: Path) -> Optional[str]:
    if not HACHOIR_AVAILABLE:
        return None
    try:
        parser = createParser(str(path))
        if not parser:
            return None
        md = extractMetadata(parser)
        if md and md.has("creation_date"):
            d = md.get("creation_date")
            return str(d)
    except Exception:
        return None
    return None

def stat_mtime_date(path: Path) -> Optional[str]:
    try:
        ts = path.stat().st_mtime
        dt = datetime.fromtimestamp(ts)
        return dt.strftime("%Y:%m:%d %H:%M:%S")
    except Exception:
        return None

def filename_dates(path: Path) -> Optional[str]:
    s = path.name
    m = parse_any_date(s)
    if m:
        return f"{m[0]}:{m[1]}:{m[2]}"
    return None

def extract_ymd(path: Path, category: str, undated_policy: str, logger: Logger) -> Optional[Tuple[str, str, str, str]]:
    """
    Returns (YYYY, MM, DD, raw_source_string) or None.
    Respects undated_policy.
    """
    candidates: List[Optional[str]] = []
    # Priority: exiftool → mediainfo (if video) → pillow → hachoir → filename → mtime
    candidates.append(exiftool_dates(path))
    if category == "videos":
        candidates.append(mediainfo_dates(path))
    candidates.append(pillow_dates(path))
    candidates.append(hachoir_dates(path))
    candidates.append(filename_dates(path))

    raw = next((c for c in candidates if c), None)
    if not raw:
        if undated_policy == "use-mtime":
            raw = stat_mtime_date(path)
        elif undated_policy == "put-undated":
            return ("undated", "undated", "undated", "undated")
        else:
            return None

    ymd = parse_any_date(raw)
    if ymd:
        return (*ymd, raw)
    # fallback to stat if allowed
    if undated_policy == "use-mtime":
        raw2 = stat_mtime_date(path)
        if raw2:
            ymd2 = parse_any_date(raw2)
            if ymd2:
                return (*ymd2, raw2)
    if undated_policy == "put-undated":
        return ("undated", "undated", "undated", raw)
    return None

# -----------------------------
# Password removal (opt-in)
# -----------------------------

def remove_pdf_password(path: Path, passwords: List[str], logger: Logger, dry_run: bool) -> bool:
    if not command_exists("qpdf"):
        logger.log("qpdf not found; cannot remove PDF password.")
        return False
    try:
        out = subprocess.check_output(["qpdf", "--show-encryption", str(path)], stderr=subprocess.DEVNULL).decode()
        if "encrypted" not in out.lower():
            return True
    except Exception:
        pass
    for pwd in passwords:
        tmp = path.with_suffix(path.suffix + ".tmp.pdf")
        cmd = ["qpdf", f"--password={pwd}", "--decrypt", str(path), str(tmp)]
        if dry_run:
            logger.log(f"[DRY] Would decrypt PDF {path} using password '{pwd}'")
            return True
        rc = subprocess.call(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if rc == 0 and tmp.exists():
            try:
                tmp.replace(path)
                logger.log(f"Removed password from PDF {path}")
                return True
            except Exception as e:
                logger.log(f"Error replacing decrypted PDF: {e}")
                tmp.unlink(missing_ok=True)
    logger.log(f"Failed to remove password from PDF {path}")
    return False

def remove_office_password(path: Path, passwords: List[str], logger: Logger, dry_run: bool) -> bool:
    if not command_exists("msoffcrypto-cli"):
        logger.log("msoffcrypto-cli not found; cannot remove Office password.")
        return False
    for pwd in passwords:
        tmp = path.with_suffix(path.suffix + ".tmp")
        cmd = ["msoffcrypto-cli", str(path), str(tmp), "-p", pwd]
        if dry_run:
            logger.log(f"[DRY] Would decrypt Office file {path} using password '{pwd}'")
            return True
        rc = subprocess.call(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if rc == 0 and tmp.exists():
            try:
                tmp.replace(path)
                logger.log(f"Removed password from Office file {path}")
                return True
            except Exception as e:
                logger.log(f"Error replacing decrypted Office file: {e}")
                tmp.unlink(missing_ok=True)
    logger.log(f"Failed to remove password from Office file {path}")
    return False

def remove_zip_password(path: Path, passwords: List[str], logger: Logger, dry_run: bool) -> bool:
    if not command_exists("7z"):
        logger.log("7z not found; cannot remove ZIP password.")
        return False
    # Check if encrypted
    try:
        out = subprocess.check_output(["7z", "l", str(path)], stderr=subprocess.DEVNULL).decode(errors="ignore")
        if re.search(r"Encrypted\s*=\s*No", out, re.IGNORECASE):
            return True
    except Exception:
        pass
    for pwd in passwords:
        temp_dir = path.parent / (path.stem + "_tmp_unpack")
        new_zip = path.with_suffix(path.suffix + ".new")
        if dry_run:
            logger.log(f"[DRY] Would remove ZIP password for {path} using '{pwd}'")
            return True
        try:
            temp_dir.mkdir(exist_ok=True)
            rc = subprocess.call(["7z", "x", str(path), f"-o{temp_dir}", f"-p{pwd}", "-y"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if rc != 0:
                shutil.rmtree(temp_dir, ignore_errors=True)
                continue
            # Repack contents into a fresh archive without password
            if new_zip.exists():
                new_zip.unlink()
            rc2 = subprocess.call(["7z", "a", str(new_zip), "."], cwd=temp_dir,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if rc2 == 0 and new_zip.exists():
                new_zip.replace(path)
                shutil.rmtree(temp_dir, ignore_errors=True)
                logger.log(f"Removed password from ZIP {path}")
                return True
        except Exception as e:
            logger.log(f"ZIP password removal error: {e}")
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
    logger.log(f"Failed to remove password from ZIP {path}")
    return False

def maybe_remove_password(path: Path, logger: Logger, enabled: bool, passwords: List[str], dry_run: bool):
    if not enabled:
        return
    ext = normalize_ext(path.suffix)
    if ext not in PASSWORD_PROTECTED_EXT:
        return
    if ext == "pdf":
        remove_pdf_password(path, passwords, logger, dry_run)
    elif ext in {"docx", "xlsx", "pptx"}:
        remove_office_password(path, passwords, logger, dry_run)
    elif ext == "zip":
        remove_zip_password(path, passwords, logger, dry_run)

# -----------------------------
# Transfer and collision logic
# -----------------------------

def md5sum(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def plan_target_name(src: Path, y: str, m: str, d: str) -> str:
    # Remove any leading 8-digit date prefix like 20240101_
    base = src.name
    name_part, ext = os.path.splitext(base)
    name_part = re.sub(r"^\d{8}_", "", name_part, flags=re.IGNORECASE)
    name_part = clean_filename(name_part)
    date_prefix = f"{y}{m}{d}" if y.isdigit() else "undated"
    return f"{date_prefix}_{name_part}{ext}"

def transfer(src: Path, dst: Path, action: str, dry_run: bool, logger: Logger):
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dry_run:
        logger.log(f"[DRY] Would {action} {src} -> {dst}")
        return
    if action == "move":
        shutil.move(str(src), str(dst))
    else:
        shutil.copy2(str(src), str(dst))

def resolve_collision(src: Path, dst: Path, action: str, dry_run: bool, logger: Logger) -> Path:
    """
    If dst exists, determine if identical (size+md5) -> skip; else add _1, _2...
    Returns the final destination path or None if skipped as duplicate.
    """
    if not dst.exists():
        transfer(src, dst, action, dry_run, logger)
        return dst

    # Check identical
    try:
        if src.stat().st_size == dst.stat().st_size:
            if md5sum(src) == md5sum(dst):
                logger.log(f"Duplicate detected, skipping: {src} matches {dst}")
                return None
    except Exception as e:
        logger.log(f"Error comparing files: {e}")

    # Find unique suffix
    base, ext = os.path.splitext(dst.name)
    idx = 1
    while True:
        cand = dst.with_name(f"{base}_{idx}{ext}")
        if not cand.exists():
            transfer(src, cand, action, dry_run, logger)
            return cand
        idx += 1

# -----------------------------
# Grouping similar files (union-find)
# -----------------------------

class DSU:
    def __init__(self):
        self.p = {}

    def find(self, x):
        if x not in self.p:
            self.p[x] = x
        if self.p[x] != x:
            self.p[x] = self.find(self.p[x])
        return self.p[x]

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra

def similarity(a: str, b: str) -> float:
    # Light-weight Jaccard of character 3-grams
    def grams(s: str):
        s = s.lower()
        return {s[i:i+3] for i in range(max(1, len(s)-2))}
    ga, gb = grams(a), grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)

def group_similar(folder: Path, threshold: float, dry_run: bool, logger: Logger):
    try:
        files = [f for f in folder.iterdir() if f.is_file()]
    except Exception as e:
        logger.log(f"Grouping error opening {folder}: {e}")
        return
    names = [f.name for f in files]
    bases = [re.sub(r"^\d{8}_", "", os.path.splitext(n)[0]) for n in names]
    dsu = DSU()
    n = len(bases)
    for i in range(n):
        for j in range(i+1, n):
            if similarity(bases[i], bases[j]) >= threshold:
                dsu.union(i, j)
    groups: Dict[int, List[int]] = {}
    for i in range(n):
        r = dsu.find(i)
        groups.setdefault(r, []).append(i)
    for gidx, idxs in groups.items():
        if len(idxs) < 2:
            continue
        representative = names[min(idxs)]
        series_dir = folder / f"series_{clean_filename(os.path.splitext(representative)[0])}"
        if dry_run:
            logger.log(f"[DRY] Would create series folder {series_dir} and move {len(idxs)} files")
            continue
        series_dir.mkdir(exist_ok=True)
        for i in idxs:
            src = folder / names[i]
            dst = series_dir / names[i]
            try:
                shutil.move(str(src), str(dst))
            except Exception as e:
                logger.log(f"Error moving into series: {e}")
        logger.log(f"Grouped {len(idxs)} files into {series_dir}")

# -----------------------------
# Core processing
# -----------------------------

def should_process_ext(ext: str, args) -> bool:
    e = normalize_ext(ext)
    included = set()
    if args.all:
        included |= IMAGE_EXT | VIDEO_EXT | AUDIO_EXT | DOC_EXT | ARCHIVE_EXT
    else:
        if args.images_only:
            included |= IMAGE_EXT
    if args.include_ext:
        included |= {normalize_ext(x) for x in args.include_ext.split(",") if x.strip()}
    return e in included

def process_one(path: Path, args, dest: Path, logger: Logger) -> Optional[Dict]:
    try:
        if not path.is_file():
            return None
        ext = normalize_ext(path.suffix)
        if not should_process_ext(ext, args):
            return None

        category = detect_category(ext)
        # Optional password removal
        passwords = [x for x in (args.passwords.split(",") if args.passwords else DEFAULT_PASSWORDS) if x]
        maybe_remove_password(path, logger, args.remove_passwords, passwords, args.dry_run)

        # Extract date info
        ymd = extract_ymd(path, category, args.undated_policy, logger)
        if not ymd:
            logger.log(f"No date for {path}; policy={args.undated_policy}; skipping")
            return None
        y, m, d, raw = ymd

        # Build target dir and filename
        target_dir = safe_join(dest, category, ext, y, m)
        new_name = plan_target_name(path, y, m, d)
        dst = target_dir / new_name

        # Transfer with collision handling
        final_dst = resolve_collision(path, dst, args.action, args.dry_run, logger)

        return {
            "src": str(path),
            "dst": str(final_dst) if final_dst else "",
            "category": category,
            "ext": ext,
            "date": {"Y": y, "M": m, "D": d, "raw": raw},
            "action": args.action,
            "status": "planned" if args.dry_run else ("skipped-duplicate" if final_dst is None else "done")
        }
    except Exception as e:
        logger.log(f"Error processing {path}: {e}")
        return {"src": str(path), "error": str(e)}

def gather_files(root: Path, dest: Path) -> List[Path]:
    files = []
    dest_real = dest.resolve()
    for dirpath, _, filenames in os.walk(root):
        d = Path(dirpath).resolve()
        # Skip scanning inside dest
        try:
            if str(d).startswith(str(dest_real)):
                continue
        except Exception:
            pass
        for fn in filenames:
            files.append((d / fn))
    return files

def detect_gpu(logger: Logger):
    # Log basic GPU info if available (informational)
    for cmd in (["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                ["wmic", "path", "win32_VideoController", "get", "name"]):
        try:
            if command_exists(cmd[0]):
                out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL).decode(errors="ignore").strip()
                if out:
                    logger.log(f"GPU detected: {out.splitlines()[0]}")
                    return
        except Exception:
            continue

def auto_threads(args_threads: int) -> int:
    if args_threads and args_threads > 0:
        return args_threads
    cpus = os.cpu_count() or 4
    return min(32, max(4, cpus * 2))  # IO-bound default

def main():
    args = parse_args()
    source = Path(args.source).resolve()
    dest = Path(args.dest).resolve()
    logfile = Path(args.logfile) if args.logfile else dest / "sort_media.log"
    logger = Logger(logfile, args.verbose)

    # Header
    logger.log(f"Source: {source}")
    logger.log(f"Destination: {dest}")
    logger.log(f"Action: {args.action} | Executor: {args.executor}")
    logger.log(f"Threads: {auto_threads(args.threads)} | Dry-run: {args.dry_run} | Verbose: {args.verbose}")
    logger.log(f"Images-only: {args.images_only} | All-types: {args.all} | Extra: {args.include_ext}")
    logger.log(f"Undated policy: {args.undated_policy} | Group: {args.group} @ {args.group_threshold}")
    try:
        detect_gpu(logger)
    except Exception:
        pass

    dest.mkdir(parents=True, exist_ok=True)

    files = gather_files(source, dest)
    logger.log(f"Total found files: {len(files)}")

    workers = auto_threads(args.threads)
    Executor = ThreadPoolExecutor if args.executor == "thread" else ProcessPoolExecutor

    plans = []
    pbar = tqdm(total=len(files), desc="Processing") if TQDM_AVAILABLE and args.verbose else None
    with Executor(max_workers=workers) as ex:
        futs = [ex.submit(process_one, f, args, dest, logger) for f in files]
        for fut in as_completed(futs):
            res = fut.result()
            if res:
                plans.append(res)
            if pbar:
                pbar.update(1)
    if pbar:
        pbar.close()

    # Write manifest of actions for auditing/dry-run review
    manifest = dest / ("dryrun_manifest.json" if args.dry_run else "run_manifest.json")
    try:
        with open(manifest, "w", encoding="utf-8") as f:
            json.dump(plans, f, ensure_ascii=False, indent=2)
        logger.log(f"Wrote manifest: {manifest}")
    except Exception as e:
        logger.log(f"Error writing manifest: {e}")

    # Optional grouping
    if args.group:
        logger.log("Grouping similar files into series folders...")
        for root, dirs, _ in os.walk(dest):
            for d in dirs:
                group_similar(Path(root) / d, args.group_threshold, args.dry_run, logger)

    logger.log("All operations finished.")

if __name__ == "__main__":
    main()
