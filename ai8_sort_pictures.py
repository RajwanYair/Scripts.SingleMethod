#!/usr/bin/env python3
"""
This script organizes media files (pictures and videos) into directories based on the date the file was created.
It uses multiple methods to determine the date in the following order:

1. Uses the Unix 'stat' command to extract the file's birth time (or modification time if the birth time is not available).
2. Uses 'exiftool' to sample EXIF tags (CreateDate, MediaCreateDate, QuickTime:CreateDate) to get a creation date.
   If exiftool returns a date, that value overrides the stat date.
3. If still no date is found, the script parses the filename for common date patterns (YYYY[-_ ]MM[-_ ]DD or DD[-_ ]MM[-_ ]YYYY).
4. As a final fallback, it uses 'exiftool' to extract the FileModifyDate.
5. The file is then moved into a target directory based on the date in the format: /mnt/t/newPictures/YYYY/MM.
6. If a file with the same name already exists, the script compares MD5 checksums. If the files differ, it appends a counter to the new file’s name.

The script uses multithreading (via ThreadPoolExecutor) and os.scandir for faster processing of large numbers of files.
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
DEST = "/mnt/t/newPicture888888"
# LOGFILE is used to record the script's messages and progress.
LOGFILE = os.path.join(DEST, "exif_move_log.txt")

# SUPPORTED_EXT is a set of supported file extensions (all in lowercase).
SUPPORTED_EXT = {
    "jpg", "jpeg", "png", "tiff", "tif", "bmp", "gif", "heic",
    "cr2", "nef", "arw", "dng", "mp4", "mov", "avi", "mkv", "wmv", "flv", "webm"
}

# -------------------------------
# Logging Function
# -------------------------------

def log(message):
    """
    Writes a message to both the console and the log file.
    For beginners: print() outputs text to the terminal; writing to a log file lets you review the progress later.
    """
    print(message)
    with open(LOGFILE, "a") as f:
        f.write(message + "\n")

# -------------------------------
# Date Extraction Functions
# -------------------------------

def get_date_stat(filepath):
    """
    Uses the Unix 'stat' command to extract the file's creation (birth) time.
    - The command 'stat -c %w' returns the birth time.
    - If birth time is missing (returns '-' or empty), 'stat -c %y' returns the modification time.
    - The function then takes only the date part (YYYY-MM-DD) and replaces '-' with ':'.
    Returns the date as a string in the format 'YYYY:MM:DD' or an empty string on failure.
    """
    try:
        output = subprocess.check_output(["stat", "-c", "%w", filepath],
                                         universal_newlines=True).strip()
        if output in ("-", ""):
            output = subprocess.check_output(["stat", "-c", "%y", filepath],
                                             universal_newlines=True).strip()
        if output:
            date_part = output.split()[0]  # Extract the date from the full datetime string.
            return date_part.replace("-", ":")
    except Exception:
        return ""
    return ""

def get_date_exif(filepath):
    """
    Uses 'exiftool' to extract a creation date from a file's metadata.
    It checks several tags in order: CreateDate, MediaCreateDate, and QuickTime:CreateDate.
    For beginners: exiftool is an external program that can read metadata from many media file types.
    Returns the first non-empty date string found or an empty string if none are returned.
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
    Uses regular expressions (regex) to search the filename for a date.
    It looks first for a pattern like 'YYYY[-_ ]MM[-_ ]DD' and, if not found,
    then for the pattern 'DD[-_ ]MM[-_ ]YYYY'.
    If a valid date is found, the function returns it in the format 'YYYY:MM:DD'.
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
    Uses 'exiftool' to extract the FileModifyDate of a file.
    This acts as a final fallback if the other methods do not produce a date.
    Returns the date string if available, or an empty string.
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
    Computes and returns the MD5 checksum of a file.
    The checksum helps compare large files without reading their entire content repeatedly.
    This is useful for duplicate detection.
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
    Processes a single file following this algorithm:
      1. Check if the file's extension is supported.
      2. Use 'stat' to get a preliminary date.
      3. Use 'exiftool' to extract a creation date (which overrides the stat date if found).
      4. If still no date is available, attempt to extract the date from the filename.
      5. As a last resort, use 'exiftool' to extract the FileModifyDate.
      6. Extract 'year' and 'month' from the final date, then create the target directory (DEST/YYYY/MM).
      7. Move the file to the target directory. If a file with that name exists, compare file sizes and MD5 checksums to handle duplicates.
    """
    # Check for supported file extensions.
    ext = Path(filepath).suffix.lower().lstrip(".")
    if ext not in SUPPORTED_EXT:
        #log(f"Skipping unsupported file: {filepath}")
        return

    log(f"Processing: {filepath}")
    
    # Step 1: Get preliminary date using 'stat'
    date_val = get_date_stat(filepath)
    
    # Step 2: Use 'exiftool' to obtain a creation date; override stat date if available.
    exif_date = get_date_exif(filepath)
    if exif_date:
        date_val = exif_date

    # Step 3: If still no date, try to extract the date from the filename.
    if not date_val:
        date_val = get_date_from_filename(filepath)
    
    # Step 4: Final fallback using 'exiftool' for FileModifyDate.
    if not date_val:
        date_val = get_date_filemodify(filepath)

    # If no date was determined, log the failure and skip the file.
    if not date_val:
        log(f"Could not determine date for {filepath}. Skipping.")
        return

    # Extract the year and month from the date (assumes the date starts with "YYYY:MM:DD").
    year = date_val[0:4]
    month = date_val[5:7]
    target_dir = os.path.join(DEST, year, month)
    os.makedirs(target_dir, exist_ok=True)
    base = os.path.basename(filepath)
    target_file = os.path.join(target_dir, base)

    # Duplicate handling: if target_file exists, compare files.
    if not os.path.exists(target_file):
        log(f"Moving {filepath} -> {target_file}")
        shutil.move(filepath, target_file)
    else:
        # If file sizes differ, they are definitely different.
        if os.path.getsize(filepath) != os.path.getsize(target_file):
            same = False
        else:
            src_hash = md5sum(filepath)
            dest_hash = md5sum(target_file)
            same = (src_hash == dest_hash)
        if same:
            log(f"Identical duplicate detected, skipping: {filepath}")
        else:
            # Append a counter to the filename until a new name is found.
            counter = 1
            filename_no_ext, extension = os.path.splitext(base)
            new_target_file = os.path.join(target_dir, f"{filename_no_ext}_{counter}{extension}")
            while os.path.exists(new_target_file):
                counter += 1
                new_target_file = os.path.join(target_dir, f"{filename_no_ext}_{counter}{extension}")
            log(f"Name collision with different content. Moving {filepath} -> {new_target_file}")
            shutil.move(filepath, new_target_file)

# -------------------------------
# Faster File Gathering Function
# -------------------------------

def gather_files(root_dir):
    """
    Recursively scans the directory 'root_dir' to gather a list of all files.
    Uses os.scandir which is faster than os.walk, especially for large directory trees.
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
    Main function that sets up the destination and log file, gathers all files,
    and processes them concurrently using a ThreadPoolExecutor.
    Finally, it also cleans up any empty directories.
    """
    if not os.path.exists(DEST):
        os.makedirs(DEST)
    with open(LOGFILE, "w") as f:
        f.write("=== Starting file organization ===\n")
    start_dir = os.getcwd()
    log(f"Working directory: {start_dir}")
    log(f"Destination: {DEST}")
    
    # Gather all file paths from the current directory.
    file_list = gather_files(".")
    # Exclude files that are already in the destination folder.
    file_list = [f for f in file_list if not os.path.abspath(f).startswith(os.path.abspath(DEST))]
    log(f"Total files to process: {len(file_list)}")
    
    # Process files concurrently using 16 worker threads.
    with ThreadPoolExecutor(max_workers=16) as executor:
        futures = [executor.submit(process_file, filepath) for filepath in file_list]
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as exc:
                log(f"Error processing file: {exc}")
    
    log("Organization complete.")
    # Optional clean-up: Remove any empty directories.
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
