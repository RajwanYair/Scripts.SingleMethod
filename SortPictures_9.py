#!/usr/bin/env python3
"""
Enhanced Cross-Platform File Organizer
========================================

This script organizes a wide range of file types by copying (or moving) them into a structured 
destination folder based on their creation date. Files are stored in the format:

    DEST/file-ext/YYYY/MM/YYYYMMDD_filename.ext

Key Features:
--------------
1. **Configurable Behavior:**
   - The user can specify the destination folder via the command-line (--dest).
   - The user can choose whether to copy or move files via the command-line (--action), 
     with "copy" as default.
   - Hard-coded defaults are set in the script and can be edited directly.

2. **Metadata Extraction:**
   - Attempts to extract creation dates using various methods:
     os.stat, ExifTool, Tikara, MediaInfo, EbookLib (for EPUB), filename parsing, and a fallback 
     using ExifTool’s FileModifyDate.

3. **Filename Sanitization & Translation:**
   - All whitespace is replaced with underscores.
   - Non-alphanumeric characters (except period, underscore, hyphen) are replaced with underscores.
   - Multiple underscores are collapsed into one.
   - Leading underscores are removed.
   - Non‑English words in filenames are automatically translated to English (using googletrans).

4. **Unique Filenames:**
   - Each filename is prefixed with the creation date in the format YYYYMMDD.
   - If a file with the same name already exists, a counter is appended.

5. **Password Protection Handling:**
   - The script checks for password-protected files (PDF, Office, ZIP). It attempts decryption 
     (via PyPDF2, msoffcrypto-tool, or pyzipper) and, if it fails, logs a warning while continuing to process the file.

6. **Detailed Status Logging:**
   - For every file, the script prints clear status messages that explain:
     – What the filename was changed to.
     – File type detection.
     – Date extraction.
     – Final destination and action (copy or move).
   - All logs are printed to the screen and appended to a log file.

7. **Cross-Platform & Multi-threaded:**
   - Uses os.path and pathlib for OS-independent path handling.
   - Processes files concurrently using ThreadPoolExecutor (16 threads).
   - Checks for external tools (ExifTool, MediaInfo, etc.) and Python libraries using try‑except and which().

Installation Instructions (Example):
---------------------------------------
On Linux:
    sudo apt-get install exiftool ffmpeg mediainfo
    pip install python-magic mutagen PyPDF2 tikara EbookLib msoffcrypto-tool pyzipper googletrans==4.0.0-rc1

On Windows:
    (Ensure ExifTool, FFmpeg, and MediaInfo are in your PATH)
    pip install python-magic-bin mutagen PyPDF2 tikara EbookLib msoffcrypto-tool pyzipper googletrans==4.0.0-rc1

"""

import os
import re
import subprocess
import hashlib
import shutil
import json
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import sys
import argparse

# -------------------------------
# External Command Checker
# -------------------------------
from shutil import which

def command_exists(cmd):
    return which(cmd) is not None

# -------------------------------
# Check for External Python Libraries
# -------------------------------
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

try:
    from googletrans import Translator
    translator = Translator()
    googletrans_available = True
except ImportError:
    googletrans_available = False

# -------------------------------
# Global Constants (Default Settings)
# -------------------------------
# Default destination directory; can be overridden via command-line.
DEFAULT_DEST = "/mnt/t/newPictures"  # Change this default if needed.
# Default file action: "copy" (use "move" to move instead).
DEFAULT_ACTION = "copy"
# Log file name in the destination directory.
LOGFILE = os.path.join(DEFAULT_DEST, "exif_move_log.txt")

# Supported file extensions (all lowercase without the dot).
SUPPORTED_EXT = {
    # Images (including RAF)
    "jpg", "jpeg", "png", "tiff", "tif", "bmp", "gif", "heic", "cr2", "nef", "arw", "dng",
    "svg", "ai", "hdr", "raf",
    # Videos (including mod, 3gp, m4v)
    "mp4", "mov", "avi", "mkv", "wmv", "flv", "webm", "asf", "mxf", "mts", "rm", "swf", "mod", "3gp", "m4v",
    # Audio (including AMR and M4B)
    "mp3", "ogg", "wav", "flac", "aac", "m4a", "wma", "alac", "voc", "au", "amr", "m4b",
    # Archives & Comics
    "zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso", "cbr", "cbz", "cb7", "cbt",
    # Documents/Office & eBooks
    "doc", "docx", "pdf", "ppt", "pptx", "xls", "xlsx", "odt", "ods", "odp", "epub", "rtf", "txt", "csv",
    # eBooks (if not already included)
    "mobi", "azw3", "fb2", "lit",
    # Windows Metafile
    "wmf",
    # Google file types
    "gdoc", "gsheet", "gslide", "gdraw", "gform", "gtable"
}

# -------------------------------
# Logging Function
# -------------------------------
def log(message):
    """Prints a status message and appends it to the log file."""
    print(message)
    try:
        with open(LOGFILE, "a", encoding="utf-8") as f:
            f.write(message + "\n")
    except Exception as err:
        print("Logging error:", err)

# -------------------------------
# Filename Sanitization & Translation Functions
# -------------------------------
def translate_non_english_words(text):
    """
    Translates text to English using googletrans.
    If translation fails or is unavailable, returns the original text.
    """
    if not googletrans_available:
        return text
    try:
        detected = translator.detect(text)
        if detected.lang != "en":
            translated = translator.translate(text, dest="en").text
            return translated
        return text
    except Exception as e:
        log(f"Translation error for '{text}': {e}")
        return text

def clean_filename(filename):
    """
    Sanitizes the filename:
      - Replaces spaces with underscores.
      - Translates non-English words in the base name to English.
      - Replaces non-alphanumeric (except period, underscore, hyphen) characters with underscores.
      - Collapses multiple underscores and removes leading underscores.
    """
    filename = filename.replace(" ", "_")
    base, ext = os.path.splitext(filename)
    base = translate_non_english_words(base)
    base = re.sub(r'[^\w\.-]', '_', base)
    base = re.sub(r'_+', '_', base).lstrip('_')
    return base + ext.lower()

def update_filename_if_needed(filepath):
    """
    Checks and renames the file to a sanitized version if needed.
    Returns the updated file path.
    """
    base = os.path.basename(filepath)
    clean_base = clean_filename(base)
    if clean_base != base:
        new_filepath = os.path.join(os.path.dirname(filepath), clean_base)
        try:
            os.rename(filepath, new_filepath)
            log(f"Renamed file '{base}' to '{clean_base}'.")
            return new_filepath
        except Exception as e:
            log(f"Error renaming file {filepath}: {e}")
            return filepath
    return filepath

# -------------------------------
# MIME Type Detection using python-magic
# -------------------------------
def detect_media_type(filepath):
    """
    Uses python-magic to detect the MIME type and map it to a supported extension.
    Returns the extension (without the dot) if recognized, or an empty string.
    """
    if not magic_available:
        return ""
    try:
        mime = magic.from_file(filepath, mime=True)
        mime_to_ext = {
            # Images
            "image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/bmp": "bmp",
            "image/tiff": "tiff", "image/webp": "webp", "image/svg+xml": "svg", "application/postscript": "ai",
            "image/x-raw": "raf",
            # Videos
            "video/mp4": "mp4", "video/quicktime": "mov", "video/x-msvideo": "avi", "video/x-matroska": "mkv",
            "video/webm": "webm", "video/x-ms-wmv": "wmv", "video/x-ms-asf": "asf", "video/mxf": "mxf",
            "video/3gpp": "3gp", "video/3gpp2": "3gp", "video/x-m4v": "m4v",
            # Audio
            "audio/mpeg": "mp3", "audio/ogg": "ogg", "audio/x-wav": "wav", "audio/flac": "flac",
            "audio/aac": "aac", "audio/mp4": "m4a", "audio/x-ms-wma": "wma", "audio/amr": "amr",
            "audio/amr-wb": "amr", "audio/m4b": "m4b", "audio/x-m4b": "m4b",
            # Archives
            "application/zip": "zip", "application/x-rar-compressed": "rar",
            "application/x-7z-compressed": "7z", "application/x-tar": "tar",
            "application/gzip": "gz", "application/x-gzip": "gz",
            "application/x-bzip2": "bz2", "application/x-xz": "xz", "application/octet-stream": "iso",
            # Documents/Office/eBooks
            "application/pdf": "pdf", "application/msword": "doc",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
            "application/vnd.ms-excel": "xls",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
            "application/vnd.ms-powerpoint": "ppt",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
            "application/epub+zip": "epub", "application/rtf": "rtf", "text/plain": "txt", "text/csv": "csv",
            "application/vnd.oasis.opendocument.text": "odt",
            "application/vnd.oasis.opendocument.spreadsheet": "ods",
            "application/vnd.oasis.opendocument.presentation": "odp",
            # Additional eBooks
            "application/x-mobipocket-ebook": "mobi",
            "application/vnd.amazon.ebook": "azw3", "application/fb2+xml": "fb2",
            "application/x-lit": "lit",
            # Windows Metafile
            "application/x-msmetafile": "wmf", "image/wmf": "wmf", "image/x-msmetafile": "wmf",
            # Google file types
            "application/vnd.google-apps.document": "gdoc",
            "application/vnd.google-apps.spreadsheet": "gsheet",
            "application/vnd.google-apps.presentation": "gslide",
            "application/vnd.google-apps.drawing": "gdraw",
            "application/vnd.google-apps.form": "gform",
            "application/vnd.google-apps.fusiontable": "gtable"
        }
        return mime_to_ext.get(mime, "")
    except Exception as exc:
        log(f"Error detecting MIME for {filepath}: {exc}")
        return ""

# -------------------------------
# Metadata Extraction Methods
# -------------------------------
def get_date_stat(filepath):
    """Extracts creation date using os.stat()."""
    try:
        st = os.stat(filepath)
        timestamp = st.st_birthtime if hasattr(st, 'st_birthtime') else st.st_mtime
        return datetime.fromtimestamp(timestamp).strftime("%Y:%m:%d")
    except Exception as e:
        log(f"Error in get_date_stat for {filepath}: {e}")
        return ""

def get_date_exif(filepath):
    """Extracts creation date using ExifTool."""
    if not command_exists("exiftool"):
        return ""
    for tag in ["-CreateDate", "-MediaCreateDate", "-QuickTime:CreateDate", "-ASF:FileCreateDate"]:
        try:
            output = subprocess.check_output(["exiftool", "-s", "-s", "-s", tag, filepath],
                                             universal_newlines=True,
                                             stderr=subprocess.DEVNULL).strip()
            if output:
                return output
        except Exception:
            continue
    return ""

def get_date_tikara(filepath):
    """Extracts creation date using Tikara."""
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
        log(f"Tikara extraction failed for {filepath}: {e}")
    return ""

def get_date_mediainfo(filepath):
    """Extracts creation date using MediaInfo."""
    if not command_exists("mediainfo"):
        return ""
    try:
        output = subprocess.check_output(["mediainfo", "--Output=JSON", filepath],
                                         universal_newlines=True,
                                         stderr=subprocess.DEVNULL)
        data = json.loads(output)
        for track in data.get("media", {}).get("track", []):
            for key in ["Encoded_Date", "Tagged_Date"]:
                if key in track:
                    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", track[key])
                    if m:
                        return ":".join(m.groups())
    except Exception as e:
        log(f"Mediainfo extraction failed for {filepath}: {e}")
    return ""

def get_date_ebook(filepath):
    """Extracts creation date from EPUB files using EbookLib."""
    ext = Path(filepath).suffix.lower().lstrip(".")
    if ext != "epub" or not ebooklib_available:
        return ""
    try:
        book = epub.read_epub(filepath)
        dates = book.get_metadata('DC', 'date')
        if dates:
            date_str = dates[0][0]
            m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", date_str)
            if m:
                Y, M, D = m.groups()
                return f"{Y}:{M.zfill(2)}:{D.zfill(2)}"
    except Exception as e:
        log(f"EbookLib extraction failed for {filepath}: {e}")
    return ""

def get_date_from_filename(filepath):
    """Attempts to get a date from the filename."""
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

def get_date_filemodify(filepath):
    """Uses ExifTool to extract the FileModifyDate as a fallback."""
    if not command_exists("exiftool"):
        return ""
    try:
        output = subprocess.check_output(["exiftool", "-s", "-s", "-s", "-FileModifyDate", filepath],
                                         universal_newlines=True,
                                         stderr=subprocess.DEVNULL).strip()
        return output
    except Exception:
        return ""

def extract_date(filepath):
    """Attempts several methods to extract the file creation date."""
    date_val = get_date_stat(filepath)
    if not date_val:
        date_val = get_date_exif(filepath)
    if not date_val:
        date_val = get_date_tikara(filepath)
    if not date_val:
        date_val = get_date_mediainfo(filepath)
    if not date_val:
        date_val = get_date_ebook(filepath)
    if not date_val:
        date_val = get_date_from_filename(filepath)
    if not date_val:
        date_val = get_date_filemodify(filepath)
    return date_val

# -------------------------------
# Password Removal Functions
# -------------------------------
def remove_pdf_password(filepath, passwords):
    """
    Attempts to remove PDF password protection using PyPDF2.
    If decryption fails, logs a warning and continues processing.
    """
    if not pypdf2_available:
        log("PyPDF2 not available; skipping PDF decryption.")
        return True
    from PyPDF2 import PdfReader, PdfWriter
    try:
        reader = PdfReader(filepath)
        if not reader.is_encrypted:
            return True
    except Exception as e:
        log(f"Error reading PDF {filepath}: {e}")
        return True
    decrypted = False
    for pwd in passwords:
        try:
            result = reader.decrypt(pwd)
            if result or (hasattr(reader, "is_encrypted") and not reader.is_encrypted):
                decrypted = True
                log(f"Decrypted PDF {filepath} using password: {pwd}")
                break
        except Exception:
            continue
    if not decrypted:
        log(f"Warning: Failed to remove password from PDF {filepath}. Proceeding without decryption.")
        return True
    try:
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        temp_path = filepath + ".temp"
        with open(temp_path, "wb") as f_out:
            writer.write(f_out)
        os.replace(temp_path, filepath)
        log(f"Removed password from PDF {filepath}.")
        return True
    except Exception as e:
        log(f"Error writing decrypted PDF for {filepath}: {e}")
        if os.path.exists(temp_path):
            os.remove(temp_path)
        return True

def remove_office_password(filepath, passwords):
    """Attempts to remove password from Office files using msoffcrypto; logs warning if unsuccessful."""
    ext = Path(filepath).suffix.lower().lstrip(".")
    if ext not in {"docx", "xlsx", "pptx"} or not msoffcrypto_available:
        return True
    try:
        with open(filepath, "rb") as f:
            office_file = msoffcrypto.OfficeFile(f)
            if not office_file.is_encrypted():
                return True
    except Exception as e:
        log(f"Error opening Office file {filepath}: {e}")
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
                log(f"Decrypted Office file {filepath} using password: {pwd}")
                os.replace(temp_path, filepath)
                break
        except Exception:
            continue
    if not decrypted:
        log(f"Warning: Failed to remove password from Office file {filepath}. Proceeding without decryption.")
        return True
    return True

def remove_zip_password(filepath, passwords):
    """Attempts to remove password from ZIP files using pyzipper; logs warning if unsuccessful."""
    if not pyzipper_available:
        log("pyzipper not available; skipping ZIP decryption.")
        return True
    try:
        with pyzipper.AESZipFile(filepath) as zf:
            if not zf.needs_password():
                return True
    except Exception as e:
        log(f"Error reading ZIP file {filepath}: {e}")
        return True
    decrypted = False
    for pwd in passwords:
        try:
            with pyzipper.AESZipFile(filepath) as zf:
                zf.pwd = pwd.encode("utf-8")
                names = zf.namelist()
                if not names:
                    continue
                _ = zf.read(names[0])
                decrypted = True
                log(f"Decrypted ZIP file {filepath} using password: {pwd}")
        except Exception:
            continue
        if decrypted:
            break
    if not decrypted:
        log(f"Warning: Failed to remove password from ZIP file {filepath}. Proceeding without decryption.")
        return True
    try:
        temp_path = filepath + ".temp"
        with pyzipper.AESZipFile(filepath, "r") as zf_in:
            with pyzipper.AESZipFile(temp_path, "w", compression=pyzipper.ZIP_DEFLATED) as zf_out:
                for f in zf_in.namelist():
                    data = zf_in.read(f)
                    zf_out.writestr(f, data)
        os.replace(temp_path, filepath)
        log(f"Removed password from ZIP file {filepath}.")
        return True
    except Exception as e:
        log(f"Error removing ZIP password for {filepath}: {e}")
        if os.path.exists(temp_path):
            os.remove(temp_path)
        return True

def remove_file_password(filepath, passwords):
    """Determines file type and attempts to remove its password; always returns True."""
    ext = Path(filepath).suffix.lower().lstrip(".")
    if ext not in {"pdf", "docx", "xlsx", "pptx", "zip", "cbz", "cb7", "cbt"}:
        return True
    if ext == "pdf":
        return remove_pdf_password(filepath, passwords)
    elif ext in {"docx", "xlsx", "pptx"}:
        return remove_office_password(filepath, passwords)
    elif ext in {"zip", "cbz", "cb7", "cbt"}:
        return remove_zip_password(filepath, passwords)
    return True

# -------------------------------
# Duplicate Handling via MD5
# -------------------------------
def md5sum(filepath):
    """Computes and returns the MD5 checksum of the file."""
    hash_md5 = hashlib.md5()
    try:
        with open(filepath, "rb") as f:
            for chunk in iter(lambda: f.read(4096), b""):
                hash_md5.update(chunk)
    except Exception as e:
        log(f"Error computing MD5 for {filepath}: {e}")
    return hash_md5.hexdigest()

# -------------------------------
# File Processing: Copy/Move and Organize
# -------------------------------
# Global variable to hold the file action ("copy" or "move")
FILE_ACTION = "copy"  # Default. This value can be overwritten via command-line.

def process_file(filepath):
    """
    Processes a single file:
      1. Sanitizes its filename (removing extra whitespace, translating non-English to English).
      2. Checks if its extension is supported; if not, skips the file.
      3. Attempts to remove password protection (if applicable); logs warnings if it fails.
      4. Extracts the creation date via multiple methods.
      5. If date is valid, constructs a new filename with a creation date prefix (YYYYMMDD) to ensure uniqueness.
      6. Copies or moves the file (depending on configuration) to the destination directory.
      7. Prints a detailed, easy-to-follow status for each processing step.
    """
    log("------------------------------------------------------")
    log(f"Starting processing of file: {filepath}")
    
    filepath = update_filename_if_needed(filepath)
    log(f"Sanitized filename: {os.path.basename(filepath)}")
    
    current_ext = Path(filepath).suffix.lower().lstrip(".")
    if current_ext not in SUPPORTED_EXT:
        log(f"File type '{current_ext}' is not supported. Skipping file.")
        return
    log(f"File type '{current_ext}' is supported.")

    # Attempt password removal (if applicable)
    if current_ext in {"pdf", "docx", "xlsx", "pptx", "zip", "cbz", "cb7", "cbt"}:
        if not remove_file_password(filepath, PASSWORD_LIST):
            log(f"Warning: Could not remove password from {filepath}; processing file anyway.")
        else:
            log("Password removal succeeded (or was not necessary).")

    date_val = extract_date(filepath)
    if not date_val or date_val[:4] == "0000":
        log("No valid creation date found. Skipping file.")
        return
    log(f"Extracted creation date: {date_val}")

    # Create a date prefix in YYYYMMDD format
    date_prefix = date_val.replace(":", "")
    target_dir = os.path.join(DEST, current_ext, date_val[:4], date_val[5:7])
    os.makedirs(target_dir, exist_ok=True)
    
    base = os.path.basename(filepath)
    new_base = f"{date_prefix}_{base}"
    
    # Ensure the filename is unique by appending a counter if necessary.
    target_file = os.path.join(target_dir, new_base)
    counter = 1
    while os.path.exists(target_file):
        filename_no_ext, extension = os.path.splitext(new_base)
        target_file = os.path.join(target_dir, f"{filename_no_ext}_{counter}{extension}")
        counter += 1
    log(f"Final destination filename: {target_file}")

    # Perform the file action: copy or move (based on FILE_ACTION setting)
    try:
        if FILE_ACTION == "copy":
            shutil.copy2(filepath, target_file)
            log(f"Copied file to {target_file}")
        else:
            shutil.move(filepath, target_file)
            log(f"Moved file to {target_file}")
    except Exception as e:
        log(f"Error processing file {filepath} to {target_file}: {e}")

# -------------------------------
# File Gathering Function
# -------------------------------
def gather_files(root_dir):
    """
    Recursively gathers file paths from the specified root directory using os.scandir().
    Returns a list of file paths.
    """
    file_list = []
    def recursive_scan(dir_path):
        try:
            with os.scandir(dir_path) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        recursive_scan(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        file_list.append(entry.path)
        except Exception as e:
            log(f"Error scanning directory {dir_path}: {e}")
    recursive_scan(root_dir)
    return file_list

# -------------------------------
# Main Execution Function
# -------------------------------
def main():
    """
    Main function:
      - Uses argparse to allow the user to specify the destination path (--dest) and
        the file action (--action, copy or move).
      - Gathers files from the current working directory (excluding the destination).
      - Processes files concurrently using ThreadPoolExecutor with 16 workers.
      - Prints detailed status messages for each file processed.
    """
    global DEST, FILE_ACTION, LOGFILE
    
    parser = argparse.ArgumentParser(description="Enhanced Cross-Platform File Organizer")
    parser.add_argument("--dest", type=str, default=DEFAULT_DEST,
                        help="Destination directory for organized files. Default: " + DEFAULT_DEST)
    parser.add_argument("--action", type=str, choices=["copy", "move"], default=DEFAULT_ACTION,
                        help="Action to perform on files: 'copy' to copy (default) or 'move' to move them.")
    args = parser.parse_args()

    # Update global settings based on command-line arguments.
    DEST = args.dest
    FILE_ACTION = args.action
    LOGFILE = os.path.join(DEST, "exif_move_log.txt")

    # Ensure destination directory exists.
    if not os.path.exists(DEST):
        os.makedirs(DEST)
    with open(LOGFILE, "w", encoding="utf-8") as f:
        f.write("=== Starting File Organization ===\n")
    
    start_dir = os.getcwd()
    log(f"Working directory: {start_dir}")
    log(f"Destination directory: {DEST}")
    log(f"File action: {FILE_ACTION}")

    # Gather all files from the working directory (excluding the destination folder)
    all_files = gather_files(start_dir)
    files_to_process = [f for f in all_files if not os.path.abspath(f).startswith(os.path.abspath(DEST))]
    log(f"Total files to process: {len(files_to_process)}\n")
    
    # Process files concurrently (16 threads)
    with ThreadPoolExecutor(max_workers=16) as executor:
        futures = [executor.submit(process_file, filepath) for filepath in files_to_process]
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as e:
                log(f"Error processing a file: {e}")
    
    log("File Organization Complete.")

if __name__ == '__main__':
    main()
