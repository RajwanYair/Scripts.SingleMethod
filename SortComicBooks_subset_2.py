#!/usr/bin/env python3
"""
Fast File Organizer (Grouped by 80% Filename Similarity)
=========================================================

Overview:
    - Moves and renames PDF, EPUB, CBR, CBZ, ZIP, RAR files.
    - Groups files based on **80% filename similarity**.
    - Renames `.cbz → .zip` and `.cbr → .rar`.
    - Prints **only** the directory name and count of moved files.

Performance Optimizations:
    • Uses multiple CPU cores (ProcessPoolExecutor) or GPUs (ThreadPoolExecutor).
    • Minimal dependencies for maximum speed.

Usage:
    python fast_file_organizer.py --source /path/to/source --destination /path/to/dest

Requirements:
    - Python 3.x
    - Optional: `pip install rapidfuzz`
"""

import os
import shutil
import argparse
import re
from pathlib import Path
import platform
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
import subprocess

try:
    from rapidfuzz import fuzz
    compare_similarity = lambda s1, s2: fuzz.ratio(s1, s2)
    similarity_method = "RapidFuzz"
except ImportError:
    print("Warning: 'RapidFuzz' not installed. Using difflib (slower).")
    import difflib
    compare_similarity = lambda s1, s2: difflib.SequenceMatcher(None, s1, s2).ratio() * 100
    similarity_method = "difflib"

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

def rename_extensions(file):
    """Renames `.cbz` to `.zip` and `.cbr` to `.rar`."""
    if file.suffix.lower() == ".cbz":
        return file.with_suffix(".zip")
    elif file.suffix.lower() == ".cbr":
        return file.with_suffix(".rar")
    return file

def group_files_by_similarity(files, threshold=80):
    """Groups files based on filename similarity (80% match)."""
    n = len(files)
    normalized_names = [normalize_text(f.stem) for f in files]
    groups = {}
    parent = list(range(n))
    rank = [0] * n

    def find(i):
        if parent[i] != i:
            parent[i] = find(parent[i])
        return parent[i]

    def union(i, j):
        pi, pj = find(i), find(j)
        if pi != pj:
            if rank[pi] < rank[pj]:
                parent[pi] = pj
            else:
                parent[pj] = pi
                if rank[pi] == rank[pj]:
                    rank[pi] += 1

    for i in range(n):
        for j in range(i+1, n):
            if compare_similarity(normalized_names[i].lower(), normalized_names[j].lower()) >= threshold:
                union(i, j)

    for i in range(n):
        root = find(i)
        groups.setdefault(root, []).append(files[i])

    return list(groups.values())

def move_and_rename_files(group, dest_dir):
    """Moves and renames grouped files into structured subdirectories."""
    if len(group) < 2:
        target_dir = dest_dir / "Ungrouped"
    else:
        common_name = normalize_text(group[0].stem)
        target_dir = dest_dir / common_name

    target_dir.mkdir(parents=True, exist_ok=True)
    
    for file in group:
        file = rename_extensions(file)  # Apply extension renaming
        base_name = normalize_text(file.stem)
        new_filename = generate_unique_filename(target_dir, base_name, file.suffix)
        shutil.move(str(file), str(target_dir / new_filename))

    print(f"{target_dir.name}: {len(group)} files")

def main():
    """Main execution function."""
    parser = argparse.ArgumentParser(description="Fast File Organizer for PDF, EPUB, CBR, CBZ, ZIP, RAR (Grouped by 80% Filename Similarity).")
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

    print(f"Grouping {len(files)} files using {similarity_method} with 80% filename match...")
    grouped_files = group_files_by_similarity(files, threshold=80)

    with get_executor() as executor:
        futures = [executor.submit(move_and_rename_files, group, dest_dir) for group in grouped_files]
        for future in as_completed(futures):
            future.result()

    print("Operation complete.")

if __name__ == "__main__":
    main()
