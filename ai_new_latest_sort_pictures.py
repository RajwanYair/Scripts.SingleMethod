#!/usr/bin/env python3
"""
organize_media.py

This script organizes a very wide range of media and document files into directories by date.
Supported file types include:

  - **Images:** jpg, jpeg, png, tiff, tif, bmp, gif, heic, cr2, nef, arw, dng  
  - **Videos:** mp4, mov, avi, mkv, wmv, flv, webm  
  - **Audio:** mp3, ogg, wav, flac, aac, m4a  
  - **Archives:** zip, rar, 7z, tar, gz, bz2, xz, iso  
  - **Comics Archive:** cbr, cbz, (and optionally cbt)  
  - **Documents / Office:** doc, docx, pdf, ppt, pptx, xls, xlsx, odt, ods, odp, epub, rtf, txt, csv

The file’s date is determined by trying several methods in this order:
  1. Use Python’s **os.stat()** to get the file’s creation (or modification) time, then format it as "YYYY:MM:DD".  
  2. Use **exiftool** to extract a creation date from metadata (by checking CreateDate, MediaCreateDate, and QuickTime:CreateDate).  
     This value (if found) overrides the stat date.
  3. If no date is found yet, try to parse the filename for common date patterns.  
  4. As a final fallback, use **exiftool** to extract FileModifyDate.
  
**Special Case:**  
If the date extracted yields a year of `"0000"`, that file is ignored.

Files are moved into the destination folder (**DEST**) under subdirectories by year and month:
    DEST/YYYY/MM

**Duplicate Handling:**  
  - If a file with the same name does not exist in the destination, it is moved normally.  
  - Otherwise, file sizes are compared; if sizes are equal, MD5 checksums are computed.  
    * If the files are identical, the file is skipped.  
    * If they differ, a counter (e.g., _1, _2, etc.) is appended to create a unique filename.

**Media Detection & Extension Correction:**  
If a file’s extension is not in our supported set, the script uses **python‑magic** to detect its real MIME type and, if recognized as a supported type (including comics archives), renames the file with the proper extension.

**Performance Improvements:**  
  - Files are gathered using **os.scandir()** (which is faster than os.walk()).  
  - Files are processed concurrently using **ThreadPoolExecutor** (16 worker threads by default).

**Prerequisites:**  
  - Python 3  
  - exiftool installed and in your PATH  
  - python‑magic (install via pip or apt) plus its dependency libmagic
"""

import os
import re
import subprocess
import hashlib
import shutil
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import magic  # pip install python-magic

# -------------------------------
# Configuration Variables
# -------------------------------
DEST = "/mnt/t/newMedia969"  # Destination folder for organized files.
LOGFILE = os.path.join(DEST, "exif_move_log.txt")

# SUPPORTED_EXT includes images, videos, audio, standard archives, comic archives, and document/office file extensions.
SUPPORTED_EXT = {
    # Images
    "jpg", "jpeg", "png", "tiff", "tif", "bmp", "gif", "heic", "cr2", "nef", "arw", "dng",
    # Videos
    "mp4", "mov", "avi", "mkv", "wmv", "flv", "webm",
    # Audio
    "mp3", "ogg", "wav", "flac", "aac", "m4a",
    # Archives
    "zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso",
    # Comics Archive (these are archives with special extensions used for comics)
    "cbr", "cbz", "cbt",
    # Documents / Office
    "doc", "docx", "pdf", "ppt", "pptx", "xls", "xlsx", "odt", "ods", "odp", "epub", "rtf", "txt", "csv"
}

# -------------------------------
# Logging Function
# -------------------------------
def log(message):
    """
    Prints a message to the console and appends it to the log file.
    """
    print(message)
    with open(LOGFILE, "a") as f:
        f.write(message + "\n")

# -------------------------------
# Media Type Detection using python-magic
# -------------------------------
def detect_media_type(filepath):
    """
    Uses python-magic to detect the file's MIME type and maps it to the proper file extension.
    The MIME mapping includes types for images, videos, audio, archives (including comics), and documents/office.
    Returns the proper extension (without the dot) if recognized; otherwise, returns an empty string.
    """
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
            # Videos
            "video/mp4": "mp4",
            "video/quicktime": "mov",
            "video/x-msvideo": "avi",
            "video/x-matroska": "mkv",
            "video/webm": "webm",
            # Audio
            "audio/mpeg": "mp3",
            "audio/ogg": "ogg",
            "audio/x-wav": "wav",
            "audio/wave": "wav",
            "audio/flac": "flac",
            "audio/aac": "aac",
            "audio/mp4": "m4a",
            # Archives
            "application/zip": "zip",
            "application/x-rar-compressed": "rar",
            "application/x-7z-compressed": "7z",
            "application/x-tar": "tar",
            "application/gzip": "gz",
            "application/x-gzip": "gz",
            "application/x-bzip2": "bz2",
            "application/x-xz": "xz",
            "application/octet-stream": "iso",  # sometimes used for ISO images
            # Documents / Office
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
        }
        return mime_to_ext.get(mime, "")
    except Exception as exc:
        log(f"Error detecting MIME type for {filepath}: {exc}")
        return ""

# -------------------------------
# Date Extraction Functions
# -------------------------------
def get_date_stat(filepath):
    """
    Uses os.stat() to obtain the file's creation time (or modification time if creation time is unavailable)
    and converts the UNIX timestamp to a date string in the format "YYYY:MM:DD".
    """
    try:
        st = os.stat(filepath)
        timestamp = st.st_birthtime if hasattr(st, 'st_birthtime') else st.st_mtime
        dt = datetime.fromtimestamp(timestamp)
        return dt.strftime("%Y:%m:%d")
    except Exception as e:
        log(f"Error in get_date_stat for {filepath}: {e}")
        return ""

def get_date_exif(filepath):
    """
    Uses exiftool to extract the file's creation date from metadata.
    It queries the tags: CreateDate, MediaCreateDate, and QuickTime:CreateDate.
    The first non-empty result is returned; otherwise, an empty string.
    """
    for tag in ["-CreateDate", "-MediaCreateDate", "-QuickTime:CreateDate"]:
        try:
            output = subprocess.check_output(
                ["exiftool", "-s", "-s", "-s", tag, filepath],
                universal_newlines=True
            ).strip()
            if output:
                return output
        except Exception:
            continue
    return ""

def get_date_from_filename(filepath):
    """
    Attempts to extract a date from the filename using regular expressions.
    It first checks for a pattern like "YYYY[-_ ]MM[-_ ]DD", and if not found,
    then for "DD[-_ ]MM[-_ ]YYYY". If a valid date is found (with basic validation),
    returns it in the format "YYYY:MM:DD"; otherwise, returns an empty string.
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
    Uses exiftool to extract the FileModifyDate, acting as a final fallback for the file's date.
    Returns the date string if successful; otherwise, returns an empty string.
    """
    try:
        output = subprocess.check_output(
            ["exiftool", "-s", "-s", "-s", "-FileModifyDate", filepath],
            universal_newlines=True
        ).strip()
        return output
    except Exception:
        return ""

# -------------------------------
# Checksum Function for Duplicate Handling
# -------------------------------
def md5sum(filepath):
    """
    Computes and returns the MD5 checksum of the file.
    This fingerprint is used to compare files when duplicate names are detected.
    """
    hash_md5 = hashlib.md5()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(4096), b""):
            hash_md5.update(chunk)
    return hash_md5.hexdigest()

# -------------------------------
# Main File Processing Function
# -------------------------------
def process_file(filepath):
    """
    Processes a single file by performing the following:
      1. Checks if the file's extension is in our supported set.
         - If not, uses python-magic to detect its MIME type and, if recognized as a supported type,
           renames the file with the proper extension.
         - If the file is not recognized as a supported media/document/archive, it is skipped.
      2. Determines the file's date using multiple methods:
           a) os.stat() to get a preliminary date,
           b) exiftool to extract a creation date (which overrides the stat date),
           c) parsing the filename for a date,
           d) exiftool's FileModifyDate as each final fallback.
      3. If the extracted date has a year of "0000", the file is skipped.
      4. Creates a target directory based on the date (DEST/YYYY/MM) and moves the file there.
      5. If a file with the same name already exists, duplicate handling is applied:
           - File sizes are compared,
           - If sizes match, MD5 checksums are computed,
           - If the files differ, a counter is appended to create a unique filename.
    """
    current_ext = Path(filepath).suffix.lower().lstrip(".")
    if current_ext not in SUPPORTED_EXT:
        detected_ext = detect_media_type(filepath)
        if detected_ext:
            new_filepath = os.path.splitext(filepath)[0] + "." + detected_ext
            log(f"Updating extension for file {filepath} to {new_filepath} based on MIME detection.")
            try:
                os.rename(filepath, new_filepath)
            except Exception as e:
                log(f"Error renaming file {filepath}: {e}")
                return
            filepath = new_filepath
            current_ext = detected_ext
        else:
            #log(f"Skipping unsupported non-media file: {filepath}")
            return

    log(f"Processing supported file: {filepath}")

    date_val = get_date_stat(filepath)
    exif_date = get_date_exif(filepath)
    if exif_date:
        date_val = exif_date
    if not date_val:
        date_val = get_date_from_filename(filepath)
    if not date_val:
        date_val = get_date_filemodify(filepath)
    if not date_val:
        log(f"Could not determine date for {filepath}. Skipping.")
        return

    # Ignore files for which the extracted year is "0000"
    if date_val[0:4] == "0000":
        log(f"Invalid year '0000' in date for {filepath}. Skipping.")
        return

    year = date_val[0:4]
    month = date_val[5:7]
    target_dir = os.path.join(DEST, year, month)
    os.makedirs(target_dir, exist_ok=True)
    base = os.path.basename(filepath)
    target_file = os.path.join(target_dir, base)

    if not os.path.exists(target_file):
        log(f"Moving {filepath} -> {target_file}")
        shutil.move(filepath, target_file)
    else:
        if os.path.getsize(filepath) != os.path.getsize(target_file):
            same = False
        else:
            src_hash = md5sum(filepath)
            dest_hash = md5sum(target_file)
            same = (src_hash == dest_hash)
        if same:
            log(f"Identical duplicate detected, skipping: {filepath}")
        else:
            counter = 1
            filename_no_ext, extension = os.path.splitext(base)
            new_target_file = os.path.join(target_dir, f"{filename_no_ext}_{counter}{extension}")
            while os.path.exists(new_target_file):
                counter += 1
                new_target_file = os.path.join(target_dir, f"{filename_no_ext}_{counter}{extension}")
            log(f"Name collision with different content. Moving {filepath} -> {new_target_file}")
            shutil.move(filepath, new_target_file)

# -------------------------------
# Fast File Gathering using os.scandir()
# -------------------------------
def gather_files(root_dir):
    """
    Recursively scans the specified root directory using os.scandir() (for speed)
    and returns a list of file paths.
    """
    file_list = []
    def recursive_scan(dir_path):
        with os.scandir(dir_path) as it:
            for entry in it:
                if entry.is_dir(follow_symlinks=False):
                    recursive_scan(entry.path)
                elif entry.is_file(follow_symlinks=False):
                    file_list.append(entry.path)
    recursive_scan(root_dir)
    return file_list

# -------------------------------
# Main Function
# -------------------------------
def main():
    """
    Main entry point:
      - Ensures the destination folder exists and initializes LOGFILE.
      - Recursively gathers file paths starting from the current directory,
        excluding files under DEST.
      - Processes the files concurrently using ThreadPoolExecutor (16 worker threads).
      - Optionally cleans up empty directories after processing.
    """
    if not os.path.exists(DEST):
        os.makedirs(DEST)
    with open(LOGFILE, "w") as f:
        f.write("=== Starting file organization ===\n")
    start_dir = os.getcwd()
    log(f"Working directory: {start_dir}")
    log(f"Destination: {DEST}")

    file_list = gather_files(".")
    file_list = [f for f in file_list if not os.path.abspath(f).startswith(os.path.abspath(DEST))]
    log(f"Total files to process: {len(file_list)}")

    with ThreadPoolExecutor(max_workers=16) as executor:
        futures = [executor.submit(process_file, filepath) for filepath in file_list]
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as exc:
                log(f"Error processing file: {exc}")

    log("Organization complete.")

    # Optional: Remove empty directories.
    for root, dirs, _ in os.walk(".", topdown=False):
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
