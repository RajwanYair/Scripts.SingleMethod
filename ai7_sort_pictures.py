#!/usr/bin/env python3
import os
import re
import subprocess
import hashlib
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

# Destination folder and logfile.
DEST = "/mnt/t/newPictures"
LOGFILE = os.path.join(DEST, "exif_move_log.txt")

# Supported file extensions (all in lowercase).
SUPPORTED_EXT = {
    "jpg", "jpeg", "png", "tiff", "tif", "bmp", "gif", "heic",
    "cr2", "nef", "arw", "dng", "mp4", "mov", "avi", "mkv", "wmv", "flv", "webm"
}

def log(message):
    print(message)
    with open(LOGFILE, "a") as f:
        f.write(message + "\n")

def get_date_stat(filepath):
    """Use the Unix stat command to obtain a file’s birth time (or modification time).
    Returns a date as 'YYYY:MM:DD' (or an empty string on failure)."""
    try:
        output = subprocess.check_output(["stat", "-c", "%w", filepath],
                                         universal_newlines=True).strip()
        if output in ("-", ""):
            output = subprocess.check_output(["stat", "-c", "%y", filepath],
                                             universal_newlines=True).strip()
        if output:
            # Use only the date part (first token) and convert '-' to ':'.
            date_part = output.split()[0]
            return date_part.replace("-", ":")
    except Exception:
        return ""
    return ""

def get_date_exif(filepath):
    """Try exiftool for each of CreateDate, MediaCreateDate, and QuickTime:CreateDate.
    Returns the first non-empty value or an empty string."""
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
    """Extract a date from the file name using common patterns.
    Returns 'YYYY:MM:DD' if found; otherwise an empty string."""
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
    """Use exiftool to get FileModifyDate. Returns the value or an empty string."""
    try:
        output = subprocess.check_output(
            ["exiftool", "-s", "-s", "-s", "-FileModifyDate", filepath],
            universal_newlines=True).strip()
        if output:
            return output
    except Exception:
        return ""
    return ""

def md5sum(filepath):
    """Computes the MD5 checksum of a file."""
    hash_md5 = hashlib.md5()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(4096), b""):
            hash_md5.update(chunk)
    return hash_md5.hexdigest()

def process_file(filepath):
    """Process a single file according to the algorithm."""
    # Check if file is supported (by extension).
    ext = Path(filepath).suffix.lower().lstrip(".")
    if ext not in SUPPORTED_EXT:
        log(f"Skipping unsupported file: {filepath}")
        return

    log(f"Processing: {filepath}")
    
    # Step 1: Get a preliminary date via stat.
    date_val = get_date_stat(filepath)
    
    # Step 2: Use exiftool to override if a creation date exists.
    exif_date = get_date_exif(filepath)
    if exif_date:
        date_val = exif_date

    # Step 3: If no date so far, try to get a date from the filename.
    if not date_val:
        date_val = get_date_from_filename(filepath)
    
    # Step 4: Final fallback: use exiftool's FileModifyDate.
    if not date_val:
        date_val = get_date_filemodify(filepath)

    if not date_val:
        log(f"Could not determine date for {filepath}. Skipping.")
        return

    # Assumes the date starts with "YYYY:MM:DD". Extract year and month.
    year = date_val[0:4]
    month = date_val[5:7]
    target_dir = os.path.join(DEST, year, month)
    os.makedirs(target_dir, exist_ok=True)
    base = os.path.basename(filepath)
    target_file = os.path.join(target_dir, base)

    # Duplicate handling: if a file exists, compare sizes, then MD5 if needed.
    if not os.path.exists(target_file):
        log(f"Moving {filepath} -> {target_file}")
        shutil.move(filepath, target_file)
    else:
        # Quick check: if sizes differ, then files are different.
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

def gather_files(root_dir):
    """Recursively gather all file paths starting from root_dir using os.scandir for speed."""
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

def main():
    if not os.path.exists(DEST):
        os.makedirs(DEST)
    with open(LOGFILE, "w") as f:
        f.write("=== Starting file organization ===\n")
    start_dir = os.getcwd()
    log(f"Working directory: {start_dir}")
    log(f"Destination: {DEST}")
    
    # Gather all files using our fast scandir-based function.
    file_list = gather_files(".")
    # Exclude files in the destination directory.
    file_list = [f for f in file_list if not os.path.abspath(f).startswith(os.path.abspath(DEST))]
    log(f"Total files to process: {len(file_list)}")
    
    # Use a thread pool to process files concurrently.
    with ThreadPoolExecutor(max_workers=16) as executor:
        futures = [executor.submit(process_file, filepath) for filepath in file_list]
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as exc:
                log(f"Error processing file: {exc}")
    
    log("Organization complete.")
    # Optionally remove empty directories.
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
