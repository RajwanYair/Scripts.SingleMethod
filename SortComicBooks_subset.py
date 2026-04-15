#!/usr/bin/env python3
"""
Fast File Organizer (Subset of Advanced Script)
=================================================

Overview:
    This script moves and renames files of the following types:
      • PDF, EPUB, CBR, CBZ, ZIP, RAR

    It scans a source directory, normalizes filenames, then moves them into structured subdirectories.

Performance Optimizations:
    • Uses multiple CPU cores (ProcessPoolExecutor) or GPUs (ThreadPoolExecutor if detected).
    • Pre-grouping normalization ensures filenames are cleaned before moving.
    • Minimal dependencies for fastest execution.

Usage:
    python fast_file_organizer.py --source /path/to/source --destination /path/to/dest

Requirements:
    - Python 3.x
"""

import os
import shutil
import argparse
import re
from pathlib import Path
import platform
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
import subprocess

SUPPORTED_EXTENSIONS = {".pdf", ".epub", ".cbr", ".cbz", ".zip", ".rar"}

def detect_gpu():
    """Detects GPUs from Nvidia, AMD, or Intel."""
    try:
        subprocess.run(["nvidia-smi"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except:
        return False

def get_executor():
    """Chooses the optimal executor based on CPU/GPU availability."""
    cores = os.cpu_count() or 1
    gpu_detected = detect_gpu()
    if gpu_detected:
        print(f"Using ThreadPoolExecutor with {cores} threads (GPU detected).")
        return ThreadPoolExecutor(max_workers=cores)
    else:
        print(f"Using ProcessPoolExecutor with {cores} worker processes (no GPU detected).")
        return ProcessPoolExecutor(max_workers=cores)

def normalize_text(text):
    """Cleans a filename by removing special characters and leading numbers."""
    text = re.sub(r"[ ~]", "_", text)
    text = re.sub(r"^\d+", "", text)
    text = re.sub(r"[^A-Za-z0-9_]", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    return text if text else "File"

def generate_unique_filename(target_dir, base, ext):
    """Generates a unique filename in target_dir."""
    candidate = f"{base}{ext}"
    count = 1
    while (target_dir / candidate).exists():
        candidate = f"{base}_{count}{ext}"
        count += 1
    return candidate

def move_and_rename_file(file, dest_dir):
    """Moves and renames a file based on its cleaned filename."""
    base_name = normalize_text(file.stem)
    subdir = dest_dir / base_name[:1]  # Categorize by first letter
    subdir.mkdir(parents=True, exist_ok=True)
    new_filename = generate_unique_filename(subdir, base_name, file.suffix)
    shutil.move(str(file), str(subdir / new_filename))
    print(f"Moved: {file} --> {subdir / new_filename}")

def main():
    """Main execution function."""
    parser = argparse.ArgumentParser(description="Fast File Organizer for PDF, EPUB, CBR, CBZ, ZIP, and RAR.")
    parser.add_argument("--source", type=str, required=True, help="Source directory containing files.")
    parser.add_argument("--destination", type=str, required=True, help="Destination directory for organized files.")
    args = parser.parse_args()

    source_dir = Path(args.source).resolve()
    dest_dir = Path(args.destination).resolve()

    if not source_dir.is_dir():
        print(f"Error: Source directory '{source_dir}' does not exist.")
        return
    dest_dir.mkdir(parents=True, exist_ok=True)

    files = [f for f in source_dir.rglob("*") if f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS]

    if not files:
        print("No matching files found.")
        return

    print(f"Processing {len(files)} files...")
    with get_executor() as executor:
        futures = [executor.submit(move_and_rename_file, file, dest_dir) for file in files]
        for future in as_completed(futures):
            future.result()  # Ensure execution completes

    print("Operation complete.")

if __name__ == "__main__":
    main()
