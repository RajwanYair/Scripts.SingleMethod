#!/usr/bin/env python3
"""
organize_media.py

This script organizes media files (pictures and videos) into directories based on their creation date.
It uses several methods to determine each file's date:

1. Uses Python’s os.stat() to get the file’s creation (or modification) time,
   and converts it to the format "YYYY:MM:DD".
2. Calls exiftool to extract a creation date from metadata (checking CreateDate,
   MediaCreateDate, and QuickTime:CreateDate). If available, this value overrides the stat date.
3. If no date is found so far, the script uses regular expressions to search the filename
   for a date pattern (either "YYYY[-_ ]MM[-_ ]DD" or "DD[-_ ]MM[-_ ]YYYY").
4. As a final fallback, exiftool’s FileModifyDate is used.

Files are then moved to a destination folder (DEST) structured as:
    /mnt/t/newPictures/YYYY/MM

Duplicate files are handled as follows:
  - If the target filename does not yet exist, the file is moved.
  - If a file with the same name exists, the script first compares file sizes;
    if they appear identical, it computes an MD5 checksum for both files.
  - If the content is identical, the duplicate is skipped.
  - If they differ, a counter is appended to the filename (e.g., image_1.jpg, image_2.jpg, etc.)
    until a unique name is found.

New Feature – Media Detection and Extension Fixing:
For files whose extension is not in the supported set, the script uses python‑magic (which
wraps libmagic) to detect the file’s MIME type. If the file is a recognized image/video,
the file is renamed with the correct extension and then processed normally.

To improve performance over large sets of files, the script:
  • Uses Python’s os.scandir() for fast directory scanning.
  • Processes files concurrently with ThreadPoolExecutor (16 worker threads by default).

Make sure you have Python 3, exiftool, and python‑magic installed before running this script.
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
DEST = "/mnt/t/newPictures"  # Destination folder for organized media files.
LOGFILE = os.path.join(DEST, "exif_move_log.txt")

# SUPPORTED_EXT is a set of common media file extensions (all lowercase).
SUPPORTED_EXT = {
    "jpg", "jpeg", "png", "tiff", "tif", "bmp", "gif", "heic",
    "cr2", "nef", "arw", "dng", "mp4", "mov", "avi", "mkv", "wmv", "flv", "webm"
}

# -------------------------------
# Logging Function
# -------------------------------
def log(message):
    """
    Logs a message to the console and appends it to the log file.
    """
    print(message)
    with open(LOGFILE, "a") as f:
        f.write(message + "\n")

# -------------------------------
# Media Type Detection using python-magic
# -------------------------------
def detect_media_type(filepath):
    """
    Uses the python-magic library to detect the file's MIME type.
    Then it maps the MIME type to a correct file extension.
    
    For example:
      - "image/jpeg" returns "jpg"
      - "video/mp4" returns "mp4"
    
    If the file is recognized as a media file, the correct extension (without dot) is returned.
    Otherwise, an empty string is returned.
    """
    try:
        # magic.from_file returns a MIME type string, for example "image/jpeg"
        mime = magic.from_file(filepath, mime=True)
        # Map known MIME types to file extensions.
        mime_to_ext = {
            "image/jpeg": "jpg",
            "image/png": "png",
            "image/gif": "gif",
            "image/bmp": "bmp",
            "image/tiff": "tiff",
            "image/webp": "webp",
            "video/mp4": "mp4",
            "video/quicktime": "mov",
            "video/x-msvideo": "avi",
            "video/x-matroska": "mkv",
            "video/webm": "webm",
            # Add more mappings if needed.
        }
        return mime_to_ext.get(mime, "")
    except Exception as exc:
        log(f"Error using python-magic for {filepath}: {exc}")
        return ""

# -------------------------------
# Date Extraction Functions
# -------------------------------
def get_date_stat(filepath):
    """
    Uses Python's os.stat() to obtain a file's creation or modification time.
    
    - If the platform provides st_birthtime (usually on macOS/BSD), that is used.
    - Otherwise, st_mtime (modification time) is used.
    
    The timestamp is converted to a date string formatted as "YYYY:MM:DD".
    """
    try:
        st = os.stat(filepath)
        # Use st_birthtime if available; otherwise, use modification time.
        timestamp = st.st_birthtime if hasattr(st, 'st_birthtime') else st.st_mtime
        dt = datetime.fromtimestamp(timestamp)
        return dt.strftime("%Y:%m:%d")
    except Exception as e:
        log(f"Error in get_date_stat for {filepath}: {e}")
        return ""

def get_date_exif(filepath):
    """
    Uses exiftool (an external tool) to extract a creation date from the file's metadata.
    It checks the following tags in order: CreateDate, MediaCreateDate, and QuickTime:CreateDate.
    
    Returns the first non-empty date string found, or an empty string if none is returned.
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
    
    It checks for a pattern like "YYYY[-_ ]MM[-_ ]DD" first and,
    if not found, then for "DD[-_ ]MM[-_ ]YYYY".
    
    If a valid date is detected, it returns the formatted date as "YYYY:MM:DD".
    Otherwise, it returns an empty string.
    """
    basename = os.path.basename(filepath)
    # Pattern a: YYYY[-_ ]MM[-_ ]DD
    match = re.search(r"(\d{4})[-_\s]?(\d{2})[-_\s]?(\d{2})", basename)
    if match:
        Y, M, D = match.groups()
        if 1900 <= int(Y) <= 2100 and 1 <= int(M) <= 12 and 1 <= int(D) <= 31:
            return f"{Y}:{M}:{D}"
    # Pattern b: DD[-_ ]MM[-_ ]YYYY
    match = re.search(r"(\d{2})[-_\s]?(\d{2})[-_\s]?(\d{4})", basename)
    if match:
        D, M, Y = match.groups()
        if 1900 <= int(Y) <= 2100 and 1 <= int(M) <= 12 and 1 <= int(D) <= 31:
            return f"{Y}:{M}:{D}"
    return ""

def get_date_filemodify(filepath):
    """
    Uses exiftool to extract the FileModifyDate as a final fallback.
    Returns the date string or an empty string if extraction fails.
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
# Checksum Function for Duplicate Detection
# -------------------------------
def md5sum(filepath):
    """
    Computes the MD5 checksum of the file.
    This is used to check whether two files with the same name truly have identical contents.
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
    Processes a single file using the following steps:
      1. Checks the file's extension. If it is not in the supported set, the script uses
         python-magic to detect the actual media type. If detected, the file is renamed with the
         correct extension; otherwise, the file is skipped.
      2. Determines the file's date using several methods in this sequence:
          a) Uses os.stat() to obtain a preliminary date.
          b) Uses exiftool to try and get a creation date from metadata (overriding the stat date).
          c) If necessary, parses the filename for a date string.
          d) Lastly, uses exiftool to get the FileModifyDate.
      3. Creates a target directory based on the date (DEST/YYYY/MM) and moves the file there.
      4. If a file with the same name already exists in the destination, duplicate handling is done:
            - First, it compares file sizes.
            - If sizes are equal, MD5 checksums are computed.
            - If the files are identical, the file is skipped.
            - If they differ, a counter is appended to generate a unique filename.
    """
    # Use pathlib to get current file extension (in lowercase, no dot)
    current_ext = Path(filepath).suffix.lower().lstrip(".")
    if current_ext not in SUPPORTED_EXT:
        # File extension not in our supported set.
        # Detect the file's real MIME type using python-magic.
        detected_ext = detect_media_type(filepath)
        if detected_ext:
            new_filepath = os.path.splitext(filepath)[0] + "." + detected_ext
            log(f"Updating extension for file {filepath} to {new_filepath} based on MIME detection.")
            try:
                os.rename(filepath, new_filepath)
            except Exception as e:
                log(f"Error renaming file {filepath}: {e}")
                return
            # Update filepath and current_extension for further processing.
            filepath = new_filepath
            current_ext = detected_ext
        else:
            log(f"Skipping unsupported non-media file: {filepath}")
            return

    log(f"Processing supported file: {filepath}")
    
    # --------- Step 1: Get Preliminary Date Using os.stat() ----------
    date_val = get_date_stat(filepath)
    
    # --------- Step 2: Override with EXIF Date if Available ----------
    exif_date = get_date_exif(filepath)
    if exif_date:
        date_val = exif_date

    # --------- Step 3: If No Date Yet, Parse Date from Filename ----------
    if not date_val:
        date_val = get_date_from_filename(filepath)
    
    # --------- Step 4: Final Fallback: Use FileModifyDate via exiftool ----------
    if not date_val:
        date_val = get_date_filemodify(filepath)
    
    if not date_val:
        log(f"Could not determine date for {filepath}. Skipping.")
        return

    # --------- Determine Target Directory Based on Date ----------
    # It is assumed the date starts with "YYYY:MM:DD". We extract the year and month.
    year = date_val[0:4]
    month = date_val[5:7]
    target_dir = os.path.join(DEST, year, month)
    os.makedirs(target_dir, exist_ok=True)
    base = os.path.basename(filepath)
    target_file = os.path.join(target_dir, base)

    # --------- Duplicate Handling ----------
    if not os.path.exists(target_file):
        log(f"Moving {filepath} -> {target_file}")
        shutil.move(filepath, target_file)
    else:
        # First compare file sizes
        if os.path.getsize(filepath) != os.path.getsize(target_file):
            same = False
        else:
            src_hash = md5sum(filepath)
            dest_hash = md5sum(target_file)
            same = (src_hash == dest_hash)
        if same:
            log(f"Identical duplicate detected, skipping: {filepath}")
        else:
            # Append a counter to the filename until a unique name is found.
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
    Recursively scans the directory 'root_dir' using os.scandir() to collect all file paths.
    Returns a list of file paths.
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
    The main driver function:
      - Ensures that the destination directory exists.
      - Initializes logging.
      - Recursively gathers all files starting from the current directory (excluding DEST).
      - Processes all files in parallel using ThreadPoolExecutor (16 worker threads).
      - Optionally cleans up any empty directories.
    """
    if not os.path.exists(DEST):
        os.makedirs(DEST)
    with open(LOGFILE, "w") as f:
        f.write("=== Starting file organization ===\n")
    start_dir = os.getcwd()
    log(f"Working directory: {start_dir}")
    log(f"Destination: {DEST}")
    
    file_list = gather_files(".")
    # Exclude any files that are already under the destination directory.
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
