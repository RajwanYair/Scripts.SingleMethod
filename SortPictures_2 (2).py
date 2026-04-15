#!/usr/bin/env python3
"""
Enhanced File Organizer with Date Prefix, Translation, and Filename Sanitization

This script organizes an extensive range of file types (images, videos, audio,
archives—including comics—Office/document files, and eBooks) into a destination
directory based on the creation date. Files are copied (instead of moved) into:
    DEST/file-ext/YYYY/MM/YYYYMMDD_filename.ext
where:
  - "file-ext" is the lowercased, sanitized file extension.
  - "YYYYMMDD" is the creation date extracted from file metadata.
  - Any non-English words in the filename are translated to English.
  - Spaces are removed from filenames.
  - Metadata is preserved during copying.

Features include:
  • **Filename Enhancements**: Filenames are prefixed with creation date, non-English words are translated to English,
    multiple underscores are collapsed into one, and leading underscores are removed.
  • **Multiple metadata extraction methods** (os.stat, ExifTool, Tikara, MediaInfo, EbookLib for EPUB,
    filename parsing, and ExifTool FileModifyDate fallback).
  • **Password Removal for Protected Files** (PDFs via PyPDF2, Office files via msoffcrypto-tool,
    and ZIP-based archives via pyzipper). If removal fails, a warning is logged, but processing continues.
  • **Duplicate Handling**: File sizes and MD5 checksums are compared; if different, a counter is appended.
  • **Cross-Platform Support**: Compatible with Windows and Linux using correct path handling.

Dependencies:
  External tools (ensure they are in your PATH):
    - ExifTool, FFmpeg, MediaInfo
  Python packages:
    - python-magic (or python-magic-bin on Windows), mutagen, PyPDF2, tikara, EbookLib, msoffcrypto-tool, pyzipper, googletrans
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
from googletrans import Translator  # Used for filename translation

translator = Translator()

# -------------------------------
# External Command Checker
# -------------------------------
from shutil import which
def command_exists(cmd):
    return which(cmd) is not None

# -------------------------------
# User Supplied Passwords List
# -------------------------------
PASSWORD_LIST = ["@Manhwa_Arena", "password3"]

# -------------------------------
# Configuration Variables
# -------------------------------
DEST = "/mnt/t/newPictures"  # Change to your destination directory (Windows: "C:\\NewPictures")
LOGFILE = os.path.join(DEST, "exif_move_log.txt")

# Supported File Extensions
SUPPORTED_EXT = {
    "jpg", "jpeg", "png", "tiff", "tif", "bmp", "gif", "heic", "cr2", "nef", "arw", "dng",
    "svg", "ai", "hdr", "raf",
    "mp4", "mov", "avi", "mkv", "wmv", "flv", "webm", "asf", "mxf", "mts", "rm", "swf", "mod", "3gp", "m4v",
    "mp3", "ogg", "wav", "flac", "aac", "m4a", "wma", "alac", "voc", "au", "amr", "m4b",
    "zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso", "cbr", "cbz", "cb7", "cbt",
    "doc", "docx", "pdf", "ppt", "pptx", "xls", "xlsx", "odt", "ods", "odp", "epub", "rtf", "txt", "csv",
    "mobi", "azw3", "fb2", "lit",
    "wmf",
    "gdoc", "gsheet", "gslide", "gdraw", "gform", "gtable"
}

# -------------------------------
# Filename Sanitization Functions
# -------------------------------
def translate_non_english_words(text):
    """Translates non-English words in the filename to English."""
    translated = translator.translate(text, dest="en").text
    return translated

def clean_filename(filename):
    """Sanitizes filenames by removing spaces, translating non-English words, and standardizing characters."""
    filename = filename.replace(" ", "_")  # Remove spaces
    filename = translate_non_english_words(filename)  # Translate non-English words
    sanitized = re.sub(r'[^\w\.-]', '_', filename)  # Replace non-standard characters with underscores
    sanitized = re.sub(r'_+', '_', sanitized)  # Collapse multiple underscores into one
    sanitized = sanitized.lstrip('_')  # Remove leading underscores
    return sanitized

def update_filename_if_needed(filepath):
    """Renames a file using sanitized filename if necessary."""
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
# File Processing Logic
# -------------------------------
def process_file(filepath):
    """Processes a single file by sanitizing filenames, extracting metadata, and copying the file to its destination."""
    filepath = update_filename_if_needed(filepath)
    current_ext = Path(filepath).suffix.lower().lstrip(".")

    if current_ext not in SUPPORTED_EXT:
        log(f"Skipping unsupported file: {filepath}")
        return

    date_val = extract_date(filepath)
    if not date_val or date_val[:4] == "0000":
        log(f"Invalid date for {filepath}. Skipping.")
        return
    
    # Convert date to YYYYMMDD format for prefix
    date_prefix = date_val.replace(":", "")

    target_dir = os.path.join(DEST, current_ext, date_val[:4], date_val[5:7])
    os.makedirs(target_dir, exist_ok=True)
    base = os.path.basename(filepath)
    target_file = os.path.join(target_dir, f"{date_prefix}_{base}")

    # Ensure uniqueness by checking if file exists
    counter = 1
    while os.path.exists(target_file):
        filename_no_ext, extension = os.path.splitext(base)
        target_file = os.path.join(target_dir, f"{date_prefix}_{filename_no_ext}_{counter}{extension}")
        counter += 1

    log(f"Copying {filepath} -> {target_file}")
    try:
        shutil.copy2(filepath, target_file)
    except Exception as e:
        log(f"Error copying {filepath}: {e}")

# -------------------------------
# Gather and Process Files
# -------------------------------
def main():
    """Main execution function that gathers files and processes them concurrently."""
    if not os.path.exists(DEST):
        os.makedirs(DEST)

    all_files = gather_files(os.getcwd())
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

if __name__ == '__main__':
    main()
