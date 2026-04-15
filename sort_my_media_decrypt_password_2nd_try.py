#!/usr/bin/env python3
"""
Organize Files by Creation Date with Password Removal

This script organizes an extremely wide range of media, office/document, archive (including comic),
and eBook files into directories based on their creation date. Supported file formats include:

  • Images: jpg, jpeg, png, tiff, tif, bmp, gif, heic, cr2, nef, arw, dng, svg, ai, hdr, etc.
  • Videos: mp4, mov, avi, mkv, wmv, flv, webm, asf, mxf, mts, rm, swf, mod, 3gp, etc.
  • Audio: mp3, ogg, wav, flac, aac, m4a, wma, alac, voc, au, etc.
  • Archives & Comics: zip, rar, 7z, tar, gz, bz2, xz, iso, cbr, cbz, cb7, cbt, etc.
  • Documents/Office: doc, docx, pdf, ppt, pptx, xls, xlsx, odt, ods, odp, epub, rtf, txt, csv, etc.
  • eBooks: epub, mobi, azw3, fb2, lit, etc.

Metadata is extracted using a layered approach (os.stat, ExifTool, Tikara, MediaInfo, EbookLib, filename parsing, and ExifTool FileModifyDate as a fallback).

Files with an extracted year of "0000" (or with no date info) are skipped. Files are moved to:
    DEST/file-ext/YYYY/MM/
where “file-ext” is the lower-cased file extension.

Duplicate files (by file name) are compared by size and MD5 checksums. Non-identical duplicates are renamed with an appended counter.

In addition, if a file is encrypted (for example, a PDF, an Office Open XML file [docx, xlsx, pptx], or an encrypted ZIP or comic archive), the script attempts to remove the password using user–supplied passwords (set in the PDF_PASSWORDS variable). For PDFs the script uses PyPDF2; for Office files it uses msoffcrypto-tool; for ZIP–based files it uses pyzipper.

Performance enhancements include fast file scanning using os.scandir() and concurrent processing with ThreadPoolExecutor (16 threads).

This script is cross-platform (Windows 11 and Ubuntu Linux) provided that the appropriate external utilities and Python libraries (msoffcrypto-tool, pyzipper, etc.) are installed.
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

# For Office file decryption:
try:
    import msoffcrypto
    msoffcrypto_available = True
except ImportError:
    msoffcrypto_available = False

# For ZIP decryption:
try:
    import pyzipper
    pyzipper_available = True
except ImportError:
    pyzipper_available = False

# -------------------------------
# User Supplied Passwords List
# -------------------------------
# Provide a list of passwords to try for encrypted files.
PDF_PASSWORDS = ["@Manhwa_Arena", "password"]

# Extensions that we will attempt to remove encryption from.
# (This list applies to PDFs, Office Open XML files, and encrypted ZIP archives / comics.)
PASSWORD_PROTECTED_EXT = {"pdf", "docx", "xlsx", "pptx", "zip", "cbz", "cb7", "cbt"}

# -------------------------------
# Configuration Variables
# -------------------------------
DEST = "/mnt/t/newPictures"  # Change as needed (e.g., "C:\\NewPictures" on Windows)
LOGFILE = os.path.join(DEST, "exif_move_log.txt")

# Supported file extensions (all in lower-case, no dot)
SUPPORTED_EXT = {
    # Images
    "jpg", "jpeg", "png", "tiff", "tif", "bmp", "gif", "heic", "cr2", "nef", "arw", "dng", "svg", "ai", "hdr",
    # Videos
    "mp4", "mov", "avi", "mkv", "wmv", "flv", "webm", "asf", "mxf", "mts", "rm", "swf", "mod", "MOD", "3gp", 
    # Audio
    "mp3", "ogg", "wav", "flac", "aac", "m4a", "wma", "alac", "voc", "au",
    # Archives & Comics
    "zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso", "cbr", "cbz", "cb7", "cbt",
    # Documents/Office & eBooks
    "doc", "docx", "pdf", "ppt", "pptx", "xls", "xlsx", "odt", "ods", "odp", "epub", "rtf", "txt", "csv",
    # eBooks (if not already)
    "mobi", "azw3", "fb2", "lit"
}

# -------------------------------
# Logging Function
# -------------------------------
def log(message):
    """Logs a message by printing it and appending it to LOGFILE."""
    print(message)
    try:
        with open(LOGFILE, "a", encoding="utf-8") as f:
            f.write(message + "\n")
    except Exception as e:
        print("Logging error:", e)

# -------------------------------
# MIME Type Detection (python-magic)
# -------------------------------
def detect_media_type(filepath):
    """Use python-magic to map detected MIME type to file extension."""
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
    """Extract creation date from file system (os.stat), return 'YYYY:MM:DD'."""
    try:
        st = os.stat(filepath)
        timestamp = st.st_birthtime if hasattr(st, 'st_birthtime') else st.st_mtime
        return datetime.fromtimestamp(timestamp).strftime("%Y:%m:%d")
    except Exception as e:
        log(f"Error in get_date_stat for {filepath}: {e}")
        return ""

def get_date_exif(filepath):
    """
    Uses ExifTool (if available) to extract creation date metadata.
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
    Uses Tikara (if available) as a modern replacement for Apache Tika.
    Extracts creation date from keys like "Creation-Date", "meta:creation_date", "dcterms:created".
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
    Uses MediaInfo (if available) via its JSON output to extract date.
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
    Returns date as 'YYYY:MM:DD' if found.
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
    """Parses the filename for a date pattern ('YYYY:MM:DD') and returns it if found."""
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
    """Uses ExifTool to extract FileModifyDate as a last resort."""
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
    Attempts methods (in order) to extract a creation date:
    os.stat -> ExifTool -> Tikara -> MediaInfo -> EbookLib (for EPUB) -> filename parsing -> ExifTool FileModifyDate.
    Returns a string 'YYYY:MM:DD' or an empty string.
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
    If successful, overwrites the file with an unencrypted copy.
    Returns True on success or if file is not encrypted, else False.
    """
    if not pypdf2_available:
        log("PyPDF2 is not available; cannot remove PDF password.")
        return False
    from PyPDF2 import PdfReader, PdfWriter
    try:
        reader = PdfReader(filepath)
        if not reader.is_encrypted:
            return True
    except Exception as e:
        log(f"Error reading PDF {filepath}: {e}")
        return False

    decrypted = False
    for pwd in passwords:
        try:
            result = reader.decrypt(pwd)
            if result or not reader.is_encrypted:
                decrypted = True
                log(f"Decrypted PDF {filepath} with password: {pwd}")
                break
        except Exception:
            continue
    if not decrypted:
        log(f"Failed to decrypt PDF {filepath} using provided passwords.")
        return False

    try:
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        temp_path = filepath + ".temp"
        with open(temp_path, "wb") as f_out:
            writer.write(f_out)
        os.replace(temp_path, filepath)
        log(f"Removed password protection from PDF {filepath}.")
        return True
    except Exception as e:
        log(f"Error writing decrypted PDF for {filepath}: {e}")
        if os.path.exists(temp_path):
            os.remove(temp_path)
        return False

def remove_office_password(filepath, passwords):
    """
    Attempts to remove password protection from Office Open XML files (docx, xlsx, pptx)
    using msoffcrypto-tool. Writes a decrypted copy and replaces the original.
    Returns True if successful, False otherwise.
    """
    ext = Path(filepath).suffix.lower().lstrip(".")
    if ext not in {"docx", "xlsx", "pptx"} or not msoffcrypto_available:
        return True  # Not applicable; assume no encryption removal needed.
    try:
        with open(filepath, "rb") as f:
            office_file = msoffcrypto.OfficeFile(f)
            if not office_file.is_encrypted():
                return True
    except Exception as e:
        log(f"Error opening Office file {filepath}: {e}")
        return False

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
                log(f"Decrypted Office file {filepath} with password: {pwd}")
                os.replace(temp_path, filepath)
                break
        except Exception as e:
            continue
    if not decrypted:
        log(f"Failed to decrypt Office file {filepath} using provided passwords.")
        return False
    return True

def remove_zip_password(filepath, passwords):
    """
    Attempts to remove password protection from ZIP (or comic archive) files
    using pyzipper. Reads all files using one of the provided passwords and rewrites
    an unencrypted ZIP. Returns True if successful or not encrypted, else False.
    """
    if not pyzipper_available:
        log("pyzipper is not available; cannot remove ZIP password.")
        return False
    try:
        with pyzipper.AESZipFile(filepath) as zf:
            # Check if the archive needs a password by attempting to read a file
            if not zf.needs_password():
                return True
    except Exception as e:
        log(f"Error reading ZIP file {filepath}: {e}")
        return False

    decrypted = False
    for pwd in passwords:
        try:
            with pyzipper.AESZipFile(filepath) as zf:
                zf.pwd = pwd.encode("utf-8")
                names = zf.namelist()
                if not names:
                    continue
                # Try reading the first file
                _ = zf.read(names[0])
                decrypted = True
                log(f"Decrypted ZIP file {filepath} with password: {pwd}")
        except Exception:
            continue
        if decrypted:
            break

    if not decrypted:
        log(f"Failed to decrypt ZIP file {filepath} using provided passwords.")
        return False

    # Recreate the zip archive without password protection.
    try:
        temp_path = filepath + ".temp"
        with pyzipper.AESZipFile(filepath, "r") as zf_in:
            with pyzipper.AESZipFile(temp_path, "w", compression=pyzipper.ZIP_DEFLATED) as zf_out:
                for f in zf_in.namelist():
                    data = zf_in.read(f)
                    zf_out.writestr(f, data)
        os.replace(temp_path, filepath)
        log(f"Removed password protection from ZIP file {filepath}.")
        return True
    except Exception as e:
        log(f"Error removing ZIP password for {filepath}: {e}")
        if os.path.exists(temp_path):
            os.remove(temp_path)
        return False

def remove_file_password(filepath, passwords):
    """
    Determines the file extension and, if it is in the set of password-protected extensions,
    attempts to remove password protection using the appropriate decryption routine.
    Returns True if no encryption or after successful decryption; otherwise, False.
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
        # For other types, no decryption method provided.
        return True

# -------------------------------
# Duplicate Handling via MD5
# -------------------------------
def md5sum(filepath):
    """Compute the MD5 checksum of the file."""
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
    Processes a single file:
      1. Checks if the file's extension is among SUPPORTED_EXT; if not, attempts MIME detection.
      2. For password-protected types, attempts decryption using remove_file_password.
      3. Extracts the creation date using multiple methods.
      4. Skips files with no date or with year "0000".
      5. Moves the file to DEST/file-ext/YYYY/MM/ based on its extension.
      6. If a duplicate exists, compares sizes and MD5; if different, appends a counter.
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

    # If file is in a password-protected type, attempt decryption.
    if current_ext in PASSWORD_PROTECTED_EXT:
        if not remove_file_password(filepath, PDF_PASSWORDS):
            log(f"Failed to remove password from {filepath}. Skipping.")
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
# Gather Files Efficiently with os.scandir()
# -------------------------------
def gather_files(root_dir):
    """Recursively gathers all file paths from root_dir using os.scandir()."""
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
    """Main entry point: sets up DEST, gathers files (excluding DEST), and processes them concurrently."""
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
