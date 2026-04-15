#!/usr/bin/env python3
"""
Organize Files by Creation Date with Password Removal, Filename Sanitization,
and Expanded File Type Support

This script organizes an extensive range of file types (images, videos, audio,
archives—including comics—Office/document files, and eBooks) into a destination
directory based on the creation date. Files are moved into:
    DEST/file-ext/YYYY/MM/
where “file-ext” is the lowercased and sanitized file extension.

Features include:
  • Multiple metadata extraction methods (os.stat, ExifTool, Tikara, MediaInfo,
    EbookLib for EPUB, filename parsing, and an ExifTool FileModifyDate fallback) for date detection.
  • Files with no date or with the year "0000" are skipped.
  • Filenames are sanitized by replacing any non-standard characters (e.g., "@", ":", spaces, etc.) with underscores,
    then collapsing multiple underscores into one, and removing a leading underscore if present.
  • Supports password removal for protected files (PDFs via PyPDF2, Office files via msoffcrypto-tool,
    and ZIP-based archives via pyzipper) using a supplied password list. If removal fails, a warning is logged but processing continues.
  • Handles duplicates by comparing file sizes and MD5 checksums; if different, a counter is appended.
  • Uses os.scandir() for efficient file discovery and ThreadPoolExecutor for concurrent processing (16 threads).
  • Cross-platform support (Windows 11 and Linux Ubuntu) is provided if the required external utilities
    (ExifTool, FFmpeg, MediaInfo) and Python libraries (python‑magic or python‑magic‑bin, mutagen,
    PyPDF2, tikara, EbookLib, msoffcrypto-tool, pyzipper) are installed.
  
New in this version:
  • Added support for the M4B audio file format.
  • Expanded support for Google file types (gdoc, gsheet, gslide, gdraw, gform, gtable).
  • In the filename sanitization, if the resulting filename starts with "_" the underscore is omitted,
    and any occurrence of double underscores is replaced with a single underscore.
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

# -------------------------------
# External Command Checker
# -------------------------------
from shutil import which
def command_exists(cmd):
    return which(cmd) is not None

# -------------------------------
# Check Python Library Availability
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

# -------------------------------
# User Supplied Passwords List
# -------------------------------
# List of passwords to try for any protected file.
PASSWORD_LIST = ["@Manhwa_Arena", "\@Manhwa_Arena"]

# File types that will have decryption attempted.
PASSWORD_PROTECTED_EXT = {"pdf", "docx", "xlsx", "pptx", "zip", "cbz", "cb7", "cbt"}

# -------------------------------
# Configuration Variables
# -------------------------------
DEST = "/mnt/t/ReadEra.final"  # Change as needed (e.g., "C:\\NewPictures" on Windows)
LOGFILE = os.path.join(DEST, "exif_move_log.txt")

# Supported file extensions (all lowercase, no dot)
SUPPORTED_EXT = {
    # Images (including RAF)
    "jpg", "jpeg", "png", "tiff", "tif", "bmp", "gif", "heic", "cr2", "nef", "arw", "dng",
    "svg", "ai", "hdr", "raf",
    # Videos (including mod, 3gp, and m4v)
    "mp4", "mov", "avi", "mkv", "wmv", "flv", "webm", "asf", "mxf", "mts", "rm", "swf", "mod", "3gp", "m4v",
    # Audio (including AMR, and now M4B)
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
# Filename Sanitization Functions
# -------------------------------
def clean_filename(filename):
    """
    Replaces any character that is not alphanumeric, a period, underscore, or hyphen with an underscore.
    Then collapses multiple underscores into a single underscore and removes any leading underscores.
    """
    sanitized = re.sub(r'[^\w\.-]', '_', filename)
    # Collapse multiple underscores into one.
    sanitized = re.sub(r'_+', '_', sanitized)
    # Remove leading underscores.
    sanitized = sanitized.lstrip('_')
    return sanitized

def update_filename_if_needed(filepath):
    """
    Checks if the base filename contains non-standard characters. If it does,
    renames the file using the sanitized filename. Returns the new filepath.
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
    Uses python-magic to detect the file's MIME type and maps it to the proper extension.
    Returns the detected extension (without the dot) if recognized; otherwise, returns an empty string.
    """
    if not magic_available:
        return ""
    try:
        mime = magic.from_file(filepath, mime=True)
        mime_to_ext = {
            # Images
            "image/jpeg": "jpg",
            "image/png": "png",
            "image/gif": "gif",
            "image/bmp": "bmp",
            "image/tiff": "tiff",
            "image/webp": "webp",
            "image/svg+xml": "svg",
            "application/postscript": "ai",
            "image/x-raw": "raf",
            # Videos
            "video/mp4": "mp4",
            "video/quicktime": "mov",
            "video/x-msvideo": "avi",
            "video/x-matroska": "mkv",
            "video/webm": "webm",
            "video/x-ms-wmv": "wmv",
            "video/x-ms-asf": "asf",
            "video/mxf": "mxf",
            "video/3gpp": "3gp",
            "video/3gpp2": "3gp",
            "video/x-m4v": "m4v",
            # Audio
            "audio/mpeg": "mp3",
            "audio/ogg": "ogg",
            "audio/x-wav": "wav",
            "audio/flac": "flac",
            "audio/aac": "aac",
            "audio/mp4": "m4a",
            "audio/x-ms-wma": "wma",
            "audio/amr": "amr",
            "audio/amr-wb": "amr",
            "audio/m4b": "m4b",
            "audio/x-m4b": "m4b",
            # Archives
            "application/zip": "zip",
            "application/x-rar-compressed": "rar",
            "application/x-7z-compressed": "7z",
            "application/x-tar": "tar",
            "application/gzip": "gz",
            "application/x-gzip": "gz",
            "application/x-bzip2": "bz2",
            "application/x-xz": "xz",
            "application/octet-stream": "iso",
            # Documents/Office/eBooks
            "application/pdf": "pdf",
            "application/msword": "doc",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
            "application/vnd.ms-excel": "xls",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
            "application/vnd.ms-powerpoint": "ppt",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
            "application/epub+zip": "epub",
            "application/rtf": "rtf",
            "text/plain": "txt",
            "text/csv": "csv",
            "application/vnd.oasis.opendocument.text": "odt",
            "application/vnd.oasis.opendocument.spreadsheet": "ods",
            "application/vnd.oasis.opendocument.presentation": "odp",
            # Additional eBooks
            "application/x-mobipocket-ebook": "mobi",
            "application/vnd.amazon.ebook": "azw3",
            "application/fb2+xml": "fb2",
            "application/x-lit": "lit",
            # Windows Metafile
            "application/x-msmetafile": "wmf",
            "image/wmf": "wmf",
            "image/x-msmetafile": "wmf",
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
# Metadata Extraction Functions
# -------------------------------
def get_date_stat(filepath):
    """Extracts the creation date via os.stat() and returns 'YYYY:MM:DD'."""
    try:
        st = os.stat(filepath)
        timestamp = st.st_birthtime if hasattr(st, 'st_birthtime') else st.st_mtime
        return datetime.fromtimestamp(timestamp).strftime("%Y:%m:%d")
    except Exception as e:
        log(f"Error in get_date_stat for {filepath}: {e}")
        return ""

def get_date_exif(filepath):
    """
    Uses ExifTool (if available) to extract the creation date from metadata.
    Checks tags: CreateDate, MediaCreateDate, QuickTime:CreateDate, ASF:FileCreateDate.
    """
    if not command_exists("exiftool"):
        return ""
    for tag in ["-CreateDate", "-MediaCreateDate", "-QuickTime:CreateDate", "-ASF:FileCreateDate"]:
        try:
            output = subprocess.check_output(
                ["exiftool", "-s", "-s", "-s", tag, filepath],
                universal_newlines=True,
                stderr=subprocess.DEVNULL
            ).strip()
            if output:
                return output
        except Exception:
            continue
    return ""

def get_date_tikara(filepath):
    """
    Uses Tikara (if available) to extract metadata.
    Looks for keys: "Creation-Date", "meta:creation_date", "dcterms:created".
    """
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
    """
    Uses MediaInfo (if installed) with JSON output to extract a creation date.
    Checks keys such as "Encoded_Date" or "Tagged_Date".
    """
    if not command_exists("mediainfo"):
        return ""
    try:
        output = subprocess.check_output(
            ["mediainfo", "--Output=JSON", filepath],
            universal_newlines=True,
            stderr=subprocess.DEVNULL
        )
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
    """
    For EPUB files (if EbookLib is available), extracts the creation date from metadata.
    Returns a date string in "YYYY:MM:DD" if found.
    """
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
    """
    Attempts to parse a date from the filename in the format 'YYYY:MM:DD'.
    Returns the date as a string if found, otherwise an empty string.
    """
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
    """
    Uses ExifTool (if available) to extract the FileModifyDate as a fallback.
    """
    if not command_exists("exiftool"):
        return ""
    try:
        output = subprocess.check_output(
            ["exiftool", "-s", "-s", "-s", "-FileModifyDate", filepath],
            universal_newlines=True,
            stderr=subprocess.DEVNULL
        ).strip()
        return output
    except Exception:
        return ""

def extract_date(filepath):
    """
    Attempts multiple methods (in order) to extract the creation date:
      os.stat -> ExifTool -> Tikara -> MediaInfo -> EbookLib (for EPUB) ->
      filename parsing -> ExifTool FileModifyDate.
    Returns a string in 'YYYY:MM:DD' or an empty string.
    """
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
    Attempts to remove password protection from an encrypted PDF using PyPDF2.
    Writes an unencrypted copy (replacing the original). Returns True if successful
    (or if not encrypted); if removal fails, logs a warning but still continues.
    """
    if not pypdf2_available:
        log("PyPDF2 not available; cannot remove PDF password.")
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
    """
    Attempts to remove password protection from Office Open XML files (docx, xlsx, pptx)
    using msoffcrypto-tool. Writes an unencrypted copy (replacing the original).
    If decryption fails, logs a warning and proceeds.
    """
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
    """
    Attempts to remove password protection from ZIP-based files using pyzipper.
    Reads all files using one of the provided passwords and rewrites the archive without encryption.
    If decryption fails, logs a warning and proceeds.
    """
    if not pyzipper_available:
        log("pyzipper not available; cannot remove ZIP password.")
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
    """
    Determines the file's extension and, if it is among the password-protected types,
    attempts to remove the password using the appropriate method.
    Regardless of success, if removal fails, processing continues.
    """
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

# -------------------------------
# Duplicate Handling via MD5
# -------------------------------
def md5sum(filepath):
    """Computes and returns the MD5 checksum for the file."""
    hash_md5 = hashlib.md5()
    try:
        with open(filepath, "rb") as f:
            for chunk in iter(lambda: f.read(4096), b""):
                hash_md5.update(chunk)
    except Exception as e:
        log(f"Error computing MD5 for {filepath}: {e}")
    return hash_md5.hexdigest()

# -------------------------------
# Process a Single File
# -------------------------------
def process_file(filepath):
    """
    Processes a single file by:
      1. Sanitizing the filename.
      2. Checking if its extension is supported; if not, attempting MIME detection to update.
      3. Attempting to remove password protection (if applicable). If removal fails,
         a warning is logged but processing continues.
      4. Extracting the creation date using multiple methods.
      5. Skipping the file if no valid date is found or if the year is "0000".
      6. Moving the file to DEST/file-ext/YYYY/MM/ based on its sanitized extension.
      7. Handling duplicates by comparing size and MD5; appending a counter if needed.
    """
    filepath = update_filename_if_needed(filepath)
    current_ext = Path(filepath).suffix.lower().lstrip(".")
    if current_ext not in SUPPORTED_EXT:
        detected_ext = detect_media_type(filepath)
        if detected_ext:
            new_filepath = os.path.splitext(filepath)[0] + "." + detected_ext
            log(f"Updating extension for {filepath} to {new_filepath} via MIME detection.")
            try:
                os.rename(filepath, new_filepath)
            except Exception as e:
                log(f"Error renaming file {filepath}: {e}")
                return
            filepath = new_filepath
            current_ext = detected_ext
        else:
            log(f"Skipping unsupported file: {filepath}")
            return

    # Attempt password removal; if it fails, log a warning but continue processing.
    if current_ext in PASSWORD_PROTECTED_EXT:
        if not remove_file_password(filepath, PASSWORD_LIST):
            log(f"Warning: Could not remove password from {filepath}; processing file anyway.")

    log(f"Processing supported file: {filepath}")
    date_val = extract_date(filepath)
    if not date_val:
        log(f"Could not determine date for {filepath}. Skipping.")
        return
    if date_val[0:4] == "0000":
        log(f"Invalid year '0000' for {filepath}. Skipping.")
        return

    year = date_val[0:4]
    month = date_val[5:7]
    target_dir = os.path.join(DEST, current_ext, year, month)
    os.makedirs(target_dir, exist_ok=True)
    base = os.path.basename(filepath)
    target_file = os.path.join(target_dir, base)

    if not os.path.exists(target_file):
        log(f"Moving {filepath} -> {target_file}")
        try:
            shutil.move(filepath, target_file)
        except Exception as e:
            log(f"Error moving {filepath}: {e}")
    else:
        try:
            same = (os.path.getsize(filepath) == os.path.getsize(target_file) and
                    md5sum(filepath) == md5sum(target_file))
        except Exception as e:
            log(f"Error comparing {filepath} and {target_file}: {e}")
            same = False

        if same:
            log(f"Identical duplicate found for {filepath}. Skipping.")
        else:
            counter = 1
            filename_no_ext, extension = os.path.splitext(base)
            new_target_file = os.path.join(target_dir, f"{filename_no_ext}_{counter}{extension}")
            while os.path.exists(new_target_file):
                counter += 1
                new_target_file = os.path.join(target_dir, f"{filename_no_ext}_{counter}{extension}")
            log(f"Name collision. Moving {filepath} -> {new_target_file}")
            try:
                shutil.move(filepath, new_target_file)
            except Exception as e:
                log(f"Error moving duplicate {filepath}: {e}")

# -------------------------------
# Gather Files Using os.scandir()
# -------------------------------
def gather_files(root_dir):
    """
    Recursively gathers file paths from root_dir using os.scandir().
    Returns a list of all file paths.
    """
    file_list = []
    def recursive_scan(dir_path):
        try:
            with os.scandir(dir_path) as it:
                for entry in it:
                    if entry.is_dir(follow_symlinks=False):
                        recursive_scan(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        file_list.append(entry.path)
        except Exception as e:
            log(f"Error scanning directory {dir_path}: {e}")
    recursive_scan(root_dir)
    return file_list

# -------------------------------
# Logging Function
# -------------------------------
def log(message):
    """Prints and appends a message to the log file."""
    print(message)
    try:
        with open(LOGFILE, "a", encoding="utf-8") as f:
            f.write(message + "\n")
    except Exception as err:
        print("Logging error:", err)

# -------------------------------
# Main Function
# -------------------------------
def main():
    """
    Main entry point:
      - Ensures DEST exists and initializes the log file.
      - Gathers file paths (excluding those in DEST).
      - Processes files concurrently using ThreadPoolExecutor (16 threads).
      - Optionally cleans up empty directories after processing.
    """
    if not os.path.exists(DEST):
        os.makedirs(DEST)
    with open(LOGFILE, "w", encoding="utf-8") as f:
        f.write("=== Starting File Organization ===\n")
    start_dir = os.getcwd()
    log(f"Working directory: {start_dir}")
    log(f"Destination: {DEST}")

    all_files = gather_files(start_dir)
    files_to_process = [f for f in all_files if not os.path.abspath(f).startswith(os.path.abspath(DEST))]
    log(f"Total files to process: {len(files_to_process)}")

    with ThreadPoolExecutor(max_workers=16) as executor:
        futures = [executor.submit(process_file, filepath) for filepath in files_to_process]
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as e:
                log(f"Error processing a file: {e}")

    log("File Organization Complete.")
    # Optional: Remove empty directories.
    for root, dirs, _ in os.walk(start_dir, topdown=False):
        for d in dirs:
            full_d = os.path.join(root, d)
            try:
                if not os.listdir(full_d):
                    os.rmdir(full_d)
                    log(f"Removed empty directory: {full_d}")
            except Exception:
                continue
    log("All operations finished.")

if __name__ == '__main__':
    main()
