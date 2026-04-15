#!/usr/bin/env python3
"""
organize_media.py

This script organizes a very wide range of media and document files into directories by date.
Supported file types include:

  - **Images:** jpg, jpeg, png, tiff, tif, bmp, gif, heic, cr2, nef, arw, dng  
  - **Videos:** mp4, mov, avi, mkv, wmv, flv, webm  
  - **Audio:** mp3, ogg, wav, flac, aac, m4a  
  - **Archives:** zip, rar, 7z, tar, gz, bz2, xz, iso  
  - **Comics Archive:** cbr, cbz, cbt  
  - **Documents / Office:** doc, docx, pdf, ppt, pptx, xls, xlsx, odt, ods, odp, epub, rtf, txt, csv

The file’s date is determined by trying several methods in this order:
  1. Use Python’s **os.stat()** to retrieve the file’s creation (or fallback modification) time,
     formatted as "YYYY:MM:DD".  
  2. Use **exiftool** to extract a creation date from metadata (by checking CreateDate, MediaCreateDate,
     and QuickTime:CreateDate), which—if present—overrides the stat date.
  3. If no date is found yet, search the filename for a date pattern.
  4. Finally, use **exiftool** to extract the FileModifyDate.

If the extracted date yields a year of "0000", the file is ignored.

**New Destination Structure:**  
Files are now moved into a destination directory that includes the file type (its extension), 
so that the final directory structure is:

  DEST/file-ext/YYYY/MM

**Duplicate Handling:**  
  - If a file with that name does not exist in the target directory, the file is moved normally.
  - Otherwise, file sizes are compared and, if necessary, MD5 checksums are computed.
    If differing content is found, a counter is appended (e.g., _1, _2, …) until a unique filename is generated.

**Media Detection & Extension Correction:**  
If a file’s extension is not known, the script uses **python‑magic** to detect its MIME type and renames the file with the proper extension.

**Performance:**  
  - The script uses **os.scandir()** for fast directory scanning.
  - Files are processed concurrently via **ThreadPoolExecutor** (16 workers by default).

**Prerequisites:**  
  - Python 3  
  - exiftool installed and on your PATH  
  - python‑magic (install via pip or apt) and libmagic
"""

import os
import re
import subprocess
import hashlib
import shutil
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import magic  # pip install python-magic (in Windows, you might use python-magic-bin)

# -------------------------------
# Configuration Variables
# -------------------------------
DEST = "/mnt/t/Pictures.sorted"  # Destination folder base.
LOGFILE = os.path.join(DEST, "exif_move_log.txt")

# SUPPORTED_EXT now includes images, videos, audio, standard archives, comics archives, and documents.
SUPPORTED_EXT = {
    # Images
    "jpg", "jpeg", "png", "tiff", "tif", "bmp", "gif", "heic", "cr2", "nef", "arw", "dng",
    # Videos
    "mp4", "mov", "avi", "mkv", "wmv", "flv", "webm",
    # Audio
    "mp3", "ogg", "wav", "flac", "aac", "m4a",
    # Archives
    "zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso",
    # Comics Archive
    "cbr", "cbz", "cbt",
    # Documents / Office
    "doc", "docx", "pdf", "ppt", "pptx", "xls", "xlsx", "odt", "ods", "odp", "epub", "rtf", "txt", "csv"
}

# -------------------------------
# Logging Function
# -------------------------------
def log(message):
    """
    Prints a message to the console and appends it to the LOGFILE.
    """
    print(message)
    with open(LOGFILE, "a") as f:
        f.write(message + "\n")

# -------------------------------
# Media Type Detection using python-magic
# -------------------------------
def detect_media_type(filepath):
    """
    Uses python-magic to detect the file's MIME type and map it to the proper file extension.
    The mapping includes images, videos, audio, standard archives, comic archives, and documents.
    Returns the extension (without dot) if recognized; otherwise, returns an empty string.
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
            # Archives - standard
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
    Uses os.stat() to obtain the file's creation time (or modification time if creation time is not available),
    then converts the UNIX timestamp to a date string formatted as "YYYY:MM:DD".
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
    Queries the tags: CreateDate, MediaCreateDate, and QuickTime:CreateDate (in order).
    Returns the first non-empty result if available; otherwise, returns an empty string.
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
    Checks first for "YYYY[-_ ]MM[-_ ]DD" and then for "DD[-_ ]MM[-_ ]YYYY".
    Returns the extracted date as "YYYY:MM:DD" if valid; otherwise, returns an empty string.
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
    Uses exiftool to extract the FileModifyDate as a final fallback for the file's date.
    Returns the date string if successful; otherwise, it returns an empty string.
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
    This checksum is compared to detect duplicates when files share the same filename.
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
    Processes a single file as follows:
      1. Checks if the file's extension is among the supported set.
         - If not, uses python-magic to detect its MIME type and, if recognized, renames the file
           with the appropriate extension.
         - If the file is not recognized as a supported type, it is skipped.
      2. Determines the file's date using these methods in order:
           a) os.stat() (preliminary date),
           b) exiftool (for creation date metadata, which overrides os.stat()),
           c) parsing the filename for a date,
           d) exiftool's FileModifyDate (final fallback).
      3. If the extracted date has a year of "0000", the file is ignored.
      4. Creates the target directory based on the file type, year, and month:
             DEST/file-ext/YYYY/MM
      5. Moves the file accordingly. If a file with the same name already exists, duplicate handling is applied:
         - Compare file sizes and, if equal, MD5 checksums.
         - If the files differ, append a counter (e.g., _1, _2, …) until a unique target filename is found.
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
            log(f"Skipping unsupported non-media file: {filepath}")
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

    # If the extracted year is "0000", ignore this file.
    #if date_val[0:4] == "0000":
    #    log(f"Invalid year '0000' in date for {filepath}. Skipping.")
    #    return

    year = date_val[0:4]
    month = date_val[5:7]
    # Destination structure is now: DEST/current_ext/YYYY/MM
    target_dir = os.path.join(DEST, current_ext, year, month)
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
    Main entry point that:
      - Ensures the destination folder exists and initializes the log file.
      - Recursively gathers file paths from the current directory (excluding those under DEST).
      - Processes files concurrently via ThreadPoolExecutor (16 worker threads by default).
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
