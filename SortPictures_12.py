#!/usr/bin/env python3
"""
Organize Files by Creation Date with Password Removal, Filename Sanitization,
Robust Metadata Extraction, and Series Grouping

This script organizes a wide range of files into a destination directory by
creation date. Files are transferred (copied or moved) into:
    DEST/normalizedExt/YYYY/MM/
where "normalizedExt" is the sanitized, Windows‑friendly file extension, and the
new filename is prefixed with the file's creation date in YYYYMMDD format.

Additional features:
  • Multiple metadata extraction methods (os.stat, ExifTool, Tikara, MediaInfo, EbookLib,
    Pillow-EXIF, Hachoir, filename parsing, and FileModifyDate).
  • Skips files with no valid dates.
  • Sanitizes filenames (replaces non-standard characters with underscores) and removes any
    pre-existing date prefix.
  • Optionally translates each word in the filename (excluding the extension) to English using
    googletrans if available.
  • Supports password removal for PDFs, Office documents, and ZIP-based archives.
  • Caches MD5 checksums for duplicate detection.
  • Processes files concurrently (dynamically chooses thread count) and reports progress
    via a minimal progress bar (using tqdm if available).
  • After transferring, similar files (90% similar by name) are grouped into series subfolders.
  • Provides self‑checks for external dependencies and prints instructions if missing.

Dependencies:
  External tools (must be in your PATH):
    - ExifTool, FFmpeg, MediaInfo
  Python packages (install via pip as needed):
    - python-magic (or python-magic-bin on Windows), mutagen, PyPDF2, tikara, EbookLib,
      msoffcrypto-tool, pyzipper, Pillow, hachoir, and optionally googletrans==4.0.0rc1,
      tqdm.
"""

########################################
#   User Configurable Options
########################################
# Adjust these defaults if you wish.
DEFAULT_DESTINATION = "/mnt/t/newPictures"   # Default destination directory
DEFAULT_ACTION = "copy"                        # "copy" or "move" files
DEFAULT_GROUP_SIMILAR = True                   # Whether to group similar files afterward

########################################
#   Command-Line Options
########################################
import argparse

def parse_args():
    parser = argparse.ArgumentParser(
        description="Organize files by creation date and transfer (copy/move) them to the destination."
    )
    parser.add_argument("--dest", type=str, help="Destination directory (overrides default).")
    parser.add_argument("--action", type=str, choices=["copy", "move"], help="Transfer mode: 'copy' or 'move'.")
    parser.add_argument("--no-group", action="store_true", help="Do not group similar files (series grouping off).")
    return parser.parse_args()

########################################
# Global Parameters (possibly overridden by command-line)
########################################
DEST = DEFAULT_DESTINATION
ACTION = DEFAULT_ACTION
GROUP_SIMILAR = DEFAULT_GROUP_SIMILAR

########################################
# Standard Imports & Setup
########################################
import os
import re
import subprocess
import hashlib
import shutil
import json
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Optional, List, Callable
from shutil import which

def command_exists(cmd: str) -> bool:
    return which(cmd) is not None

########################################
# Dependency Check (print instructions for missing dependencies)
########################################
def check_dependencies():
    # For system tools (warning messages only)
    tools = {
        "exiftool": "sudo apt-get install libimage-exiftool-perl",
        "mediainfo": "sudo apt-get install mediainfo",
        "ffmpeg": "sudo apt-get install ffmpeg",
        "magic": "sudo apt-get install libmagic1"
    }
    for tool, install_cmd in tools.items():
        if not command_exists(tool):
            print(f"WARNING: {tool} is not installed. Please install it (e.g., {install_cmd})", flush=True)
    # For Python libs, we assume the user installed from requirements.txt
    # If any critical module is missing, the script will error out.
    
check_dependencies()

########################################
# Python Library Availability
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

# Optional: Pillow for EXIF reading
try:
    from PIL import Image, ExifTags
    pillow_available = True
except ImportError:
    pillow_available = False

# Optional: hachoir metadata extraction
try:
    from hachoir.parser import createParser
    from hachoir.metadata import extractMetadata
    hachoir_available = True
except ImportError:
    hachoir_available = False

# Optional: googletrans for translation to English
try:
    from googletrans import Translator
    googletrans_available = True
except ImportError:
    googletrans_available = False

# Optional: tqdm for progress bar
try:
    from tqdm import tqdm
    tqdm_available = True
except ImportError:
    tqdm_available = False

translator: Optional[Translator] = Translator() if googletrans_available else None
_translation_cache = {}

########################################
# MD5 Caching for Performance
########################################
md5_cache = {}

########################################
# User Supplied Passwords
########################################
PASSWORD_LIST = ["@Manhwa_Arena", "\@Manhwa_Arena"]
PASSWORD_PROTECTED_EXT = {"pdf", "docx", "xlsx", "pptx", "zip", "cbz", "cb7", "cbt"}

########################################
# Other Configuration Variables
########################################
LOGFILE = os.path.join(DEST, "exif_move_log.txt")

# Supported file extensions (normalized, Windows-friendly)
SUPPORTED_EXT = {
    # Images
    "jpg", "jpeg", "png", "tif", "bmp", "gif", "heic", "cr2", "nef", "arw", "dng", "svg", "ai", "hdr", "raf",
    # Videos
    "mp4", "mov", "avi", "mkv", "wmv", "flv", "webm", "asf", "mxf", "mts", "rm", "swf", "mod", "3gp", "m4v",
    # Audio
    "mp3", "ogg", "wav", "flac", "aac", "m4a", "wma", "alac", "voc", "au", "amr", "m4b",
    # Archives/Comics (cbz → zip, cbr → rar)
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
# Filename Sanitization Functions
########################################
def clean_filename(filename: str) -> str:
    sanitized = re.sub(r"[^\w\.-]", "_", filename)
    sanitized = re.sub(r"_+", "_", sanitized)
    return sanitized.lstrip("_")

def update_filename_if_needed(filepath: str) -> str:
    base = os.path.basename(filepath)
    clean_base = clean_filename(base)
    if clean_base != base:
        new_filepath = os.path.join(os.path.dirname(filepath), clean_base)
        try:
            os.rename(filepath, new_filepath)
            file_log(f"Renamed file '{base}' to '{clean_base}'.")
            return new_filepath
        except Exception as e:
            file_log(f"Error renaming file {filepath}: {e}")
            return filepath
    return filepath

########################################
# Translation Functions (Translate To English)
########################################
def translate_to_english(text: str) -> str:
    normalized = re.sub(r"\s+", "_", text)
    if not googletrans_available or translator is None:
        return normalized
    if normalized in _translation_cache:
        return _translation_cache[normalized]
    try:
        result = translator.translate(normalized, dest="en")
        translated_text = re.sub(r"\s+", "_", result.text)
        _translation_cache[normalized] = translated_text
        return translated_text
    except Exception:
        return normalized

def process_filename_name(name: str) -> str:
    words = re.split(r"_+", name)
    processed_words = []
    for word in words:
        word = translate_to_english(word) if googletrans_available else word
        processed_words.append(word.strip())
    return "_".join(processed_words).replace(" ", "_")

def generate_new_target_filename(filepath: str, date_prefix: str) -> str:
    base = os.path.basename(filepath)
    base = clean_filename(base)
    # Remove any existing 8-digit date prefix (YYYYMMDD_) if present.
    base = re.sub(r"^\d{8}_", "", base)
    name_part, ext = os.path.splitext(base)
    processed_name = process_filename_name(name_part)
    new_filename = f"{date_prefix}_{processed_name}{ext}"
    return new_filename.replace(" ", "_")

########################################
# Additional Metadata Extraction Methods
########################################
# Pillow EXIF extraction
def get_date_exif_pillow(filepath: str) -> str:
    if not pillow_available:
        return ""
    try:
        image = Image.open(filepath)
        exif_data = image._getexif()
        if exif_data:
            for tag, value in exif_data.items():
                tag_name = ExifTags.TAGS.get(tag, tag)
                if tag_name in ["DateTimeOriginal", "DateTime"]:
                    # Expect format "YYYY:MM:DD HH:MM:SS"
                    parts = value.split()[0].split(":")
                    if len(parts) == 3:
                        return f"{parts[0]}:{parts[1]}:{parts[2]}"
    except Exception as e:
        file_log(f"Pillow EXIF extraction failed for {filepath}: {e}")
    return ""

# Hachoir metadata extraction
def get_date_hachoir(filepath: str) -> str:
    if not hachoir_available:
        return ""
    try:
        parser = createParser(filepath)
        if not parser:
            return ""
        metadata = extractMetadata(parser)
        if metadata and metadata.has("creation_date"):
            # creation_date value may be a datetime object
            date_value = metadata.get("creation_date")
            if isinstance(date_value, datetime):
                return date_value.strftime("%Y:%m:%d")
            else:
                # Try to parse string to extract year, month, day
                m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", str(date_value))
                if m:
                    Y, M, D = m.groups()
                    return f"{Y}:{M.zfill(2)}:{D.zfill(2)}"
    except Exception as e:
        file_log(f"Hachoir extraction failed for {filepath}: {e}")
    return ""

########################################
# Consolidated Metadata Extraction Chain
########################################
def get_date_stat(filepath: str) -> str:
    try:
        st = os.stat(filepath)
        timestamp = st.st_birthtime if hasattr(st, "st_birthtime") else st.st_mtime
        return datetime.fromtimestamp(timestamp).strftime("%Y:%m:%d")
    except Exception as e:
        file_log(f"Error in get_date_stat for {filepath}: {e}")
        return ""

def get_date_exif(filepath: str) -> str:
    if not command_exists("exiftool"):
        return ""
    for tag in ["-CreateDate", "-MediaCreateDate", "-QuickTime:CreateDate", "-ASF:FileCreateDate"]:
        try:
            output = subprocess.check_output(
                ["exiftool", "-s", "-s", "-s", tag, filepath],
                universal_newlines=True,
                stderr=subprocess.DEVNULL,
            ).strip()
            if output:
                return output
        except Exception:
            continue
    return ""

def get_date_tikara(filepath: str) -> str:
    if not tikara_available:
        return ""
    try:
        t = tikara.Tika()
        result = t.parse(filepath)
        metadata = result.get("metadata", {})
        for key in ["Creation-Date", "meta:creation_date", "dcterms:created"]:
            if key in metadata:
                return metadata[key]
    except Exception as e:
        file_log(f"Tikara extraction failed for {filepath}: {e}")
    return ""

def get_date_mediainfo(filepath: str) -> str:
    if not command_exists("mediainfo"):
        return ""
    try:
        output = subprocess.check_output(
            ["mediainfo", "--Output=JSON", filepath],
            universal_newlines=True,
            stderr=subprocess.DEVNULL,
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

def get_date_ebook(filepath: str) -> str:
    ext = Path(filepath).suffix.lower().lstrip(".")
    if ext != "epub" or not ebooklib_available:
        return ""
    try:
        book = epub.read_epub(filepath)
        dates = book.get_metadata("DC", "date")
        if dates:
            date_str = dates[0][0]
            m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", date_str)
            if m:
                Y, M, D = m.groups()
                return f"{Y}:{M.zfill(2)}:{D.zfill(2)}"
    except Exception as e:
        file_log(f"EbookLib extraction failed for {filepath}: {e}")
    return ""

def get_date_from_filename(filepath: str) -> str:
    basename = os.path.basename(filepath)
    match = re.search(r"(\d{4})[-_\s]?(\d{2})[-_\s]?(\d{2})", basename)
    if match:
        Y, M, D = match.groups()
        if 1900 <= int(Y) <= 2100 and 1 <= int(M) <= 12 and 1 <= int(D) <= 31:
            return f"{Y}:{M}:{D}"
    match = re.search(r"(\d{2})[-_\s]?(\d{2})[-_\s]?(\d{4})", basename)
    if match:
        D, M, Y = match.groups()
        if 1900 <= int(Y) <= 2100 and 1 <= int(M) <= 12 and 1 <= int(D) <= 31:
            return f"{Y}:{M}:{D}"
    return ""

def get_date_filemodify(filepath: str) -> str:
    if not command_exists("exiftool"):
        return ""
    try:
        output = subprocess.check_output(
            ["exiftool", "-s", "-s", "-s", "-FileModifyDate", filepath],
            universal_newlines=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        return output
    except Exception:
        return ""

def extract_date(filepath: str) -> str:
    # Try the chain of methods, including new Pillow and Hachoir methods.
    methods: List[Callable[[str], str]] = [
        get_date_stat,
        get_date_exif,
        get_date_tikara,
        get_date_mediainfo,
        get_date_ebook,
        get_date_exif_pillow,    # Pillow method added below
        get_date_hachoir,        # Hachoir method added below
        get_date_from_filename,
        get_date_filemodify,
    ]
    for method in methods:
        date_val = method(filepath)
        if date_val:
            return date_val
    return ""

# Pillow EXIF extraction method (additional)
def get_date_exif_pillow(filepath: str) -> str:
    if not pillow_available:
        return ""
    try:
        image = Image.open(filepath)
        exif_data = image._getexif()
        if exif_data:
            for tag, value in exif_data.items():
                tag_name = ExifTags.TAGS.get(tag, tag)
                if tag_name in ["DateTimeOriginal", "DateTime"]:
                    parts = value.split()[0].split(":")
                    if len(parts) == 3:
                        return f"{parts[0]}:{parts[1]}:{parts[2]}"
    except Exception as e:
        file_log(f"Pillow EXIF extraction failed for {filepath}: {e}")
    return ""

# Hachoir metadata extraction method (additional)
def get_date_hachoir(filepath: str) -> str:
    if not hachoir_available:
        return ""
    try:
        parser = createParser(filepath)
        if not parser:
            return ""
        metadata = extractMetadata(parser)
        if metadata and metadata.has("creation_date"):
            date_value = metadata.get("creation_date")
            if isinstance(date_value, datetime):
                return date_value.strftime("%Y:%m:%d")
            else:
                m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", str(date_value))
                if m:
                    Y, M, D = m.groups()
                    return f"{Y}:{M.zfill(2)}:{D.zfill(2)}"
    except Exception as e:
        file_log(f"Hachoir extraction failed for {filepath}: {e}")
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
        file_log(f"Warning: Failed to remove password from PDF {filepath}. Proceeding without decryption.")
        return True
    try:
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        temp_path = filepath + ".temp"
        with open(temp_path, "wb") as f_out:
            writer.write(f_out)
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
            office_file = msoffcrypto.OfficeFile(f)
            if not office_file.is_encrypted():
                return True
    except Exception as e:
        file_log(f"Error opening Office file {filepath}: {e}")
        return True
    decrypted = False
    for pwd in passwords:
        try:
            with open(filepath, "rb") as f:
                office_file = msoffcrypto.OfficeFile(f)
                office_file.load_key(password=pwd)
                temp_path = filepath + ".temp"
                with open(temp_path, "wb") as out:
                    office_file.decrypt(out)
                decrypted = True
                file_log(f"Decrypted Office file {filepath} using password: {pwd}")
                os.replace(temp_path, filepath)
                break
        except Exception:
            continue
    if not decrypted:
        file_log(f"Warning: Failed to remove password from Office file {filepath}. Proceeding without decryption.")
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
        file_log(f"Warning: Failed to remove password from ZIP file {filepath}. Proceeding without decryption.")
        return True
    try:
        temp_path = filepath + ".temp"
        with pyzipper.AESZipFile(filepath, "r") as zf_in:
            with pyzipper.AESZipFile(temp_path, "w", compression=pyzipper.ZIP_DEFLATED) as zf_out:
                for f in zf_in.namelist():
                    data = zf_in.read(f)
                    zf_out.writestr(f, data)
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
# Duplicate Handling via MD5 Checksum (with caching)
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
# Helper: Transfer File (copy vs move)
########################################
def transfer_file(src: str, dst: str) -> None:
    if ACTION == "move":
        shutil.move(src, dst)
    else:
        shutil.copy(src, dst)

########################################
# Minimal Progress Reporting via TQDM (if available)
########################################
from threading import Lock
progress_lock = Lock()
files_processed = 0

def update_progress():
    global files_processed
    with progress_lock:
        files_processed += 1

########################################
# File Log Function: Logs to file (full details only to log)
########################################
def file_log(message: str) -> None:
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    full_message = f"[{timestamp}] {message}"
    try:
        with open(LOGFILE, "a", encoding="utf-8") as f:
            f.write(full_message + "\n")
    except Exception:
        pass

########################################
# Process a Single File (Main Processing Function)
########################################
def process_file(filepath: str) -> None:
    try:
        filepath = update_filename_if_needed(filepath)
        # Get current extension and normalize it.
        current_ext = Path(filepath).suffix.lower().lstrip(".")
        current_ext = normalize_ext(current_ext)
        new_filepath = os.path.splitext(filepath)[0] + "." + current_ext
        if new_filepath != filepath:
            try:
                os.rename(filepath, new_filepath)
                file_log(f"Renamed extension for {filepath} to {new_filepath}")
                filepath = new_filepath
            except Exception as e:
                file_log(f"Error renaming file {filepath}: {e}")
        if current_ext not in SUPPORTED_EXT:
            detected_ext = detect_media_type(filepath)
            if detected_ext:
                new_filepath = os.path.splitext(filepath)[0] + "." + detected_ext
                file_log(f"Updating extension for {filepath} to {new_filepath} via MIME detection.")
                try:
                    os.rename(filepath, new_filepath)
                except Exception as e:
                    file_log(f"Error renaming file {filepath}: {e}")
                    return
                filepath = new_filepath
                current_ext = detected_ext
            else:
                file_log(f"Skipping unsupported file: {filepath}")
                return
        if current_ext in PASSWORD_PROTECTED_EXT:
            if not remove_file_password(filepath, PASSWORD_LIST):
                file_log(f"Warning: Could not remove password from {filepath}; processing anyway.")
        file_log(f"Processing supported file: {filepath}")
        date_val = extract_date(filepath)
        if not date_val:
            file_log(f"Could not determine date for {filepath}. Skipping.")
            return
        date_prefix = date_val.replace(":", "")
        year, month = date_prefix[:4], date_prefix[4:6]
        target_dir = os.path.join(DEST, current_ext, year, month)
        os.makedirs(target_dir, exist_ok=True)
        new_file_name = generate_new_target_filename(filepath, date_prefix)
        target_file = os.path.join(target_dir, new_file_name)
        if not os.path.exists(target_file):
            file_log(f"Transferring {filepath} -> {target_file}")
            try:
                transfer_file(filepath, target_file)
            except Exception as e:
                file_log(f"Error transferring {filepath}: {e}")
        else:
            try:
                same = (os.path.getsize(filepath) == os.path.getsize(target_file) and
                        md5sum(filepath) == md5sum(target_file))
            except Exception as e:
                file_log(f"Error comparing {filepath} and {target_file}: {e}")
                same = False
            if same:
                file_log(f"Identical duplicate found for {filepath}. Skipping transfer.")
            else:
                counter = 1
                base_name, extension = os.path.splitext(new_file_name)
                new_target_file = os.path.join(target_dir, f"{base_name}_{counter}{extension}")
                while os.path.exists(new_target_file):
                    counter += 1
                    new_target_file = os.path.join(target_dir, f"{base_name}_{counter}{extension}")
                file_log(f"Name collision. Transferring {filepath} -> {new_target_file}")
                try:
                    transfer_file(filepath, new_target_file)
                except Exception as e:
                    file_log(f"Error transferring duplicate {filepath}: {e}")
    finally:
        update_progress()

########################################
# Group Similar Files into a Series Folder
########################################
import difflib

def group_similar_files_in_folder(folder: str, similarity_threshold: float = 0.9) -> None:
    """
    Scans a given folder and groups files whose names (without date prefix and extension)
    are at least similarity_threshold (e.g., 0.9) similar. Files in each group are moved into
    a subfolder named after their common prefix.
    """
    files = [f for f in os.listdir(folder) if os.path.isfile(os.path.join(folder, f))]
    # Build a dictionary mapping base names (without date prefix and extension)
    base_names = {}
    for fname in files:
        # Remove date prefix if present
        new_name = re.sub(r"^\d{8}_", "", fname)
        name_part, _ = os.path.splitext(new_name)
        base_names[fname] = name_part
    grouped = {}
    # Compare every pair (simple O(n^2) approach; for large n, use clustering)
    for f1 in base_names:
        for f2 in base_names:
            if f1 >= f2:  # Avoid duplicate comparisons
                continue
            ratio = difflib.SequenceMatcher(None, base_names[f1], base_names[f2]).ratio()
            if ratio >= similarity_threshold:
                # Add both to a common group
                group_key = base_names[f1]  # using first as key (could be improved to common prefix)
                grouped.setdefault(group_key, set()).update({f1, f2})
    # For each group with more than one file, move them into a subfolder.
    for key, group_files in grouped.items():
        if len(group_files) < 2:
            continue
        series_folder = os.path.join(folder, f"series_{key}")
        os.makedirs(series_folder, exist_ok=True)
        for fname in group_files:
            src = os.path.join(folder, fname)
            dst = os.path.join(series_folder, fname)
            try:
                shutil.move(src, dst)
                file_log(f"Grouped similar file {fname} into series folder {series_folder}")
            except Exception as e:
                file_log(f"Error moving file {fname} into series folder: {e}")

########################################
# File Discovery using os.scandir()
########################################
def gather_files(root_dir: str) -> List[str]:
    file_list: List[str] = []
    def recursive_scan(dir_path: str) -> None:
        try:
            with os.scandir(dir_path) as it:
                for entry in it:
                    if entry.is_dir(follow_symlinks=False):
                        recursive_scan(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        file_list.append(entry.path)
        except Exception as e:
            file_log(f"Error scanning directory {dir_path}: {e}")
    recursive_scan(root_dir)
    return file_list

########################################
# Minimal Console Logging (Full log in file)
########################################
def console_log(message: str) -> None:
    # Only print minimal messages to the screen
    print(message, flush=True)

########################################
# Main Function
########################################
def main() -> None:
    global DEST, ACTION, LOGFILE, GROUP_SIMILAR
    args = parse_args()
    if args.dest:
        DEST = args.dest
    if args.action:
        ACTION = args.action
    if args.no_group:
        GROUP_SIMILAR = False
    LOGFILE = os.path.join(DEST, "exif_move_log.txt")
    if not os.path.exists(DEST):
        os.makedirs(DEST)
    with open(LOGFILE, "w", encoding="utf-8") as f:
        f.write("=== Starting File Organization ===\n")
    
    start_dir = os.getcwd()
    console_log("Starting file organization...")
    file_log(f"Working directory: {start_dir}")
    file_log(f"Destination: {DEST}")
    file_log(f"Transfer mode: {ACTION}")

    all_files = gather_files(start_dir)
    files_to_process = [f for f in all_files if not os.path.abspath(f).startswith(os.path.abspath(DEST))]
    file_log(f"Total files to process: {len(files_to_process)}")
    
    # Determine thread pool size dynamically (e.g., 2 * CPU cores, capped to 32)
    max_workers = min(32, (os.cpu_count() or 4) * 2)
    
    if tqdm_available:
        progress_bar = tqdm(total=len(files_to_process), desc="Processing files")
        def update_progress_tqdm():
            progress_bar.update(1)
        global update_progress
        update_progress = update_progress_tqdm
    
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [executor.submit(process_file, filepath) for filepath in files_to_process]
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as e:
                file_log(f"Error processing a file: {e}")
                continue

    file_log("File Organization Complete.")
    console_log("File organization complete.")
    
    # Optionally, group similar files by series in each destination subfolder.
    if GROUP_SIMILAR:
        file_log("Starting grouping of similar files (series detection)...")
        # Walk through each target folder in DEST
        for root_dir, dirs, _ in os.walk(DEST):
            for d in dirs:
                folder_path = os.path.join(root_dir, d)
                group_similar_files_in_folder(folder_path)
    
    # Optionally, remove empty directories from original directory.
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
        progress_bar.close()

if __name__ == "__main__":
    main()
