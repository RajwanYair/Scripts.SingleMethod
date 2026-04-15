#!/usr/bin/env python3
"""
Organize Files by Creation Date with Password Removal, Robust Metadata Extraction,
File Series Grouping, and Parallel Processing

Files are transferred into:
    DEST/normalizedExt/YYYY/MM/
— where "normalizedExt" is a Windows‑friendly file extension and the new filename
  begins with the file's creation date (YYYYMMDD_) and a sanitized (and optionally translated)
  base name.
  
Features:
  • Multiple metadata extraction methods (os.stat, ExifTool, Tikara, MediaInfo, EbookLib,
    Pillow EXIF, Hachoir, filename parsing, and ExifTool FileModifyDate) with a chain approach.
  • Skips files with no valid date.
  • Removes any pre‑existing date prefix before prepending the new one.
  • Normalizes file extensions:
         .cbz → .zip, .cbr → .rar, .tiff → .tif, and forces lower case.
  • Optionally translates each word (excluding the extension) to English if googletrans is available.
  • Supports password removal for PDFs (PyPDF2), Office files (msoffcrypto‑tool) and ZIP archives (pyzipper).
  • Caches MD5 checksums for duplicate detection.
  • Processes files in parallel with a thread pool (user‑specified --threads or defaults to os.cpu_count()).
  • Minimal console progress (a progress bar if tqdm is available) plus a full log saved to a log file.
  • After processing, groups similar files (>=90% name similarity) into series folders.
  • Checks for GPU availability using “nvidia-smi” (GPU usage is logged but not integrated into processing).

External Dependencies (must be in your PATH):
  • ExifTool, FFmpeg, MediaInfo
Python Packages (install via pip as needed):
  • python-magic (or python-magic-bin on Windows), mutagen, PyPDF2, tikara, EbookLib,
    msoffcrypto-tool, pyzipper, Pillow, hachoir, and optionally googletrans==4.0.0rc1, tqdm
"""

########################################
# User Configurable Options & Command-Line Arguments
########################################
import argparse
def parse_args():
    parser = argparse.ArgumentParser(
        description="Organize files by creation date and transfer them to the destination."
    )
    parser.add_argument("--dest", type=str, help="Destination directory (overrides default).")
    parser.add_argument("--action", type=str, choices=["copy", "move"],
                        help="Transfer mode: 'copy' (default) or 'move'.")
    parser.add_argument("--threads", type=int, help="Number of parallel threads to use. Defaults to CPU count.")
    parser.add_argument("--no-group", action="store_true",
                        help="Do not group similar files (series grouping off).")
    return parser.parse_args()

# Default globals (can be overridden)
DEFAULT_DESTINATION = "/mnt/t/newPictures"
DEFAULT_ACTION = "copy"
DEFAULT_GROUP_SIMILAR = True

DEST = DEFAULT_DESTINATION
ACTION = DEFAULT_ACTION
GROUP_SIMILAR = DEFAULT_GROUP_SIMILAR
THREADS = None

########################################
# Standard imports
########################################
import os, re, subprocess, hashlib, shutil, json
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Optional, List, Callable
from shutil import which

def command_exists(cmd: str) -> bool:
    return which(cmd) is not None

########################################
# Dependency Check and GPU Detection
########################################
def check_dependencies():
    # Check system tools and print instructions if missing.
    tools = {
        "exiftool": "sudo apt-get install libimage-exiftool-perl",
        "mediainfo": "sudo apt-get install mediainfo",
        "ffmpeg": "sudo apt-get install ffmpeg",
        "nvidia-smi": "If using NVIDIA GPU, ensure proper drivers are installed."
    }
    for tool, install_cmd in tools.items():
        if not command_exists(tool):
            print(f"WARNING: {tool} not found. To install, run: {install_cmd}", flush=True)

def check_gpu() -> bool:
    # Check if NVIDIA GPU is available via nvidia-smi
    if command_exists("nvidia-smi"):
        try:
            result = subprocess.check_output(["nvidia-smi"], universal_newlines=True)
            if "GPU" in result:
                print("GPU detected. (Note: GPU acceleration is not integrated in this script.)", flush=True)
                return True
        except Exception:
            pass
    return False

check_dependencies()
GPU_AVAILABLE = check_gpu()

########################################
# Python Library Availability (Attempt imports)
########################################
try:
    import magic
    magic_available = True
except ImportError:
    magic_available = False

try:
    import mutagen
    mutagen_available = True
except ImportError:
    mutagen_available = False

try:
    import PyPDF2
    pypdf2_available = True
except ImportError:
    pypdf2_available = False

try:
    import tikara
    tikara_available = True
except ImportError:
    tikara_available = False

try:
    from ebooklib import epub
    ebooklib_available = True
except ImportError:
    ebooklib_available = False

try:
    import msoffcrypto
    msoffcrypto_available = True
except ImportError:
    msoffcrypto_available = False

try:
    import pyzipper
    pyzipper_available = True
except ImportError:
    pyzipper_available = False

# Optional libraries:
try:
    from PIL import Image, ExifTags
    pillow_available = True
except ImportError:
    pillow_available = False

try:
    from hachoir.parser import createParser
    from hachoir.metadata import extractMetadata
    hachoir_available = True
except ImportError:
    hachoir_available = False

try:
    from googletrans import Translator
    googletrans_available = True
except ImportError:
    googletrans_available = False

try:
    from tqdm import tqdm
    tqdm_available = True
except ImportError:
    tqdm_available = False

translator: Optional[Translator] = Translator() if googletrans_available else None
_translation_cache = {}

########################################
# MD5 Caching for Duplicate Detection
########################################
md5_cache = {}

########################################
# User Supplied Passwords & Configuration
########################################
PASSWORD_LIST = ["@Manhwa_Arena", "\@Manhwa_Arena"]
PASSWORD_PROTECTED_EXT = {"pdf", "docx", "xlsx", "pptx", "zip", "cbz", "cb7", "cbt"}

########################################
# Other Config Variables
########################################
LOGFILE = os.path.join(DEST, "exif_move_log.txt")
SUPPORTED_EXT = {
    # Images
    "jpg", "jpeg", "png", "tif", "bmp", "gif", "heic", "cr2", "nef", "arw", "dng", "svg", "ai", "hdr", "raf",
    # Videos
    "mp4", "mov", "avi", "mkv", "wmv", "flv", "webm", "asf", "mxf", "mts", "rm", "swf", "mod", "3gp", "m4v",
    # Audio
    "mp3", "ogg", "wav", "flac", "aac", "m4a", "wma", "alac", "voc", "au", "amr", "m4b",
    # Archives/Comics (cbz and cbr will be normalized)
    "zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso",
    # Documents/Office & eBooks
    "doc", "docx", "pdf", "ppt", "pptx", "xls", "xlsx", "odt", "ods", "odp", "epub", "rtf", "txt", "csv",
    "mobi", "azw3", "fb2", "lit",
    # Windows Metafile
    "wmf",
    # Google File Types
    "gdoc", "gsheet", "gslide", "gdraw", "gform", "gtable"
}

########################################
# Utility: Normalize File Extension
########################################
def normalize_ext(ext: str) -> str:
    ext = ext.lower().strip(".")
    if ext == "cbz":
        return "zip"
    if ext == "cbr":
        return "rar"
    if ext == "tiff":
        return "tif"
    return ext

########################################
# Filename Sanitization & Update
########################################
def clean_filename(filename: str) -> str:
    sanitized = re.sub(r"[^\w\.-]", "_", filename)
    sanitized = re.sub(r"_+", "_", sanitized)
    return sanitized.lstrip("_")

def update_filename_if_needed(filepath: str) -> str:
    base = os.path.basename(filepath)
    cf = clean_filename(base)
    if cf != base:
        new_fp = os.path.join(os.path.dirname(filepath), cf)
        try:
            os.rename(filepath, new_fp)
            file_log(f"Renamed file '{base}' to '{cf}'.")
            return new_fp
        except Exception as e:
            file_log(f"Error renaming file {filepath}: {e}")
            return filepath
    return filepath

########################################
# Translation Functions (Translate to English)
########################################
def translate_to_english(text: str) -> str:
    norm = re.sub(r"\s+", "_", text)
    if not googletrans_available or translator is None:
        return norm
    if norm in _translation_cache:
        return _translation_cache[norm]
    try:
        result = translator.translate(norm, dest="en")
        ttext = re.sub(r"\s+", "_", result.text)
        _translation_cache[norm] = ttext
        return ttext
    except Exception:
        return norm

def process_filename_name(name: str) -> str:
    words = re.split(r"_+", name)
    return "_".join(word.strip() if not googletrans_available else translate_to_english(word) for word in words).replace(" ","_")

def generate_new_target_filename(filepath: str, date_prefix: str) -> str:
    base = os.path.basename(filepath)
    base = clean_filename(base)
    # Remove pre-existing YYYYMMDD_ prefix
    base = re.sub(r"^\d{8}_", "", base)
    name_part, ext = os.path.splitext(base)
    new_name = f"{date_prefix}_{process_filename_name(name_part)}{ext}"
    return new_name.replace(" ", "_")

########################################
# Additional Metadata Extraction Methods
########################################
# Pillow EXIF
try:
    from PIL import Image, ExifTags
except ImportError:
    pass
def get_date_exif_pillow(filepath: str) -> str:
    if not pillow_available:
        return ""
    try:
        img = Image.open(filepath)
        exif = img._getexif()
        if exif:
            for tag, value in exif.items():
                tag_name = ExifTags.TAGS.get(tag, tag)
                if tag_name in ["DateTimeOriginal", "DateTime"]:
                    parts = value.split()[0].split(":")
                    if len(parts)==3:
                        return f"{parts[0]}:{parts[1]}:{parts[2]}"
    except Exception as e:
        file_log(f"Pillow EXIF extraction failed for {filepath}: {e}")
    return ""

# Hachoir extraction
def get_date_hachoir(filepath: str) -> str:
    if not hachoir_available:
        return ""
    try:
        parser = createParser(filepath)
        if not parser:
            return ""
        metadata = extractMetadata(parser)
        if metadata and metadata.has("creation_date"):
            d = metadata.get("creation_date")
            if isinstance(d, datetime):
                return d.strftime("%Y:%m:%d")
            else:
                m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", str(d))
                if m:
                    Y, M, D = m.groups()
                    return f"{Y}:{M.zfill(2)}:{D.zfill(2)}"
    except Exception as e:
        file_log(f"Hachoir extraction failed for {filepath}: {e}")
    return ""

########################################
# Consolidated Metadata Extraction (Chain of Methods)
########################################
def get_date_stat(filepath: str) -> str:
    try:
        st = os.stat(filepath)
        ts = st.st_birthtime if hasattr(st, "st_birthtime") else st.st_mtime
        return datetime.fromtimestamp(ts).strftime("%Y:%m:%d")
    except Exception as e:
        file_log(f"Error in get_date_stat for {filepath}: {e}")
        return ""

def get_date_exif(filepath: str) -> str:
    if not command_exists("exiftool"):
        return ""
    for t in ["-CreateDate", "-MediaCreateDate", "-QuickTime:CreateDate", "-ASF:FileCreateDate"]:
        try:
            out = subprocess.check_output(["exiftool", "-s", "-s", "-s", t, filepath],
                                          universal_newlines=True,
                                          stderr=subprocess.DEVNULL).strip()
            if out:
                return out
        except Exception:
            continue
    return ""

def get_date_tikara(filepath: str) -> str:
    if not tikara_available:
        return ""
    try:
        t = tikara.Tika()
        res = t.parse(filepath)
        meta = res.get("metadata", {})
        for key in ["Creation-Date", "meta:creation_date", "dcterms:created"]:
            if key in meta:
                return meta[key]
    except Exception as e:
        file_log(f"Tikara extraction failed for {filepath}: {e}")
    return ""

def get_date_mediainfo(filepath: str) -> str:
    if not command_exists("mediainfo"):
        return ""
    try:
        out = subprocess.check_output(["mediainfo", "--Output=JSON", filepath],
                                      universal_newlines=True,
                                      stderr=subprocess.DEVNULL)
        d = json.loads(out)
        for track in d.get("media", {}).get("track", []):
            for key in ["Encoded_Date", "Tagged_Date"]:
                if key in track:
                    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", track[key])
                    if m:
                        return ":".join(m.groups())
    except Exception as e:
        file_log(f"Mediainfo extraction failed for {filepath}: {e}")
    return ""

def get_date_ebook(filepath: str) -> str:
    ext = Path(filepath).suffix.lower().lstrip(".")
    if ext != "epub" or not ebooklib_available:
        return ""
    try:
        book = epub.read_epub(filepath)
        dates = book.get_metadata("DC", "date")
        if dates:
            ds = dates[0][0]
            m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", ds)
            if m:
                Y, M, D = m.groups()
                return f"{Y}:{M.zfill(2)}:{D.zfill(2)}"
    except Exception as e:
        file_log(f"EbookLib extraction failed for {filepath}: {e}")
    return ""

def get_date_from_filename(filepath: str) -> str:
    bname = os.path.basename(filepath)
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

def get_date_filemodify(filepath: str) -> str:
    if not command_exists("exiftool"):
        return ""
    try:
        out = subprocess.check_output(["exiftool", "-s", "-s", "-s", "-FileModifyDate", filepath],
                                      universal_newlines=True,
                                      stderr=subprocess.DEVNULL).strip()
        return out
    except Exception:
        return ""

# Chain all extractors (order matters)
def extract_date(filepath: str) -> str:
    methods: List[Callable[[str], str]] = [
        get_date_stat,
        get_date_exif,
        get_date_tikara,
        get_date_mediainfo,
        get_date_ebook,
        get_date_exif_pillow,
        get_date_hachoir,
        get_date_from_filename,
        get_date_filemodify,
    ]
    for m in methods:
        d = m(filepath)
        if d:
            return d
    return ""

########################################
# Password Removal Functions (PDF, Office, ZIP)
########################################
def remove_pdf_password(filepath: str, passwords: List[str]) -> bool:
    if not pypdf2_available:
        file_log("PyPDF2 not available; cannot remove PDF password.")
        return True
    from PyPDF2 import PdfReader, PdfWriter
    try:
        reader = PdfReader(filepath)
        if not reader.is_encrypted:
            return True
    except Exception as e:
        file_log(f"Error reading PDF {filepath}: {e}")
        return True
    decrypted = False
    for pwd in passwords:
        try:
            result = reader.decrypt(pwd)
            if result or (hasattr(reader, "is_encrypted") and not reader.is_encrypted):
                decrypted = True
                file_log(f"Decrypted PDF {filepath} using password: {pwd}")
                break
        except Exception:
            continue
    if not decrypted:
        file_log(f"Warning: Failed to remove password from PDF {filepath}.")
        return True
    try:
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        temp_path = filepath + ".temp"
        with open(temp_path, "wb") as fout:
            writer.write(fout)
        os.replace(temp_path, filepath)
        file_log(f"Removed password from PDF {filepath}.")
        return True
    except Exception as e:
        file_log(f"Error writing decrypted PDF for {filepath}: {e}")
        if os.path.exists(temp_path):
            os.remove(temp_path)
        return True

def remove_office_password(filepath: str, passwords: List[str]) -> bool:
    ext = Path(filepath).suffix.lower().lstrip(".")
    if ext not in {"docx", "xlsx", "pptx"} or not msoffcrypto_available:
        return True
    try:
        with open(filepath, "rb") as f:
            ofile = msoffcrypto.OfficeFile(f)
            if not ofile.is_encrypted():
                return True
    except Exception as e:
        file_log(f"Error opening Office file {filepath}: {e}")
        return True
    decrypted = False
    for pwd in passwords:
        try:
            with open(filepath, "rb") as f:
                ofile = msoffcrypto.OfficeFile(f)
                ofile.load_key(password=pwd)
                temp_path = filepath + ".temp"
                with open(temp_path, "wb") as out:
                    ofile.decrypt(out)
                decrypted = True
                file_log(f"Decrypted Office file {filepath} using password: {pwd}")
                os.replace(temp_path, filepath)
                break
        except Exception:
            continue
    if not decrypted:
        file_log(f"Warning: Failed to remove password from Office file {filepath}.")
        return True
    return True

def remove_zip_password(filepath: str, passwords: List[str]) -> bool:
    if not pyzipper_available:
        file_log("pyzipper not available; cannot remove ZIP password.")
        return True
    try:
        with pyzipper.AESZipFile(filepath) as zf:
            if not zf.needs_password():
                return True
    except Exception as e:
        file_log(f"Error reading ZIP file {filepath}: {e}")
        return True
    decrypted = False
    for pwd in passwords:
        try:
            with pyzipper.AESZipFile(filepath) as zf:
                zf.pwd = pwd.encode("utf-8")
                if zf.namelist():
                    _ = zf.read(zf.namelist()[0])
                    decrypted = True
                    file_log(f"Decrypted ZIP file {filepath} using password: {pwd}")
        except Exception:
            continue
        if decrypted:
            break
    if not decrypted:
        file_log(f"Warning: Failed to remove password from ZIP file {filepath}.")
        return True
    try:
        temp_path = filepath + ".temp"
        with pyzipper.AESZipFile(filepath, "r") as zin:
            with pyzipper.AESZipFile(temp_path, "w", compression=pyzipper.ZIP_DEFLATED) as zout:
                for f in zin.namelist():
                    data = zin.read(f)
                    zout.writestr(f, data)
        os.replace(temp_path, filepath)
        file_log(f"Removed password from ZIP file {filepath}.")
        return True
    except Exception as e:
        file_log(f"Error removing ZIP password for {filepath}: {e}")
        if os.path.exists(temp_path):
            os.remove(temp_path)
        return False

def remove_file_password(filepath: str, passwords: List[str]) -> bool:
    ext = Path(filepath).suffix.lower().lstrip(".")
    if ext not in PASSWORD_PROTECTED_EXT:
        return True
    if ext == "pdf":
        return remove_pdf_password(filepath, passwords)
    elif ext in {"docx", "xlsx", "pptx"}:
        return remove_office_password(filepath, passwords)
    elif ext in {"zip", "cbz", "cb7", "cbt"}:
        return remove_zip_password(filepath, passwords)
    else:
        return True

########################################
# Duplicate MD5 Check (with caching)
########################################
def md5sum(filepath: str) -> str:
    if filepath in md5_cache:
        return md5_cache[filepath]
    hash_md5 = hashlib.md5()
    try:
        with open(filepath, "rb") as f:
            for chunk in iter(lambda: f.read(4096), b""):
                hash_md5.update(chunk)
        md5_cache[filepath] = hash_md5.hexdigest()
    except Exception as e:
        file_log(f"Error computing MD5 for {filepath}: {e}")
    return md5_cache.get(filepath, "")

########################################
# Helper: Transfer File (Copy or Move)
########################################
def transfer_file(src: str, dst: str) -> None:
    if ACTION == "move":
        shutil.move(src, dst)
    else:
        shutil.copy(src, dst)

########################################
# Minimal Progress Reporting (using tqdm if available)
########################################
from threading import Lock
progress_lock = Lock()
files_processed = 0

def update_progress():
    global files_processed
    with progress_lock:
        files_processed += 1
        if not tqdm_available and files_processed % 10 == 0:
            print(f"{files_processed} files processed...", flush=True)

########################################
# File Log (full details to log file only)
########################################
def file_log(message: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    full = f"[{ts}] {message}"
    try:
        with open(LOGFILE, "a", encoding="utf-8") as f:
            f.write(full + "\n")
    except Exception:
        pass

########################################
# Series Grouping: Group files with 90% similar names
########################################
import difflib
def group_similar_files_in_folder(folder: str, threshold: float = 0.9) -> None:
    files = [f for f in os.listdir(folder) if os.path.isfile(os.path.join(folder, f))]
    base_names = {f: re.sub(r"^\d{8}_", "", os.path.splitext(f)[0]) for f in files}
    groups = {}
    for f1 in base_names:
        for f2 in base_names:
            if f1 >= f2:
                continue
            if difflib.SequenceMatcher(None, base_names[f1], base_names[f2]).ratio() >= threshold:
                groups.setdefault(f1, set()).update({f1, f2})
    for key, grp in groups.items():
        if len(grp) < 2:
            continue
        series_name = f"series_{key}"
        series_folder = os.path.join(folder, series_name)
        os.makedirs(series_folder, exist_ok=True)
        for fname in grp:
            src = os.path.join(folder, fname)
            dst = os.path.join(series_folder, fname)
            try:
                shutil.move(src, dst)
                file_log(f"Grouped {fname} into series folder {series_folder}")
            except Exception as e:
                file_log(f"Error grouping file {fname}: {e}")

########################################
# Gather Files Recursively using os.scandir()
########################################
def gather_files(root_dir: str) -> List[str]:
    flist: List[str] = []
    def recursive_scan(dir_path: str) -> None:
        try:
            with os.scandir(dir_path) as it:
                for entry in it:
                    if entry.is_dir(follow_symlinks=False):
                        recursive_scan(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        flist.append(entry.path)
        except Exception as e:
            file_log(f"Error scanning directory {dir_path}: {e}")
    recursive_scan(root_dir)
    return flist

########################################
# Main Processing (Minimal Console Output, Full Log to File)
########################################
def process_file(filepath: str) -> None:
    try:
        filepath = update_filename_if_needed(filepath)
        current_ext = normalize_ext(Path(filepath).suffix.lower().lstrip("."))
        new_fp = os.path.splitext(filepath)[0] + "." + current_ext
        if new_fp != filepath:
            try:
                os.rename(filepath, new_fp)
                file_log(f"Renamed extension for {filepath} to {new_fp}")
                filepath = new_fp
            except Exception as e:
                file_log(f"Error renaming file {filepath}: {e}")
        if current_ext not in SUPPORTED_EXT:
            detected = detect_media_type(filepath)
            if detected:
                new_fp = os.path.splitext(filepath)[0] + "." + detected
                file_log(f"Updating extension for {filepath} to {new_fp} via MIME detection.")
                try:
                    os.rename(filepath, new_fp)
                except Exception as e:
                    file_log(f"Error renaming file {filepath}: {e}")
                    return
                filepath = new_fp
                current_ext = detected
            else:
                file_log(f"Skipping unsupported file: {filepath}")
                return
        if current_ext in PASSWORD_PROTECTED_EXT:
            if not remove_file_password(filepath, PASSWORD_LIST):
                file_log(f"Warning: Could not remove password for {filepath}.")
        file_log(f"Processing file: {filepath}")
        d_val = extract_date(filepath)
        if not d_val:
            file_log(f"Could not determine date for {filepath}. Skipping.")
            return
        date_pref = d_val.replace(":", "")
        year, month = date_pref[:4], date_pref[4:6]
        tgt_dir = os.path.join(DEST, current_ext, year, month)
        os.makedirs(tgt_dir, exist_ok=True)
        new_name = generate_new_target_filename(filepath, date_pref)
        tgt_file = os.path.join(tgt_dir, new_name)
        if not os.path.exists(tgt_file):
            file_log(f"Transferring {filepath} -> {tgt_file}")
            try:
                transfer_file(filepath, tgt_file)
            except Exception as e:
                file_log(f"Error transferring {filepath}: {e}")
        else:
            try:
                same = (os.path.getsize(filepath) == os.path.getsize(tgt_file) and
                        md5sum(filepath) == md5sum(tgt_file))
            except Exception as e:
                file_log(f"Error comparing {filepath} and {tgt_file}: {e}")
                same = False
            if same:
                file_log(f"Identical duplicate for {filepath}. Skipping transfer.")
            else:
                cnt = 1
                base, ext = os.path.splitext(new_name)
                new_tgt = os.path.join(tgt_dir, f"{base}_{cnt}{ext}")
                while os.path.exists(new_tgt):
                    cnt += 1
                    new_tgt = os.path.join(tgt_dir, f"{base}_{cnt}{ext}")
                file_log(f"Name collision. Transferring {filepath} -> {new_tgt}")
                try:
                    transfer_file(filepath, new_tgt)
                except Exception as e:
                    file_log(f"Error transferring duplicate {filepath}: {e}")
    finally:
        update_progress()

########################################
# Main Function
########################################
def main() -> None:
    global DEST, ACTION, LOGFILE, GROUP_SIMILAR, THREADS
    args = parse_args()
    if args.dest:
        DEST = args.dest
    if args.action:
        ACTION = args.action
    if args.no_group:
        GROUP_SIMILAR = False
    if args.threads:
        THREADS = args.threads
    else:
        THREADS = os.cpu_count() or 4

    LOGFILE = os.path.join(DEST, "exif_move_log.txt")
    if not os.path.exists(DEST):
        os.makedirs(DEST)
    with open(LOGFILE, "w", encoding="utf-8") as f:
        f.write("=== Starting File Organization ===\n")
    
    start_dir = os.getcwd()
    # Minimal console output
    if tqdm_available:
        progress_bar = tqdm(total=0, unit="file", desc="Progress")
    else:
        print("Starting file organization...", flush=True)
    
    file_log(f"Working directory: {start_dir}")
    file_log(f"Destination: {DEST}")
    file_log(f"Transfer mode: {ACTION}")
    file_log(f"Using {THREADS} parallel threads.")
    
    all_files = gather_files(start_dir)
    # Exclude files already in DEST
    files_to_process = [f for f in all_files if not os.path.abspath(f).startswith(os.path.abspath(DEST))]
    file_log(f"Total files to process: {len(files_to_process)}")
    
    if tqdm_available:
        from tqdm import tqdm
        pbar = tqdm(total=len(files_to_process), desc="Processing files")
        def update_progress_tqdm():
            pbar.update(1)
        global update_progress
        update_progress = update_progress_tqdm
    
    with ThreadPoolExecutor(max_workers=THREADS) as executor:
        futures = [executor.submit(process_file, fp) for fp in files_to_process]
        for fut in as_completed(futures):
            try:
                fut.result()
            except Exception as e:
                file_log(f"Error processing a file: {e}")
    file_log("File Organization Complete.")
    print("File organization complete.", flush=True)
    
    # Optionally group similar files in each destination subfolder.
    if GROUP_SIMILAR:
        file_log("Starting similar file grouping...")
        for root_dir, dirs, _ in os.walk(DEST):
            for d in dirs:
                folder_path = os.path.join(root_dir, d)
                group_similar_files_in_folder(folder_path)
    
    # Clean up any empty directories in the source.
    for root_dir, dirs, _ in os.walk(start_dir, topdown=False):
        for d in dirs:
            full_d = os.path.join(root_dir, d)
            try:
                if not os.listdir(full_d):
                    os.rmdir(full_d)
                    file_log(f"Removed empty directory: {full_d}")
            except Exception:
                continue
    file_log("All operations finished.")
    if tqdm_available:
        pbar.close()

if __name__ == "__main__":
    main()
