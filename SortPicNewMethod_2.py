#!/usr/bin/env python3
"""
Sort Media — Fast, Safe, and Reviewable

Key features:
- Organizes media by type and date (YYYY/MM) with a canonical YYYYMMDD_ prefix.
- Cleans filenames: removes any existing date/time fragments in multiple formats before prefixing.
- Metadata extraction: exiftool (persistent -stay_open), with fallbacks (mediainfo, Pillow, hachoir, filename, mtime).
- Copy/move with best path:
  - Same-device move -> atomic rename.
  - Copy uses reflink clone (Linux FICLONE, macOS clonefile) when available; else fastest native copy.
- Concurrency: threaded by default (IO-bound + external tools release GIL). Auto worker count.
- Dry-run and manifest for audit. Minimal progress by default; verbose mode prints detailed logs.
- Optional grouping of similar names via union-find and 3-gram Jaccard.
- Optional password removal (PDF/Office/ZIP) when enabled.
- Optional BLAKE3 hashing if installed (pip install blake3) for faster collision checks.

Usage examples:
  python3 sort_media.py --source /path/in --dest /mnt/t/newPictures --dry-run
  python3 sort_media.py --dest /mnt/t/newPictures --action move --group --group-threshold 0.9
  python3 sort_media.py --all --include-ext pdf,zip --remove-passwords --undated-policy use-mtime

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
import ctypes
import ctypes.util
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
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

try:
    import blake3  # pip install blake3
    BLAKE3_AVAILABLE = True
except Exception:
    BLAKE3_AVAILABLE = False

# -----------------------------
# Extensions and categories
# -----------------------------

SAFE_ALIAS_EXT = {
    "jpeg": "jpg",
    "tiff": "tif",
}

IMAGE_EXT = {
    "jpg", "jpeg", "png", "gif", "bmp", "tif", "tiff", "webp", "heic",
    "cr2", "nef", "arw", "dng", "raf", "rw2", "orf", "pef", "srw"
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
    p = argparse.ArgumentParser(description="Sort media by type and date with hardware-accelerated paths.")
    p.add_argument("--source", type=str, default=str(Path.cwd()), help="Source directory (default: CWD)")
    p.add_argument("--dest", type=str, default=str(DEFAULT_DEST), help="Destination directory")
    p.add_argument("--action", choices=["copy", "move"], default="copy", help="Transfer mode (default: copy)")
    p.add_argument("--threads", type=int, default=0, help="Number of worker threads (default: auto)")
    p.add_argument("--dry-run", action="store_true", help="Preview actions without changes")
    p.add_argument("--verbose", action="store_true", help="Verbose logging")
    p.add_argument("--logfile", type=str, default="", help="Log file path (default: dest/sort_media.log)")
    p.add_argument("--group", action="store_true", help="Group similar filenames into series folders")
    p.add_argument("--group-threshold", type=float, default=0.90, help="Grouping threshold 0..1 (default: 0.90)")
    p.add_argument("--undated-policy", choices=["skip", "use-mtime", "put-undated"], default="use-mtime",
                   help="Handle files with no date (default: use-mtime)")
    p.add_argument("--images-only", action="store_true", default=True, help="Process images only (default: true)")
    p.add_argument("--all", action="store_true", help="Process all known media types")
    p.add_argument("--include-ext", type=str, default="", help="Extra extensions to include, comma-separated")
    p.add_argument("--remove-passwords", action="store_true", help="Attempt to remove passwords (PDF/Office/ZIP)")
    p.add_argument("--passwords", type=str, default="", help="Password candidates, comma-separated")
    p.add_argument("--reflink", choices=["auto", "always", "never"], default="auto",
                   help="Use CoW reflink clone when copying (default: auto)")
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
    return SAFE_ALIAS_EXT.get(e, e)

def clean_filename_basic(name: str) -> str:
    name = re.sub(r"[^\w\.-]+", "_", name)
    name = re.sub(r"_+", "_", name)
    return name.strip("._- ")

DATE_PATTERNS = [
    r"\b\d{4}[-_:/.]\d{2}[-_:/.]\d{2}\b",           # YYYY-MM-DD or YYYY_MM_DD etc.
    r"\b\d{8}\b",                                   # YYYYMMDD
    r"\b\d{2}[-_:/.]\d{2}[-_:/.]\d{4}\b",           # DD-MM-YYYY
    r"\b\d{4}\s?\d{2}\s?\d{2}\b",                   # YYYY MM DD (loose)
]
TIME_PATTERNS = [
    r"\b\d{2}[-_:]\d{2}[-_:]\d{2}\b",               # HH:MM:SS or HH-MM-SS
    r"\b\d{6}\b",                                   # HHMMSS
]
TZ_PATTERNS = [
    r"[Zz]|[+-]\d{2}:?\d{2}"                        # Z or ±HH:MM / ±HHMM
]

DATE_TIME_REGEX = re.compile("|".join(DATE_PATTERNS + TIME_PATTERNS + TZ_PATTERNS))

def strip_dates_from_text(text: str) -> str:
    """
    Remove all date/time fragments (any format above) from filename text.
    Collapse leftover separators.
    """
    # Remove bracketed dates too: [2020-01-02], (20200102), etc.
    text = re.sub(r"[

\[\(]{1}\s*" + DATE_TIME_REGEX.pattern + r"\s*[\]

\)]{1}", "", text)
    text = DATE_TIME_REGEX.sub("", text)
    # Remove duplicated separators and stray ones at ends
    text = re.sub(r"[ _\.-]{2,}", "_", text)
    text = text.strip(" _.-")
    return text or "file"

def detect_category(ext: str) -> str:
    e = normalize_ext(ext)
    if e in IMAGE_EXT: return "images"
    if e in VIDEO_EXT: return "videos"
    if e in AUDIO_EXT: return "audio"
    if e in DOC_EXT: return "documents"
    if e in ARCHIVE_EXT: return "archives"
    return "other"

def parse_any_date(s: str) -> Optional[Tuple[str, str, str]]:
    if not s: return None
    s = str(s).strip()
    m = re.search(r"(?P<Y>\d{4})[:\-\/_\.](?P<M>\d{2})[:\-\/_\.](?P<D>\d{2})", s)
    if m: return m.group("Y"), m.group("M"), m.group("D")
    m = re.search(r"(?P<Y>\d{4})(?P<M>\d{2})(?P<D>\d{2})", s)
    if m: return m.group("Y"), m.group("M"), m.group("D")
    m = re.search(r"(?P<D>\d{2})[-_\s\/\.](?P<M>\d{2})[-_\s\/\.](?P<Y>\d{4})", s)
    if m: return m.group("Y"), m.group("M"), m.group("D")
    return None

def filename_dates(path: Path) -> Optional[str]:
    return parse_any_date(path.name) and f"{parse_any_date(path.name)[0]}:{parse_any_date(path.name)[1]}:{parse_any_date(path.name)[2]}"

# -----------------------------
# Exiftool persistent server
# -----------------------------

class ExifTool:
    def __init__(self):
        self.proc = None
        self.lock = threading.Lock()
        self.seq = 0
        self.available = command_exists("exiftool")

    def start(self):
        if not self.available or self.proc: return
        self.proc = subprocess.Popen(
            ["exiftool", "-stay_open", "True", "-@", "-", "-fast", "-fast2"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, bufsize=1
        )

    def stop(self):
        if not self.proc: return
        try:
            with self.lock:
                self.proc.stdin.write("-stay_open\nFalse\n")
                self.proc.stdin.flush()
        except Exception:
            pass
        self.proc = None

    def query(self, filepath: Path) -> Optional[Dict]:
        if not self.available: return None
        self.start()
        with self.lock:
            self.seq += 1
            seq = self.seq
            # Ask for JSON with several date tags at once
            self.proc.stdin.write(
                f"-j\n"
                f"-s -s -s\n"
                f"-DateTimeOriginal\n-CreateDate\n-MediaCreateDate\n-QuickTime:CreateDate\n-FileModifyDate\n"
                f"{filepath}\n"
                f"-execute{seq}\n"
            )
            self.proc.stdin.flush()
            # Read until "{ready}" marker
            out_lines = []
            while True:
                line = self.proc.stdout.readline()
                if not line:
                    break
                if line.strip() == f"{seq}":
                    break
                out_lines.append(line)
        try:
            data = json.loads("".join(out_lines))
            if isinstance(data, list) and data:
                return data[0]
        except Exception:
            return None
        return None

EXIFTOOL = ExifTool()

def exiftool_dates(path: Path) -> Optional[str]:
    md = EXIFTOOL.query(path)
    if not md: return None
    for key in ("DateTimeOriginal", "CreateDate", "MediaCreateDate", "QuickTime:CreateDate", "FileModifyDate"):
        if key in md and md[key]:
            return str(md[key])
    return None

def mediainfo_dates(path: Path) -> Optional[str]:
    if not command_exists("mediainfo"):
        return None
    try:
        out = subprocess.check_output(["mediainfo", "--Output=JSON", str(path)], stderr=subprocess.DEVNULL)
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
            if ExifTags.TAGS.get(tag, tag) in ("DateTimeOriginal", "DateTime"):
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
            return str(md.get("creation_date"))
    except Exception:
        return None
    return None

def stat_mtime_date(path: Path) -> Optional[str]:
    try:
        ts = path.stat().st_mtime
        return datetime.fromtimestamp(ts).strftime("%Y:%m:%d %H:%M:%S")
    except Exception:
        return None

def extract_ymd(path: Path, category: str, undated_policy: str) -> Optional[Tuple[str, str, str, str]]:
    candidates: List[Optional[str]] = []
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
# Hashing (fast path)
# -----------------------------

def fast_hash(path: Path) -> str:
    if BLAKE3_AVAILABLE:
        h = blake3.blake3()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(2 * 1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    # Fallback to MD5
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(2 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

# -----------------------------
# Password removal (opt-in)
# -----------------------------

def remove_pdf_password(path: Path, passwords: List[str], logger: Logger, dry_run: bool) -> bool:
    if not command_exists("qpdf"): return False
    try:
        out = subprocess.check_output(["qpdf", "--show-encryption", str(path)], stderr=subprocess.DEVNULL).decode()
        if "encrypted" not in out.lower():
            return True
    except Exception:
        pass
    for pwd in passwords:
        tmp = path.with_suffix(path.suffix + ".tmp.pdf")
        cmd = ["qpdf", f"--password={pwd}", "--decrypt", str(path), str(tmp)]
        if dry_run: return True
        rc = subprocess.call(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if rc == 0 and tmp.exists():
            tmp.replace(path)
            logger.log(f"Removed password from PDF {path}")
            return True
        tmp.unlink(missing_ok=True)
    return False

def remove_office_password(path: Path, passwords: List[str], logger: Logger, dry_run: bool) -> bool:
    if not command_exists("msoffcrypto-cli"): return False
    for pwd in passwords:
        tmp = path.with_suffix(path.suffix + ".tmp")
        if dry_run: return True
        rc = subprocess.call(["msoffcrypto-cli", str(path), str(tmp), "-p", pwd],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if rc == 0 and tmp.exists():
            tmp.replace(path)
            logger.log(f"Removed password from Office file {path}")
            return True
        tmp.unlink(missing_ok=True)
    return False

def remove_zip_password(path: Path, passwords: List[str], logger: Logger, dry_run: bool) -> bool:
    if not command_exists("7z"): return False
    try:
        out = subprocess.check_output(["7z", "l", str(path)], stderr=subprocess.DEVNULL).decode(errors="ignore")
        if re.search(r"Encrypted\s*=\s*No", out, re.IGNORECASE):
            return True
    except Exception:
        pass
    for pwd in passwords:
        temp_dir = path.parent / (path.stem + "_tmp_unpack")
        new_zip = path.with_suffix(path.suffix + ".new")
        if dry_run: return True
        try:
            temp_dir.mkdir(exist_ok=True)
            rc = subprocess.call(["7z", "x", str(path), f"-o{temp_dir}", f"-p{pwd}", "-y"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if rc != 0:
                shutil.rmtree(temp_dir, ignore_errors=True)
                continue
            if new_zip.exists(): new_zip.unlink()
            rc2 = subprocess.call(["7z", "a", str(new_zip), "."], cwd=temp_dir,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if rc2 == 0 and new_zip.exists():
                new_zip.replace(path)
                shutil.rmtree(temp_dir, ignore_errors=True)
                logger.log(f"Removed password from ZIP {path}")
                return True
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
    return False

def maybe_remove_password(path: Path, enabled: bool, passwords: List[str], logger: Logger, dry_run: bool):
    if not enabled: return
    ext = normalize_ext(path.suffix)
    if ext not in PASSWORD_PROTECTED_EXT: return
    if ext == "pdf":
        remove_pdf_password(path, passwords, logger, dry_run)
    elif ext in {"docx", "xlsx", "pptx"}:
        remove_office_password(path, passwords, logger, dry_run)
    elif ext == "zip":
        remove_zip_password(path, passwords, logger, dry_run)

# -----------------------------
# File operations: device-aware, reflink, fast copy
# -----------------------------

# Linux FICLONE ioctl
FICLONE = 0x40049409 if sys.platform.startswith("linux") else None
libc = None
clonefile = None
if sys.platform == "darwin":
    libc_path = ctypes.util.find_library("c")
    if libc_path:
        libc = ctypes.CDLL(libc_path, use_errno=True)
        clonefile = getattr(libc, "clonefile", None)

def same_device(src: Path, dst_dir: Path) -> bool:
    try:
        return src.stat().st_dev == dst_dir.stat().st_dev
    except Exception:
        return False

def try_reflink_clone(src: Path, dst: Path) -> bool:
    # macOS clonefile
    if clonefile:
        res = clonefile(bytes(src), bytes(dst), 0)  # type: ignore[arg-type]
        if res == 0:
            return True
    # Linux FICLONE
    if FICLONE is not None:
        try:
            import fcntl
            with open(src, "rb") as fsrc, open(dst, "wb") as fdst:
                fcntl.ioctl(fdst.fileno(), FICLONE, fsrc.fileno())
            return True
        except Exception:
            try:
                if Path(dst).exists(): Path(dst).unlink()
            except Exception:
                pass
    return False

def fast_copy(src: Path, dst: Path, reflink_policy: str) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if reflink_policy in ("auto", "always"):
        if try_reflink_clone(src, dst):
            return
        if reflink_policy == "always":
            # If requested strictly and failed, fall back to copy anyway.
            pass
    # Fall back to fastest native copy
    shutil.copy2(str(src), str(dst))  # Python uses platform fast paths (sendfile, CopyFileEx, etc.)

def fast_move(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if same_device(src, dst.parent):
        os.replace(src, dst)  # atomic rename on same filesystem
    else:
        shutil.move(str(src), str(dst))

# -----------------------------
# Naming: canonical prefix + deep cleanup
# -----------------------------

def plan_target_name(src: Path, y: str, m: str, d: str) -> str:
    base = src.name
    stem, ext = os.path.splitext(base)
    stem = strip_dates_from_text(stem)                 # remove any embedded dates/times
    stem = clean_filename_basic(stem)
    date_prefix = f"{y}{m}{d}" if y.isdigit() else "undated"
    return f"{date_prefix}_{stem}{ext.lower()}"

# -----------------------------
# Grouping similar (union-find with 3-gram Jaccard)
# -----------------------------

class DSU:
    def __init__(self): self.p = {}
    def find(self, x):
        self.p.setdefault(x, x)
        if self.p[x] != x: self.p[x] = self.find(self.p[x])
        return self.p[x]
    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb: self.p[rb] = ra

def similarity(a: str, b: str) -> float:
    def grams(s: str):
        s = s.lower()
        return {s[i:i+3] for i in range(max(1, len(s)-2))}
    ga, gb = grams(a), grams(b)
    if not ga or not gb: return 0.0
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
        groups.setdefault(dsu.find(i), []).append(i)
    for _, idxs in groups.items():
        if len(idxs) < 2: continue
        rep = names[min(idxs)]
        series_dir = folder / f"series_{clean_filename_basic(os.path.splitext(rep)[0])}"
        if dry_run:
            logger.log(f"[DRY] Would group {len(idxs)} files under {series_dir}")
            continue
        series_dir.mkdir(exist_ok=True)
        for i in idxs:
            src = folder / names[i]
            dst = series_dir / names[i]
            try:
                os.replace(src, dst)
            except Exception as e:
                logger.log(f"Series move error: {e}")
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

def extract_category_and_date(path: Path, args) -> Optional[Tuple[str, Tuple[str, str, str, str]]]:
    ext = normalize_ext(path.suffix)
    if not should_process_ext(ext, args):
        return None
    category = detect_category(ext)
    ymd = extract_ymd(path, category, args.undated_policy)
    if not ymd:
        return None
    return category, ymd

def resolve_collision(src: Path, dst: Path, action: str, dry_run: bool, reflink_policy: str, logger: Logger) -> Tuple[Optional[Path], bool]:
    """
    Returns (final_path or None if skipped duplicate, transferred_bool)
    """
    if not dst.exists():
        if dry_run:
            return dst, False
        if action == "move":
            fast_move(src, dst)
        else:
            fast_copy(src, dst, reflink_policy)
        return dst, True

    # Check identical (size + fast hash)
    try:
        if src.stat().st_size == dst.stat().st_size:
            if fast_hash(src) == fast_hash(dst):
                logger.log(f"Duplicate detected, skipping: {src} == {dst}")
                return None, False
    except Exception as e:
        logger.log(f"Compare error: {e}")

    # Find unique suffix
    base, ext = os.path.splitext(dst.name)
    idx = 1
    while True:
        cand = dst.with_name(f"{base}_{idx}{ext}")
        if not cand.exists():
            if dry_run:
                return cand, False
            if action == "move":
                fast_move(src, cand)
            else:
                fast_copy(src, cand, reflink_policy)
            return cand, True
        idx += 1

def gather_files(root: Path, dest: Path) -> List[Path]:
    files = []
    dest_real = dest.resolve()
    for dirpath, _, filenames in os.walk(root):
        d = Path(dirpath).resolve()
        if str(d).startswith(str(dest_real)):
            continue
        for fn in filenames:
            files.append(d / fn)
    return files

def detect_gpu(logger: Logger):
    # NVIDIA
    if command_exists("nvidia-smi"):
        try:
            out = subprocess.check_output(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                                          stderr=subprocess.DEVNULL).decode().strip()
            if out:
                logger.log(f"GPU detected (NVIDIA): {out.splitlines()[0]}")
        except Exception:
            pass
    # Intel (Windows WMI or Linux lspci)
    if command_exists("wmic"):
        try:
            out = subprocess.check_output(["wmic", "path", "win32_VideoController", "get", "name"],
                                          stderr=subprocess.DEVNULL).decode(errors="ignore")
            if "Intel" in out:
                logger.log("GPU detected (Intel): Intel Graphics")
        except Exception:
            pass
    if command_exists("lspci"):
        try:
            out = subprocess.check_output(["lspci"], stderr=subprocess.DEVNULL).decode(errors="ignore")
            if "Intel Corporation UHD" in out or "Intel Corporation Arc" in out:
                logger.log("GPU detected (Intel): present")
        except Exception:
            pass

def auto_threads(args_threads: int) -> int:
    if args_threads and args_threads > 0:
        return args_threads
    cpus = os.cpu_count() or 4
    return min(64, max(4, cpus * 2))  # IO-bound: more threads help

def format_bytes(n: int) -> str:
    for unit in ["B","KB","MB","GB","TB"]:
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} TB"

def main():
    args = parse_args()
    source = Path(args.source).resolve()
    dest = Path(args.dest).resolve()
    logfile = Path(args.logfile) if args.logfile else dest / "sort_media.log"
    logger = Logger(logfile, args.verbose)

    # Start exiftool server if available
    if EXIFTOOL.available:
        EXIFTOOL.start()

    # Header (logged; console minimal unless --verbose)
    logger.log(f"Source: {source}")
    logger.log(f"Destination: {dest}")
    logger.log(f"Action: {args.action} | Threads: {auto_threads(args.threads)} | Dry-run: {args.dry_run} | Reflink: {args.reflink}")
    logger.log(f"Undated policy: {args.undated_policy} | Group: {args.group} @ {args.group_threshold}")
    detect_gpu(logger)

    dest.mkdir(parents=True, exist_ok=True)

    files = gather_files(source, dest)
    total_files = len(files)
    total_bytes = sum((f.stat().st_size for f in files if f.exists()), 0)

    # Progress (minimal by default)
    file_pbar = tqdm(total=total_files, desc="Files", unit="file") if TQDM_AVAILABLE else None
    byte_pbar = tqdm(total=total_bytes, desc="Bytes", unit="B", unit_scale=True) if TQDM_AVAILABLE else None

    workers = auto_threads(args.threads)
    passwords = [x for x in (args.passwords.split(",") if args.passwords else DEFAULT_PASSWORDS) if x]

    manifest_entries = []
    processed_bytes = 0
    transferred_bytes = 0
    duplicates = 0
    moved = 0
    copied = 0
    skipped = 0

    def handle_file(path: Path) -> Dict:
        nonlocal processed_bytes, transferred_bytes, duplicates, moved, copied, skipped
        try:
            if not path.is_file():
                return {}
            size = path.stat().st_size
            ext = normalize_ext(path.suffix)

            if not should_process_ext(ext, args):
                skipped += 1
                return {"src": str(path), "status": "skipped-ext"}

            category_date = extract_category_and_date(path, args)
            if not category_date:
                skipped += 1
                return {"src": str(path), "status": "no-date"}

            category, (y, m, d, raw) = category_date

            # Optional password removal (before transfer)
            maybe_remove_password(path, args.remove_passwords, passwords, logger, args.dry_run)

            target_dir = dest / category / ext / y / m
            new_name = plan_target_name(path, y, m, d)
            dst = target_dir / new_name

            final_dst, did_transfer = resolve_collision(path, dst, args.action, args.dry_run, args.reflink, logger)

            processed_bytes += size
            if file_pbar: file_pbar.update(1)
            if byte_pbar: byte_pbar.update(size)

            if final_dst is None:
                duplicates += 1
                return {"src": str(path), "status": "skipped-duplicate"}

            if args.dry_run:
                return {"src": str(path), "dst": str(final_dst), "status": "planned", "size": size}

            if did_transfer:
                transferred_bytes += size
                if args.action == "move":
                    moved += 1
                else:
                    copied += 1
                return {"src": str(path), "dst": str(final_dst), "status": "done", "size": size}
            else:
                # planned only (dry-run already handled)
                return {"src": str(path), "dst": str(final_dst), "status": "planned", "size": size}
        except Exception as e:
            if file_pbar: file_pbar.update(1)
            return {"src": str(path), "error": str(e)}

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = [ex.submit(handle_file, f) for f in files]
        for fut in as_completed(futures):
            res = fut.result()
            if res:
                manifest_entries.append(res)

    if file_pbar: file_pbar.close()
    if byte_pbar: byte_pbar.close()

    # Write manifest
    manifest = dest / ("dryrun_manifest.json" if args.dry_run else "run_manifest.json")
    try:
        with open(manifest, "w", encoding="utf-8") as f:
            json.dump(manifest_entries, f, ensure_ascii=False, indent=2)
        logger.log(f"Wrote manifest: {manifest}")
    except Exception as e:
        logger.log(f"Manifest write error: {e}")

    # Group similar after transfers
    if args.group:
        logger.log("Grouping similar files into series folders...")
        for root, dirs, _ in os.walk(dest):
            for d in dirs:
                group_similar(Path(root) / d, args.group_threshold, args.dry_run, logger)

    # Final summary (printed even if not verbose)
    summary = (
        f"Total files: {total_files} | Processed: {total_files - skipped} | Skipped: {skipped} | "
        f"Duplicates: {duplicates} | Moved: {moved} | Copied: {copied} | "
        f"Bytes total: {format_bytes(total_bytes)} | Bytes processed: {format_bytes(processed_bytes)} | "
        f"Bytes transferred: {format_bytes(transferred_bytes)}"
    )
    print(summary)
    logger.log(summary)

    # Stop exiftool server
    EXIFTOOL.stop()

if __name__ == "__main__":
    main()
