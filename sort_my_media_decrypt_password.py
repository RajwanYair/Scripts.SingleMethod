#!/usr/bin/env python3
"""
Organize Files by Creation Date (with PDF decryption)

This script organizes a very wide range of file types into directories by their
creation date. Supported file types include:

  • Images: jpg, jpeg, png, tiff, tif, bmp, gif, heic, cr2, nef, arw, dng, svg, ai, hdr
  • Videos: mp4, mov, avi, mkv, wmv, flv, webm, asf, mxf, mts, rm, swf
  • Audio: mp3, ogg, wav, flac, aac, m4a, wma, alac, voc, au
  • Archives (including Comics): zip, rar, 7z, tar, gz, bz2, xz, iso, cbr, cbz, cb7, cbt
  • Documents / Office: doc, docx, pdf, ppt, pptx, xls, xlsx, odt, ods, odp, epub, rtf, txt, csv
  • eBooks: epub, mobi, azw3, fb2, lit

Metadata extraction uses several methods (in order):  
 1. File system timestamp via os.stat()  
 2. ExifTool (if installed) querying tags like CreateDate, MediaCreateDate, QuickTime:CreateDate, ASF:FileCreateDate  
 3. Tikara (a modern Tika wrapper; if installed)  
 4. MediaInfo (if installed)  
 5. EbookLib (for EPUB metadata)  
 6. Parsing the filename  
 7. ExifTool’s FileModifyDate as a final fallback

Files with an extracted year of "0000" are skipped.
Files are moved to:
 DEST/file-ext/YYYY/MM/
If a file with the same name exists, its size and MD5 checksum are compared;
if duplicates differ, a counter is appended to the filename.

Additionally, if a PDF file is encrypted, the script will try user‑supplied PDF passwords
to decrypt it and create an unencrypted copy (which then is processed further).

Performance improvements include fast file scanning with os.scandir() and
concurrent processing with ThreadPoolExecutor (16 threads).

This script is cross‑platform (Windows 11 and Linux Ubuntu) if the required utilities and libraries are installed.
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
# Check for Python Library Availability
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

# -------------------------------
# User Supplied PDF Passwords
# -------------------------------
# Set a list of potential passwords to try for encrypted PDFs.
# The user should update this list with known passwords.
PDF_PASSWORDS = ["password1", "password2", "password3"]

# -------------------------------
# Configuration Variables
# -------------------------------
# Change DEST to your desired destination folder.
DEST = "/mnt/t/newPictures"  # On Windows, use an appropriate path (e.g., "C:\\NewPictures")
LOGFILE = os.path.join(DEST, "exif_move_log.txt")

# Supported file extensions (lowercased, no dot)
SUPPORTED_EXT = {
    # Images
    "jpg", "jpeg", "png", "tiff", "tif", "bmp", "gif", "heic", "cr2", "nef", "arw", "dng", "svg", "ai", "hdr",
    # Videos
    "mp4", "mov", "avi", "mkv", "wmv", "flv", "webm", "asf", "mxf", "mts", "rm", "swf",
    # Audio
    "mp3", "ogg", "wav", "flac", "aac", "m4a", "wma", "alac", "voc", "au",
    # Archives & Comics
    "zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso", "cbr", "cbz", "cb7", "cbt",
    # Documents / Office & eBooks
    "doc", "docx", "pdf", "ppt", "pptx", "xls", "xlsx", "odt", "ods", "odp", "epub", "rtf", "txt", "csv",
    # eBooks (if not already included)
    "mobi", "azw3", "fb2", "lit"
}

# -------------------------------
# Logging Function
# -------------------------------
def log(message):
    """Print and append a log message."""
    print(message)
    try:
        with open(LOGFILE, "a", encoding="utf-8") as f:
            f.write(message + "\n")
    except Exception as e:
        print("Logging error:", e)

# -------------------------------
# MIME Type Detection using python-magic
# -------------------------------
def detect_media_type(filepath):
    """Use python-magic to detect MIME type and map to an extension."""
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
            # Videos
            "video/mp4": "mp4",
            "video/quicktime": "mov",
            "video/x-msvideo": "avi",
            "video/x-matroska": "mkv",
            "video/webm": "webm",
            "video/x-ms-wmv": "wmv",
            "video/x-ms-asf": "asf",
            "video/mxf": "mxf",
            # Audio
            "audio/mpeg": "mp3",
            "audio/ogg": "ogg",
            "audio/x-wav": "wav",
            "audio/flac": "flac",
            "audio/aac": "aac",
            "audio/mp4": "m4a",
            "audio/x-ms-wma": "wma",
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
            # Documents / Office / eBooks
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
            "application/x-lit": "lit"
        }
        return mime_to_ext.get(mime, "")
    except Exception as exc:
        log(f"Error detecting MIME for {filepath}: {exc}")
        return ""

# -------------------------------
# Metadata Extraction Functions
# -------------------------------
def get_date_stat(filepath):
    """Return file system date as 'YYYY:MM:DD' from os.stat()."""
    try:
        st = os.stat(filepath)
        timestamp = st.st_birthtime if hasattr(st, 'st_birthtime') else st.st_mtime
        return datetime.fromtimestamp(timestamp).strftime("%Y:%m:%d")
    except Exception as e:
        log(f"Error in get_date_stat for {filepath}: {e}")
        return ""

def get_date_exif(filepath):
    """
    Call ExifTool (if available) to extract metadata date from tags.
    Check: CreateDate, MediaCreateDate, QuickTime:CreateDate, ASF:FileCreateDate.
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
    Use Tikara (if available) to extract metadata.
    Returns the creation date if found in keys like "Creation-Date", "meta:creation_date", "dcterms:created".
    """
    if not tikara_available:
        return ""
    try:
        t = tikara.Tika()  # Ensure Java is installed
        result = t.parse(filepath)
        metadata = result.get("metadata", {})
        for key in ["Creation-Date", "meta:creation_date", "dcterms:created"]:
            if key in metadata:
                return metadata[key]
    except Exception as e:
        log(f"Tikara failed for {filepath}: {e}")
    return ""

def get_date_mediainfo(filepath):
    """
    Use MediaInfo (if installed) to extract metadata in JSON.
    Looks for keys like "Encoded_Date" or "Tagged_Date".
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
        tracks = data.get("media", {}).get("track", [])
        for track in tracks:
            for key in ["Encoded_Date", "Tagged_Date"]:
                if key in track:
                    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", track[key])
                    if m:
                        Y, M, D = m.groups()
                        return f"{Y}:{M}:{D}"
    except Exception as e:
        log(f"Mediainfo extraction failed for {filepath}: {e}")
    return ""

def get_date_ebook(filepath):
    """
    For EPUB files (if EbookLib is available), extract the creation date from metadata.
    Returns a date string 'YYYY:MM:DD' if found.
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
    """Attempt to parse a date from the filename and return 'YYYY:MM:DD'."""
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
    """Use ExifTool to extract FileModifyDate (fallback)."""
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
    Attempts methods in order to extract the creation date:
      os.stat, ExifTool, Tikara, MediaInfo, EbookLib (for EPUB), filename parsing, then FileModifyDate.
    Returns a date string 'YYYY:MM:DD' or an empty string.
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
# PDF Decryption Function
# -------------------------------
def remove_pdf_password(filepath, passwords):
    """
    If a PDF file is encrypted, this function attempts to open it using the given passwords.
    If one password works, it writes a new PDF without encryption (overwriting the original).
    Returns True if the file was decrypted successfully; otherwise, False.
    """
    if not pypdf2_available:
        log("PyPDF2 is not available, cannot remove PDF password.")
        return False
    try:
        from PyPDF2 import PdfReader, PdfWriter
    except Exception as e:
        log(f"Error importing PyPDF2: {e}")
        return False

    try:
        reader = PdfReader(filepath)
        if not reader.is_encrypted:
            return True  # Not encrypted; nothing to do.
    except Exception as e:
        log(f"Error reading PDF {filepath}: {e}")
        return False

    decrypted = False
    for pwd in passwords:
        try:
            result = reader.decrypt(pwd)
            # Some versions return an integer (0 if failed, 1 if succeeded)
            if result or reader.is_encrypted is False:
                decrypted = True
                log(f"Decrypted {filepath} using password: {pwd}")
                break
        except Exception as e:
            continue
    if not decrypted:
        log(f"Failed to decrypt {filepath} with provided passwords.")
        return False

    # Write a new unencrypted PDF.
    try:
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        temp_path = filepath + ".temp"
        with open(temp_path, "wb") as f_out:
            writer.write(f_out)
        # Replace the original file.
        os.replace(temp_path, filepath)
        log(f"Removed password protection from {filepath}.")
        return True
    except Exception as e:
        log(f"Error writing decrypted PDF for {filepath}: {e}")
        if os.path.exists(temp_path):
            os.remove(temp_path)
        return False

# -------------------------------
# Duplicate Handling (MD5)
# -------------------------------
def md5sum(filepath):
    """Compute and return the MD5 checksum for a file."""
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
    Processes one file as follows:
      1. Check if file extension is supported; if not, try MIME detection to update.
      2. For PDFs: if encrypted, attempt decryption using PDF_PASSWORDS.
      3. Extract the file creation date using multiple methods.
      4. If the year is "0000" or no date was found, skip the file.
      5. Move the file to DEST/file-ext/YYYY/MM/ (file-ext is from the lowercased extension).
      6. Handle duplicates by comparing sizes and MD5 checksums; append a counter if needed.
    """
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

    # If PDF, try to remove encryption.
    if current_ext == "pdf":
        try:
            from PyPDF2 import PdfReader
            reader = PdfReader(filepath)
            if reader.is_encrypted:
                success = remove_pdf_password(filepath, PDF_PASSWORDS)
                if not success:
                    log(f"Skipping encrypted PDF {filepath}")
                    return
        except Exception as e:
            log(f"Error processing PDF encryption for {filepath}: {e}")
            return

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
            if os.path.getsize(filepath) != os.path.getsize(target_file):
                same = False
            else:
                same = (md5sum(filepath) == md5sum(target_file))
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
# Gather Files Efficiently using os.scandir()
# -------------------------------
def gather_files(root_dir):
    """Recursively gather file paths from root_dir using os.scandir()."""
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
# Main Function
# -------------------------------
def main():
    """Sets up destination, gathers files (excluding DEST), and processes them concurrently."""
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
                log(f"Error in processing: {e}")

    log("File Organization Complete.")
    # Optionally remove empty directories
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
