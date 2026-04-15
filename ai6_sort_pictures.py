#!/usr/bin/env python3
import os
import re
import subprocess
import hashlib
import shutil

# Destination folder for organized pictures/videos.
DEST = "/mnt/t/newPictures"
LOGFILE = os.path.join(DEST, "exif_move_log.txt")

# Supported file extensions (all in lowercase).
SUPPORTED_EXT = {
    "jpg", "jpeg", "png", "tiff", "tif", "bmp", "gif", "heic",
    "cr2", "nef", "arw", "dng", "mp4", "mov", "avi", "mkv", "wmv", "flv", "webm"
}

def log(msg):
    print(msg)
    with open(LOGFILE, "a") as f:
        f.write(msg + "\n")

def get_date_stat(filepath):
    """
    Uses the 'stat' command to obtain the file's creation (birth) time.
    If the birth time returned is "-" or empty, then uses the file's modification time.
    Returns the date formatted as "YYYY:MM:DD" (or an empty string on failure).
    """
    try:
        # Try birth time
        output = subprocess.check_output(["stat", "-c", "%w", filepath],
                                         universal_newlines=True).strip()
        if output in ("-", ""):
            output = subprocess.check_output(["stat", "-c", "%y", filepath],
                                             universal_newlines=True).strip()
        if output:
            # Use only the date part (first token); convert '-' to ':'.
            date_part = output.split()[0]
            return date_part.replace("-", ":")
    except Exception as e:
        return ""
    return ""

def get_date_exif(filepath):
    """
    Tries exiftool to extract a creation date from one of these tags:
      CreateDate, MediaCreateDate, QuickTime:CreateDate.
    Returns the first non-empty result (or an empty string).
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
    Checks the file's basename for a date pattern. It first looks for a pattern:
      YYYY[-_ ]MM[-_ ]DD
    and then for:
      DD[-_ ]MM[-_ ]YYYY.
    Returns the date as "YYYY:MM:DD" if found; otherwise an empty string.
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
    Uses exiftool to extract the FileModifyDate attribute.
    Returns the value (or an empty string).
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

def md5sum(filepath):
    """
    Returns the MD5 checksum of the file.
    """
    hash_md5 = hashlib.md5()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(4096), b""):
            hash_md5.update(chunk)
    return hash_md5.hexdigest()

def main():
    if not os.path.exists(DEST):
        os.makedirs(DEST)
    # Initialize log file.
    with open(LOGFILE, "w") as f:
        f.write("=== Starting file organization ===\n")
    start_dir = os.getcwd()
    log(f"Working directory: {start_dir}")
    log(f"Destination: {DEST}")
    
    # Walk the file tree recursively.
    for root, dirs, files in os.walk("."):
        # Skip the destination tree (if it is a subdirectory).
        if os.path.abspath(root).startswith(os.path.abspath(DEST)):
            continue
        for file in files:
            full_path = os.path.join(root, file)
            # Get the file extension and ensure it is lowercase.
            ext = os.path.splitext(file)[1].lower().lstrip(".")
            if ext not in SUPPORTED_EXT:
                #log(f"Skipping unsupported file: {full_path}")
                continue

            log(f"Processing supported file: {full_path}")

            date_val = ""
            # Step 1: Use the Unix stat command.
            date_from_stat = get_date_stat(full_path)
            date_val = date_from_stat

            # Step 2: Let exiftool override if it finds a creation date.
            exif_date = get_date_exif(full_path)
            if exif_date:
                date_val = exif_date

            # Step 3: If still no date, try to parse the filename.
            if not date_val:
                date_val = get_date_from_filename(full_path)

            # Step 4: Final fallback: use exiftool for the FileModifyDate.
            if not date_val:
                date_val = get_date_filemodify(full_path)
            
            if not date_val:
                log(f"Could not determine date for {full_path}. Skipping.")
                continue

            # Assume the date is (or starts with) "YYYY:MM:DD".
            year = date_val[0:4]
            month = date_val[5:7]
            target_dir = os.path.join(DEST, year, month)
            os.makedirs(target_dir, exist_ok=True)
            target_file = os.path.join(target_dir, file)

            # Duplicate handling:
            if not os.path.exists(target_file):
                log(f"Moving {full_path} -> {target_file}")
                shutil.move(full_path, target_file)
            else:
                src_hash = md5sum(full_path)
                dest_hash = md5sum(target_file)
                if src_hash == dest_hash:
                    log(f"Identical duplicate detected, skipping: {full_path}")
                    continue
                else:
                    counter = 1
                    filename_no_ext, extension = os.path.splitext(file)
                    new_target_file = os.path.join(target_dir, f"{filename_no_ext}_{counter}{extension}")
                    while os.path.exists(new_target_file):
                        counter += 1
                        new_target_file = os.path.join(target_dir, f"{filename_no_ext}_{counter}{extension}")
                    log(f"Name collision with different content. Moving {full_path} -> {new_target_file}")
                    shutil.move(full_path, new_target_file)
                    
    log("Organization complete.")

    # Optionally, remove empty directories.
    for root, dirs, files in os.walk(".", topdown=False):
        if not files and not dirs:
            try:
                os.rmdir(root)
                log(f"Removed empty directory: {root}")
            except Exception:
                pass
    log("All operations finished.")

if __name__ == "__main__":
    main()
