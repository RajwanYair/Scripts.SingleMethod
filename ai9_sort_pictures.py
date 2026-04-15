#!/usr/bin/env python3
"""
organize_media.py

This script organizes media files (pictures and videos) into directories based on their date.
It uses several methods to determine the file's date for sorting:
  1. Uses the Unix 'stat' command to get the file’s creation (birth) time (or fallback to modification time)
     and reformats it as "YYYY:MM:DD".
  2. Uses exiftool to extract media creation dates from EXIF metadata tags:
       - CreateDate
       - MediaCreateDate
       - QuickTime:CreateDate
     An exiftool date will override the stat date.
  3. If no date is found so far, the script attempts to parse a date from the filename
     (using patterns like "YYYY[-_ ]MM[-_ ]DD" or "DD[-_ ]MM[-_ ]YYYY").
  4. As a final fallback, exiftool is used again to grab the FileModifyDate.
  
Files are then moved into directories under a destination folder (DEST) based on the year and month:
  /mnt/t/newPictures/YYYY/MM

Duplicate Checking:
  Before moving, the script checks if a file with the same name already exists.
  If so, it compares file sizes first, then (if needed) computes MD5 checksums.
  - If they match, the duplicate file is skipped.
  - If they differ, a counter is appended to the filename (e.g., "image_1.jpg") to preserve both files.

New Feature – Media Detection and Extension Fixing:
  If a file's current extension is not in the supported list, the script calls an extra routine
  (using the Unix command "file --mime-type") to detect its real MIME type.
  If the file is indeed an image or video, the file is renamed to have the correct extension,
  and then processed normally.
  
Concurrency:
  To efficiently handle large collections (e.g. 100,000 files), the script uses a ThreadPoolExecutor
  to process files concurrently without impacting individual duplicate checks.
"""

import os
import re
import subprocess
import hashlib
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

# -------------------------------
# Configuration Section
# -------------------------------

# DEST is the destination folder where organized media files will be moved.
DEST = "/mnt/t/newPictures"
# LOGFILE is used to record messages and progress.
LOGFILE = os.path.join(DEST, "exif_move_log.txt")

# SUPPORTED_EXT is a set of common media file extensions (in lowercase).
SUPPORTED_EXT = {
    "jpg", "jpeg", "png", "tiff", "tif", "bmp", "gif", "heic",
    "cr2", "nef", "arw", "dng", "mp4", "mov", "avi", "mkv", "wmv", "flv", "webm"
}

# -------------------------------
# Logging Function
# -------------------------------

def log(message):
    """
    Logs a message to the console and appends it to the LOGFILE.
    """
    print(message)
    with open(LOGFILE, "a") as f:
        f.write(message + "\n")

# -------------------------------
# Media Type Detection Function
# -------------------------------

def detect_media_type(filepath):
    """
    Uses the Unix 'file --mime-type' command to detect the file's MIME type.
    Based on the MIME type, a correct file extension (without the dot) is returned.
    
    For example:
      "image/jpeg" returns "jpg"
      "image/png" returns "png"
      "video/mp4" returns "mp4"
    
    If the file is not identified as a supported media type, an empty string is returned.
    """
    try:
        # The "-b" option returns only the MIME type (no filename included)
        mime = subprocess.check_output(["file", "--mime-type", "-b", filepath],
                                       universal_newlines=True).strip()
        # Mapping of common MIME types to desired file extensions.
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
            # Add additional mappings as needed.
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
    Uses the Unix 'stat' command to extract the file's creation (birth) time.
    If no birth time is available ('-' or empty), it falls back to the modification time.
    The date is reformatted from "YYYY-MM-DD" to "YYYY:MM:DD".
    Returns the formatted date string or an empty string on failure.
    """
    try:
        output = subprocess.check_output(["stat", "-c", "%w", filepath],
                                         universal_newlines=True).strip()
        if output in ("-", ""):
            output = subprocess.check_output(["stat", "-c", "%y", filepath],
                                             universal_newlines=True).strip()
        if output:
            date_part = output.split()[0]  # Get the date part only
            return date_part.replace("-", ":")
    except Exception:
        return ""
    return ""

def get_date_exif(filepath):
    """
    Uses 'exiftool' to extract a creation date from the file's metadata.
    Checks the tags in order: CreateDate, MediaCreateDate, QuickTime:CreateDate.
    Returns the first non-empty date string found or an empty string.
    """
    for tag in ["-CreateDate", "-MediaCreateDate", "-QuickTime:CreateDate"]:
        try:
            output = subprocess.check_output(
                ["exiftool", "-s", "-s", "-s", tag, filepath],
                universal_newlines=True).strip()
            if output:
                return output
        except Exception:
            continue
    return ""

def get_date_from_filename(filepath):
    """
    Uses regular expressions to search the filename for date patterns.
    First, it attempts to find a pattern like "YYYY[-_ ]MM[-_ ]DD".
    If not found, it then tries "DD[-_ ]MM[-_ ]YYYY".
    If a valid date is detected, it returns it in the format "YYYY:MM:DD".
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
    Uses 'exiftool' to extract the FileModifyDate as the last fallback.
    Returns the date string if obtained, or an empty string.
    """
    try:
        output = subprocess.check_output(
            ["exiftool", "-s", "-s", "-s", "-FileModifyDate", filepath],
            universal_newlines=True).strip()
        if output:
            return output
    except Exception:
        return ""
    return ""

# -------------------------------
# File Checksum Function
# -------------------------------

def md5sum(filepath):
    """
    Computes and returns the MD5 checksum of the file.
    An MD5 checksum provides a (mostly) unique fingerprint of the file content,
    which is useful for duplicate detection.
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
    Processes a single file by:
      1. Checking if the file extension is supported.
         - If the extension is not supported, it will try to detect the real media type.
           If the file is indeed a media file, it will rename it with the correct extension.
         - If the file is not a media file, it is skipped.
      2. Determining the file's date using a layered approach.
      3. Creating a destination directory based on year and month.
      4. Moving the file to the destination.
      5. If a file with the same name already exists in the destination, using file size and MD5 checksum
         to decide whether to skip the move or assign a new filename with an appended counter.
    """
    # Use pathlib to get the file extension in lowercase.
    current_ext = Path(filepath).suffix.lower().lstrip(".")
    # Check if the extension is in the supported set.
    if current_ext not in SUPPORTED_EXT:
        # The file's extension is not in our known supported list.
        # Try to detect its real media type using its content.
        detected_ext = detect_media_type(filepath)
        if detected_ext:
            # The file is recognized as a media file. Rename the file to have the correct extension.
            new_filepath = os.path.splitext(filepath)[0] + "." + detected_ext
            log(f"Updating extension for file {filepath} to {new_filepath} based on content detection.")
            try:
                os.rename(filepath, new_filepath)
            except Exception as e:
                log(f"Error renaming file {filepath}: {e}")
                return
            # Update variables for further processing.
            filepath = new_filepath
            current_ext = detected_ext
        else:
            # If no valid media type could be detected, then skip this file.
            log(f"Skipping unsupported non-media file: {filepath}")
            return

    log(f"Processing supported file: {filepath}")
    
    # -------------------------------
    # Step 1: Use Unix stat command to get a preliminary date.
    # -------------------------------
    date_val = get_date_stat(filepath)
    
    # -------------------------------
    # Step 2: Use exiftool to get a creation date from metadata.
    # This date will override the preliminary date from stat.
    # -------------------------------
    exif_date = get_date_exif(filepath)
    if exif_date:
        date_val = exif_date

    # -------------------------------
    # Step 3: If no date is determined so far,
    # try to extract a date from the filename.
    # -------------------------------
    if not date_val:
        date_val = get_date_from_filename(filepath)
    
    # -------------------------------
    # Step 4: Final fallback using exiftool's FileModifyDate.
    # -------------------------------
    if not date_val:
        date_val = get_date_filemodify(filepath)

    if not date_val:
        log(f"Could not determine date for {filepath}. Skipping.")
        return

    # -------------------------------
    # Parse the date assuming it starts with "YYYY:MM:DD".
    # -------------------------------
    year = date_val[0:4]
    month = date_val[5:7]
    target_dir = os.path.join(DEST, year, month)
    os.makedirs(target_dir, exist_ok=True)
    base = os.path.basename(filepath)
    target_file = os.path.join(target_dir, base)

    # -------------------------------
    # Duplicate Handling:
    # If a file with the same name exists, first compare file sizes.
    # If sizes are equal, compute MD5 checksums to verify if they are identical.
    # In case they differ, append a counter to the filename until a unique name is found.
    # -------------------------------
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
# Faster Files Gathering Function (using os.scandir)
# -------------------------------

def gather_files(root_dir):
    """
    Recursively scans the directory 'root_dir' to gather a list of file paths.
    This function uses os.scandir (which is faster than os.walk) and returns a list of files.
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
    The main entry point of the script:
      - Ensures that the destination directory exists.
      - Initializes the log file.
      - Gathers all files from the current directory (excluding the destination folder).
      - Processes the files concurrently using ThreadPoolExecutor.
      - Finally, optionally cleans up any empty directories.
    """
    if not os.path.exists(DEST):
        os.makedirs(DEST)
    with open(LOGFILE, "w") as f:
        f.write("=== Starting file organization ===\n")
    start_dir = os.getcwd()
    log(f"Working directory: {start_dir}")
    log(f"Destination: {DEST}")
    
    # Gather file paths starting from the current directory.
    file_list = gather_files(".")
    # Exclude any files already in the destination folder.
    file_list = [f for f in file_list if not os.path.abspath(f).startswith(os.path.abspath(DEST))]
    log(f"Total files to process: {len(file_list)}")
    
    # Process files concurrently using a thread pool.
    with ThreadPoolExecutor(max_workers=16) as executor:
        futures = [executor.submit(process_file, filepath) for filepath in file_list]
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as exc:
                log(f"Error processing file: {exc}")
    
    log("Organization complete.")
    
    # Optional clean-up: remove empty directories.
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
