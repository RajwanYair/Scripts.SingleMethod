#!/usr/bin/env python3
"""
Sort Pictures Improved
----------------------
Organizes files by creation date, removes passwords from protected files,
extracts metadata via several techniques, groups similar files into “series” folders,
and processes files concurrently. This version supports both Windows and Linux,
detects CPU cores (and even GPU information via nvidia-smi), and uses file locking
to ensure safe logging across processes/threads.
"""

import os
import sys
import re
import subprocess
import hashlib
import shutil
import json
import argparse
import datetime
import difflib
import platform
from pathlib import Path
from datetime import datetime
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed

# Optional libraries
try:
    from PIL import Image, ExifTags
    pillow_available = True
except ImportError:
    pillow_available = False

try:
    from tqdm import tqdm
    tqdm_available = True
except ImportError:
    tqdm_available = False

# For file locking (use fcntl on Unix and msvcrt on Windows)
if os.name != "nt":
    import fcntl
else:
    import msvcrt

###############################################################################
# GLOBAL CONFIGURATION AND DEFAULTS
###############################################################################

# Default destination directory (change if needed)
DEST = Path("/mnt/t/newPictures")
# Transfer mode: 'copy' (default) or 'move'
ACTION = "copy"
# Enable grouping of similar series files by default
GROUP_SIMILAR = True
# MD5 cache for duplicate detection
md5_cache = {}

# Supported file extensions
SUPPORTED_EXT = {
    "jpg", "png", "tif", "bmp", "gif", "heic", "cr2", "nef", "arw", "dng", "svg", "ai", "hdr", "raf",
    "mp4", "mov", "avi", "mkv", "wmv", "flv", "webm", "asf", "mxf", "mts", "rm", "swf", "mod", "3gp", "m4v",
    "mp3", "ogg", "wav", "flac", "aac", "m4a", "wma", "alac", "voc", "au", "amr", "m4b",
    "zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso",
    "docx", "pdf", "pptx", "xlsx", "odt", "ods", "odp", "epub", "rtf", "txt", "csv", "mobi", "azw3", "fb2", "lit",
    "wmf",
    "gdoc", "gsheet", "gslide", "gdraw", "gform", "gtable"
}

# Password-protected extensions and password candidates.
PASSWORD_LIST = ["@Manhwa_Arena", r"\@Manhwa_Arena"]
PASSWORD_PROTECTED_EXT = {"pdf", "docx", "xlsx", "pptx", "zip", "cbz", "cb7", "cbt"}

# Logging file (will be updated later after parsing arguments)
LOGFILE = DEST / "exif_move_log.txt"

###############################################################################
# FILE LOCKING FOR LOGGING
###############################################################################
def file_log(message):
    """
    Log a message to the LOGFILE with file locking to prevent concurrent write issues.
    """
    global LOGFILE
    ts = datetime.now().strftime("[%Y-%m-%d %H:%M:%S]")
    full_message = f"{ts} {message}\n"
    try:
        with open(LOGFILE, "a", encoding="utf-8") as f:
            if os.name != "nt":
                fcntl.flock(f, fcntl.LOCK_EX)
            else:
                # Lock the entire file (using length of message)
                msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, len(full_message))
            f.write(full_message)
            f.flush()
            if os.name != "nt":
                fcntl.flock(f, fcntl.LOCK_UN)
            else:
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, len(full_message))
    except Exception as e:
        print(f"Logging error: {e}", file=sys.stderr)

###############################################################################
# ARGUMENT PARSING AND CPU/GPU DETECTION
###############################################################################
def parse_args():
    parser = argparse.ArgumentParser(
        description="Organize files by creation date and transfer them to a structured destination."
    )
    parser.add_argument("--dest", type=str, help="Destination directory (overrides default)")
    parser.add_argument("--action", type=str, choices=["copy", "move"],
                        help="Transfer mode: 'copy' (default) or 'move'")
    parser.add_argument("--threads", type=int, help="Number of parallel threads (auto-detected if omitted)")
    parser.add_argument("--no-group", action="store_true", help="Disable grouping similar files into series folders")
    return parser.parse_args()

def detect_cpu_threads(provided=None):
    """
    Return the number of CPU cores available.
    If a number is provided, use that; otherwise, auto-detect using os.cpu_count().
    """
    if provided:
        return provided
    cpus = os.cpu_count() or 4
    # On Windows the environment variable "NUMBER_OF_PROCESSORS" may exist.
    if sys.platform == "win32":
        try:
            cpus = int(os.environ.get("NUMBER_OF_PROCESSORS", cpus))
        except Exception:
            pass
    return cpus

def detect_gpu():
    """
    Use nvidia-smi to detect GPU information, if available.
    """
    try:
        # Check that nvidia-smi exists
        result = subprocess.check_output(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], 
                                         stderr=subprocess.DEVNULL,
                                         universal_newlines=True)
        gpu = result.strip()
        if gpu:
            file_log(f"GPU detected: {gpu}")
            return gpu
    except Exception:
        pass
    return ""

###############################################################################
# FILENAME HANDLING AND NORMALIZATION
###############################################################################
def clean_filename(filename: str) -> str:
    """
    Replace non-alphanumeric (and dot/hyphen/underscore) characters with underscore.
    """
    sanitized = re.sub(r"[^\w\.-]+", "_", filename)
    sanitized = re.sub(r"_+", "_", sanitized)
    return sanitized.lstrip("_")

def update_filename_if_needed(filepath: Path) -> Path:
    """
    If the filename is not 'clean' (sanitized), rename it.
    """
    base = filepath.name
    cf = clean_filename(base)
    if cf != base:
        new_fp = filepath.with_name(cf)
        try:
            filepath.rename(new_fp)
            file_log(f"Renamed file '{base}' to '{cf}'.")
            return new_fp
        except Exception as e:
            file_log(f"Error renaming file {filepath}: {e}")
            return filepath
    return filepath

def normalize_ext(ext: str) -> str:
    """
    Normalize file extensions (e.g. cbz->zip, tiff->tif, jpeg->jpg, etc.)
    """
    ext = ext.lower().lstrip(".")
    if ext == "cbz":
        return "zip"
    if ext == "cbr":
        return "rar"
    if ext == "tiff":
        return "tif"
    if ext == "jpeg":
        return "jpg"
    if ext == "doc":
        return "docx"
    if ext == "xls":
        return "xlsx"
    if ext == "ppt":
        return "pptx"
    return ext

def translate_to_english(text: str) -> str:
    """
    Stub for translation. Here we simply replace whitespace with underscores.
    """
    return re.sub(r"\s+", "_", text)

def process_filename_name(name: str) -> str:
    """
    Process a filename (without extension) for translation and cleaning.
    """
    words = re.split(r"_+", name)
    processed = "_".join(translate_to_english(word.strip()) for word in words)
    return processed.replace(" ", "_")

def generate_new_target_filename(filepath: Path, date_prefix: str) -> str:
    """
    Generate a new target filename by stripping any preexisting date prefix (YYYYMMDD_) and
    preappending the fresh date.
    """
    base = clean_filename(filepath.name)
    # Remove any existing date prefix if present.
    base = re.sub(r"^\d{8}_", "", base)
    name_part, ext = os.path.splitext(base)
    new_filename = f"{date_prefix}_{process_filename_name(name_part)}{ext}"
    return new_filename.replace(" ", "_")

###############################################################################
# METADATA EXTRACTION FUNCTIONS
###############################################################################
def get_date_stat(filepath: Path) -> str:
    """
    Extract a date from the file's stat (using modification time).
    """
    try:
        ts = filepath.stat().st_mtime
        return datetime.fromtimestamp(ts).strftime("%Y:%m:%d")
    except Exception as e:
        file_log(f"Error in get_date_stat for {filepath}: {e}")
    return ""

def command_exists(cmd: str) -> bool:
    """
    Check whether an external command exists by using 'which'.
    """
    return shutil.which(cmd) is not None

def get_date_exif(filepath: Path) -> str:
    """
    Use exiftool to extract date metadata.
    """
    if not command_exists("exiftool"):
        return ""
    for tag in ["-CreateDate", "-MediaCreateDate", "-QuickTime:CreateDate", "-ASF:FileCreateDate"]:
        try:
            output = subprocess.check_output(
                ["exiftool", "-s", "-s", "-s", tag, str(filepath)],
                stderr=subprocess.DEVNULL,
                universal_newlines=True
            ).strip()
            if output:
                return output
        except Exception:
            continue
    return ""

def get_date_mediainfo(filepath: Path) -> str:
    """
    Use mediainfo to extract date metadata from video files.
    """
    if not command_exists("mediainfo"):
        return ""
    try:
        output = subprocess.check_output(
            ["mediainfo", "--Output=JSON", str(filepath)],
            stderr=subprocess.DEVNULL,
            universal_newlines=True
        )
        data = json.loads(output)
        for track in data.get("media", {}).get("track", []):
            for key in ["Encoded_Date", "Tagged_Date"]:
                if key in track:
                    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", track[key])
                    if m:
                        return ":".join(m.groups())
    except Exception as e:
        file_log(f"Mediainfo extraction failed for {filepath}: {e}")
    return ""

def get_date_exif_pillow(filepath: Path) -> str:
    """
    Use Pillow to extract EXIF data (DateTimeOriginal or DateTime) if available.
    """
    if not pillow_available:
        return ""
    try:
        from PIL import Image, ExifTags
        img = Image.open(filepath)
        exif = img._getexif()
        if exif:
            for tag, value in exif.items():
                tag_name = ExifTags.TAGS.get(tag, tag)
                if tag_name in ["DateTimeOriginal", "DateTime"]:
                    parts = value.split()[0].split(":")
                    if len(parts) == 3:
                        return f"{parts[0]}:{parts[1]}:{parts[2]}"
    except Exception as e:
        file_log(f"Pillow EXIF extraction failed for {filepath}: {e}")
    return ""

def get_date_from_filename(filepath: Path) -> str:
    """
    Attempt to extract a date from the filename (formats like YYYYMMDD or DDMMYYYY).
    """
    bname = filepath.name
    m = re.search(r"(\d{4})[-_\s]?(\d{2})[-_\s]?(\d{2})", bname)
    if m:
        Y, M, D = m.groups()
        if 1900 <= int(Y) <= 2100 and 1 <= int(M) <= 12 and 1 <= int(D) <= 31:
            return f"{Y}:{M}:{D}"
    m = re.search(r"(\d{2})[-_\s]?(\d{2})[-_\s]?(\d{4})", bname)
    if m:
        D, M, Y = m.groups()
        if 1900 <= int(Y) <= 2100 and 1 <= int(M) <= 12 and 1 <= int(D) <= 31:
            return f"{Y}:{M}:{D}"
    return ""

def get_date_filemodify(filepath: Path) -> str:
    """
    Use exiftool to extract the FileModifyDate.
    """
    if not command_exists("exiftool"):
        return ""
    try:
        output = subprocess.check_output(
            ["exiftool", "-s", "-s", "-s", "-FileModifyDate", str(filepath)],
            stderr=subprocess.DEVNULL,
            universal_newlines=True
        ).strip()
        return output
    except Exception:
        return ""

def extract_date(filepath: Path) -> str:
    """
    Chain multiple metadata extraction methods and return the first non-empty date string.
    """
    methods = [
        get_date_stat,
        get_date_exif,
        get_date_mediainfo,
        get_date_exif_pillow,
        get_date_from_filename,
        get_date_filemodify
    ]
    for method in methods:
        d = method(filepath)
        if d:
            return d
    return ""

###############################################################################
# PASSWORD REMOVAL FUNCTIONS
###############################################################################
def remove_pdf_password(filepath: Path) -> bool:
    """
    Remove PDF password encryption using external tool qpdf.
    """
    if not filepath.exists():
        return True
    if not command_exists("qpdf"):
        file_log("qpdf not available; cannot remove PDF password.")
        return True

    try:
        output = subprocess.check_output(["qpdf", "--show-encryption", str(filepath)],
                                         stderr=subprocess.DEVNULL,
                                         universal_newlines=True)
        if "encrypted" not in output.lower():
            return True
    except Exception:
        pass

    for pwd in PASSWORD_LIST:
        temp_path = filepath.with_suffix(filepath.suffix + ".temp")
        cmd = ["qpdf", f"--password={pwd}", "--decrypt", str(filepath), str(temp_path)]
        if subprocess.call(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0:
            try:
                temp_path.rename(filepath)
                file_log(f"Removed password from PDF {filepath} using password: {pwd}")
                return True
            except Exception as e:
                file_log(f"Error renaming decrypted PDF {filepath}: {e}")
    file_log(f"Warning: Failed to remove password from PDF {filepath}.")
    return True

def remove_office_password(filepath: Path) -> bool:
    """
    Remove Office file passwords using msoffcrypto-cli.
    """
    ext = filepath.suffix.lower().lstrip(".")
    if ext not in {"docx", "xlsx", "pptx"} or not command_exists("msoffcrypto-cli"):
        return True
    for pwd in PASSWORD_LIST:
        temp_path = filepath.with_suffix(filepath.suffix + ".temp")
        cmd = ["msoffcrypto-cli", str(filepath), str(temp_path), "-p", pwd]
        if subprocess.call(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0:
            try:
                temp_path.rename(filepath)
                file_log(f"Decrypted Office file {filepath} using password: {pwd}")
                return True
            except Exception as e:
                file_log(f"Error renaming decrypted Office file {filepath}: {e}")
    file_log(f"Warning: Failed to remove password from Office file {filepath}.")
    return True

def remove_zip_password(filepath: Path) -> bool:
    """
    Remove ZIP file password protection using 7z.
    """
    if not filepath.exists() or not command_exists("7z"):
        return True
    try:
        list_cmd = ["7z", "l", str(filepath)]
        list_output = subprocess.check_output(list_cmd, stderr=subprocess.DEVNULL, universal_newlines=True)
        if re.search(r"Encrypted\s*=\s*No", list_output, re.IGNORECASE):
            return True
    except Exception:
        pass

    for pwd in PASSWORD_LIST:
        temp_dir = filepath.parent / (filepath.stem + "_temp")
        temp_dir.mkdir(exist_ok=True)
        extract_cmd = ["7z", "x", str(filepath), f"-o{temp_dir}", f"-p{pwd}", "-y"]
        if subprocess.call(extract_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0:
            new_zip = filepath.with_suffix(filepath.suffix + ".new")
            create_cmd = ["7z", "a", str(new_zip), str(temp_dir / "*"), "-y"]
            if subprocess.call(create_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0:
                try:
                    new_zip.rename(filepath)
                    file_log(f"Removed password from ZIP file {filepath} using password: {pwd}")
                    shutil.rmtree(temp_dir)
                    return True
                except Exception as e:
                    file_log(f"Error handling temporary ZIP files for {filepath}: {e}")
                    shutil.rmtree(temp_dir, ignore_errors=True)
        else:
            shutil.rmtree(temp_dir, ignore_errors=True)
    file_log(f"Warning: Failed to remove password from ZIP file {filepath}.")
    return True

def remove_file_password(filepath: Path) -> bool:
    """
    Dispatch password removal based on file extension.
    """
    ext = normalize_ext(filepath.suffix)
    if ext not in PASSWORD_PROTECTED_EXT:
        return True
    if ext == "pdf":
        return remove_pdf_password(filepath)
    elif ext in {"docx", "xlsx", "pptx"}:
        return remove_office_password(filepath)
    elif ext in {"zip", "cbz", "cb7", "cbt"}:
        return remove_zip_password(filepath)
    return True

###############################################################################
# MD5 CHECKSUM (WITH CACHING FOR DUPLICATE DETECTION)
###############################################################################
def md5sum(filepath: Path) -> str:
    """
    Compute MD5 checksum of a file with caching.
    """
    global md5_cache
    if str(filepath) in md5_cache:
        return md5_cache[str(filepath)]
    hash_md5 = hashlib.md5()
    try:
        with open(filepath, "rb") as f:
            for chunk in iter(lambda: f.read(4096), b""):
                hash_md5.update(chunk)
        md5_cache[str(filepath)] = hash_md5.hexdigest()
        return md5_cache[str(filepath)]
    except Exception as e:
        file_log(f"Error computing MD5 for {filepath}: {e}")
        return ""

###############################################################################
# FILE TRANSFER FUNCTION (COPY OR MOVE)
###############################################################################
def transfer_file(src: Path, dst: Path) -> None:
    """
    Transfer (copy or move) a file from src to dst.
    """
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        if ACTION == "move":
            shutil.move(str(src), str(dst))
        else:
            shutil.copy2(str(src), str(dst))
    except Exception as e:
        file_log(f"Error transferring {src} to {dst}: {e}")

###############################################################################
# SERIES GROUPING (GROUP SIMILAR FILES INTO SERIES FOLDERS)
###############################################################################
def simple_similarity(s1: str, s2: str) -> float:
    """
    Compute a similarity ratio between two strings using difflib.
    """
    return difflib.SequenceMatcher(None, s1, s2).ratio()

def group_similar_files_in_folder(folder: Path, threshold: float = 0.9) -> None:
    """
    Group files in a folder that have very similar base names (ignoring any date prefixes).
    """
    try:
        files = [f for f in os.listdir(folder) if (Path(folder) / f).is_file()]
    except Exception as e:
        file_log(f"Error opening folder {folder}: {e}")
        return

    base_names = {f: re.sub(r"^\d{8}_", "", os.path.splitext(f)[0]) for f in files}
    groups = {}
    for f1 in base_names:
        for f2 in base_names:
            if f1 >= f2:
                continue
            if simple_similarity(base_names[f1], base_names[f2]) >= threshold:
                groups.setdefault(f1, set()).update({f1, f2})
    for group in groups.values():
        if len(group) < 2:
            continue
        series_folder = Path(folder) / ("series_" + sorted(group)[0])
        series_folder.mkdir(exist_ok=True)
        for fname in group:
            src = Path(folder) / fname
            dst = series_folder / fname
            try:
                shutil.move(str(src), str(dst))
                file_log(f"Grouped {fname} into series folder {series_folder}")
            except Exception as e:
                file_log(f"Error grouping file {fname}: {e}")

###############################################################################
# FILE DISCOVERY (RECURSIVELY GATHER FILES)
###############################################################################
def gather_files(root_dir: Path) -> list:
    """
    Recursively traverse the root directory and return a list of file paths.
    """
    file_list = []
    for dirpath, dirnames, filenames in os.walk(root_dir):
        for file in filenames:
            file_list.append(Path(dirpath) / file)
    return file_list

###############################################################################
# PROCESS A SINGLE FILE
###############################################################################
def process_file(filepath: Path) -> None:
    """
    Process a single file:
    - Normalize its name and extension.
    - Remove file password if protecting.
    - Extract a date.
    - Construct a new target filename and directory.
    - Transfer the file (handling duplicates).
    """
    filepath = update_filename_if_needed(filepath)
    # Normalize extension
    ext = normalize_ext(filepath.suffix)
    if filepath.suffix.lower().lstrip(".") != ext:
        new_fp = filepath.with_suffix("." + ext)
        try:
            filepath.rename(new_fp)
            file_log(f"Renamed extension for {filepath} to {new_fp}")
            filepath = new_fp
        except Exception as e:
            file_log(f"Error renaming file {filepath}: {e}")
    if ext not in SUPPORTED_EXT:
        file_log(f"Skipping unsupported file: {filepath}")
        return

    # Remove password if necessary.
    if ext in PASSWORD_PROTECTED_EXT:
        remove_file_password(filepath)
    file_log(f"Processing file: {filepath}")
    d_val = extract_date(filepath)
    if not d_val:
        file_log(f"Could not determine date for {filepath}. Skipping.")
        return
    date_pref = d_val.replace(":", "")
    # Take the first six digits for year and month.
    year, month = date_pref[:4], date_pref[4:6]
    target_dir = Path(DEST) / ext / year / month
    target_dir.mkdir(parents=True, exist_ok=True)
    new_name = generate_new_target_filename(filepath, date_pref)
    target_file = target_dir / new_name

    if not target_file.exists():
        file_log(f"Transferring {filepath} -> {target_file}")
        transfer_file(filepath, target_file)
    else:
        try:
            same = (filepath.stat().st_size == target_file.stat().st_size and
                    md5sum(filepath) == md5sum(target_file))
        except Exception as e:
            file_log(f"Error comparing {filepath} and {target_file}: {e}")
            same = False
        if same:
            file_log(f"Identical duplicate for {filepath}. Skipping transfer.")
        else:
            cnt = 1
            base, extpart = os.path.splitext(new_name)
            new_target = target_dir / f"{base}_{cnt}{extpart}"
            while new_target.exists():
                cnt += 1
                new_target = target_dir / f"{base}_{cnt}{extpart}"
            file_log(f"Name collision. Transferring {filepath} -> {new_target}")
            transfer_file(filepath, new_target)

###############################################################################
# MAIN FUNCTION & PARALLEL PROCESSING
###############################################################################
def main():
    global DEST, ACTION, GROUP_SIMILAR, LOGFILE

    args = parse_args()
    if args.dest:
        DEST = Path(args.dest)
    if args.action:
        ACTION = args.action
    if args.no_group:
        GROUP_SIMILAR = False
    threads_num = detect_cpu_threads(args.threads)
    LOGFILE = DEST / "exif_move_log.txt"

    # Ensure destination exists and initialize log file.
    DEST.mkdir(parents=True, exist_ok=True)
    with open(LOGFILE, "w", encoding="utf-8") as f:
        f.write("=== Starting File Organization ===\n")
    
    start_dir = Path.cwd()
    file_log(f"Working directory: {start_dir}")
    file_log(f"Destination: {DEST}")
    file_log(f"Transfer mode: {ACTION}")
    file_log(f"Using {threads_num} parallel threads.")
    detect_gpu()  # Log GPU info if available

    all_files = gather_files(start_dir)
    # Exclude files already under DEST.
    all_files = [f for f in all_files if not f.resolve().as_posix().startswith(DEST.resolve().as_posix())]
    file_log(f"Total files to process: {len(all_files)}")

    # Choose executor: on Windows threads; on others processes.
    if sys.platform == "win32":
        Executor = ThreadPoolExecutor
    else:
        Executor = ProcessPoolExecutor

    futures = []
    with Executor(max_workers=threads_num) as executor:
        if tqdm_available:
            pbar = tqdm(total=len(all_files), desc="Processing files")
        else:
            pbar = None
        for fp in all_files:
            futures.append(executor.submit(process_file, fp))
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as e:
                file_log(f"Error processing a file: {e}")
            if pbar:
                pbar.update(1)
        if pbar:
            pbar.close()

    file_log("File Organization Complete.")
    
    # Group similar files into series folders if enabled.
    if GROUP_SIMILAR:
        file_log("Starting to group similar files into series...")
        for root, dirs, _ in os.walk(str(DEST)):
            for d in dirs:
                folder = Path(root) / d
                group_similar_files_in_folder(folder)
    
    # Remove empty directories in the source area.
    for root, dirs, _ in os.walk(str(start_dir), topdown=False):
        for d in dirs:
            full_path = Path(root) / d
            try:
                if not any(full_path.iterdir()):
                    full_path.rmdir()
                    file_log(f"Removed empty directory: {full_path}")
            except Exception:
                continue
    file_log("All operations finished.")

if __name__ == "__main__":
    main()
