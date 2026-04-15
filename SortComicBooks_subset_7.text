#!/usr/bin/env python3
"""
Fast File Organizer – Word-Based Grouping Edition (Reduced) (v2.4.7 Reduced)
=============================================================================

Overview:
    This reduced-capability script processes files of type: PDF, EPUB, CBR, CBZ, ZIP, and RAR.
    Files are normalized (non-English text optionally translated, removal of leading numbers, spaces and
    special characters replaced by underscores, duplicate underscores collapsed) and then grouped by shared words
    (using fuzzy matching with an 80% similarity threshold). The group label is computed from the common words across
    the normalized filenames. Furthermore, if the group label starts with any of the following prefixes:

        "arhp_club_", "chapter_"

    that prefix is removed. Similarly, unwanted postfixes ("_epub", "_pdf", "_cbr", "_cbz") are omitted.
    If the refined label is purely numeric or empty, "Ungrouped" is used instead.

    Only groups with two or more files are processed (single-file groups are left in place).
    For each eligible group, the script moves the files into a subdirectory named after the refined group label.
    After all moves are complete, the source directory is scanned and any remaining empty directories are removed.

    Minimal output is printed to the screen that shows, for each processed group, the group (directory) name and the number
    of files moved. Additionally, progress updates are printed.

Performance Optimizations:
    • Parallel processing is used, with an executor chosen automatically based on available CPU cores and GPU detection:
      if GPU(s) are detected, a ThreadPoolExecutor is used; otherwise, a ProcessPoolExecutor is chosen.
    • The chosen configuration (worker type and count) is printed at startup.

Release Notes:
    • v1.0: Base recursive scanning and letter-based grouping; move mode.
    • v1.1: Added argparse and fuzzy grouping using RapidFuzz (difflib fallback).
    • v1.2: Extended file type support.
    • v1.3: Introduced normalization (including translation, leading-number removal, underscore cleanup).
    • v1.4: Added duplicate detection using MD5 (parallel).
    • v1.5: Added support for password removal (not used in this reduced version).
    • v1.6: Enhanced parallel processing and initial GPU detection.
    • v1.7: Skipped singleton groups.
    • v1.8: Introduced rename and decrypt modes (not used here).
    • v1.9: Added demo mode and extension-renaming options (not used here).
    • v2.0: Enhanced GPU detection for Nvidia, AMD, and Intel.
    • v2.1–v2.3: Extended Google Office support (not used here).
    • v2.4: Grouping now uses pre-normalized filenames.
    • v2.4.1: Added minimal progress updates.
    • v2.4.2: Introduced convert mode (not used here).
    • v2.4.3: Optimized executor selection based on available CPU cores and GPU detection.
    • v2.4.4: Updated grouping method to extract common words as group labels.
    • v2.4.5 Reduced: Removed groups whose computed label is only numeric; refined common word extraction.
    • v2.4.6 Reduced: Added conversion of .zip → .cbz and .rar → .cbr (if desired; not active in this version).
    • v2.4.7 Reduced: **New:** After moving files, empty directories in the source area are removed.

Usage Example:
    python fast_file_organizer.py --source /path/to/source --destination /path/to/dest

Requirements:
    - Python 3.x
    - Optional: rapidfuzz (pip install rapidfuzz)
    - No additional external dependencies are required for this reduced version.

For detailed help, run:
    python fast_file_organizer.py --help

Author:
    Generated via Copilot AI (iterative enhancements for clarity, performance, and ease-of-maintenance)
"""

import argparse
import hashlib

#################################
# IMPORTS & GLOBAL VARIABLES
#################################
import os
import platform
import re
import shutil
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from pathlib import Path

SUPPORTED_EXTENSIONS = {".pdf", ".epub", ".cbr", ".cbz", ".zip", ".rar"}


#################################
# GPU DETECTION (v2.0)
#################################
def detect_gpu():
    """
    Change Log (v2.0):
      - Added Nvidia detection via "nvidia-smi -L"
      - Added AMD detection via "rocm-smi" (and fallback to "lspci")
      - Added Intel detection via "wmic" (on Windows) or "lspci" (on Unix)

    Returns:
        tuple: (gpu_dict, gpu_enabled)
            - gpu_dict: Dictionary mapping vendor names to lists of detected GPU strings.
            - gpu_enabled: True if any GPU is detected.
    Also prints a performance benefit message.
    """
    gpus = {"Nvidia": [], "AMD": [], "Intel": []}
    try:
        output = subprocess.check_output(
            ["nvidia-smi", "-L"], stderr=subprocess.DEVNULL, universal_newlines=True
        )
        for line in output.splitlines():
            if line.strip():
                gpus["Nvidia"].append(line.strip())
    except Exception:
        pass
    try:
        output = subprocess.check_output(
            ["rocm-smi", "--showproductname"],
            stderr=subprocess.DEVNULL,
            universal_newlines=True,
        )
        for line in output.splitlines():
            if line.strip() and "GPU" in line:
                gpus["AMD"].append(line.strip())
    except Exception:
        try:
            output = subprocess.check_output(
                ["lspci"], stderr=subprocess.DEVNULL, universal_newlines=True
            )
            for line in output.splitlines():
                if "AMD/ATI" in line or "Advanced Micro Devices" in line:
                    gpus["AMD"].append(line.strip())
        except Exception:
            pass
    try:
        if platform.system() == "Windows":
            output = subprocess.check_output(
                ["wmic", "path", "win32_videocontroller", "get", "name"],
                stderr=subprocess.DEVNULL,
                universal_newlines=True,
            )
            for line in output.splitlines()[1:]:
                if line.strip() and "Intel" in line:
                    gpus["Intel"].append(line.strip())
        else:
            output = subprocess.check_output(
                ["lspci"], stderr=subprocess.DEVNULL, universal_newlines=True
            )
            for line in output.splitlines():
                if "Intel" in line and ("VGA" in line or "Display" in line):
                    gpus["Intel"].append(line.strip())
            gpus["Intel"] = list(set(gpus["Intel"]))
    except Exception:
        pass
    gpu_enabled = any(len(gpus[v]) > 0 for v in gpus)
    if gpu_enabled:
        print("GPU(s) detected:")
        for vendor in gpus:
            if gpus[vendor]:
                print(f"  {vendor}: {gpus[vendor]}")
        print(
            "Benefit: With available GPUs, RapidFuzz offers significant performance improvements over difflib."
        )
    else:
        print("No GPU detected. Using CPU-only processing (difflib may be slower).")
    return gpus, gpu_enabled


#################################
# FUZZY MATCHING (v1.1)
#################################
try:
    from rapidfuzz import fuzz

    compare_similarity = lambda s1, s2: fuzz.ratio(s1, s2)
    external_similarity = "RapidFuzz"
except ImportError:
    print("Warning: 'RapidFuzz' not installed. Using difflib (slower).")
    import difflib

    compare_similarity = (
        lambda s1, s2: difflib.SequenceMatcher(None, s1, s2).ratio() * 100
    )
    external_similarity = "difflib"

#################################
# TRANSLATION (v1.3)
#################################
try:
    from googletrans import Translator

    translator = Translator()
except ImportError:
    translator = None
    print("Warning: 'googletrans' not installed. (pip install googletrans==4.0.0-rc1)")


#################################
# EXECUTOR (v2.4.3)
#################################
def get_executor():
    """
    Change Log (v2.4.3): Selects optimal concurrent executor using available CPU cores and GPU detection.

    Returns:
        Executor instance.
    """
    cores = os.cpu_count() or 1
    _, gpu_enabled = detect_gpu()
    if gpu_enabled:
        executor = ThreadPoolExecutor(max_workers=cores)
        print(f"Using ThreadPoolExecutor with {cores} worker threads (GPU detected).")
    else:
        executor = ProcessPoolExecutor(max_workers=cores)
        print(
            f"Using ProcessPoolExecutor with {cores} worker processes (no GPU detected)."
        )
    return executor


#################################
# MD5 & DUPLICATE DETECTION (v1.4)
#################################
def compute_md5(file_path, chunk_size=4096):
    """
    Change Log (v1.4): Computes the MD5 checksum of a file.

    Inputs:
        file_path (Path): File path.
        chunk_size (int): Buffer size.

    Returns:
        str: MD5 hexadecimal digest.
    """
    hash_md5 = hashlib.md5()
    try:
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(chunk_size), b""):
                hash_md5.update(chunk)
    except Exception as e:
        print(f"Error computing MD5 for {file_path}: {e}")
        return ""
    return hash_md5.hexdigest()


def group_files_by_md5(files):
    """
    Change Log (v1.4): Groups files by MD5 hash.

    Inputs:
        files (list[Path]): List of file paths.

    Returns:
        dict: Mapping from MD5 string to lists of file Paths.
    """
    md5_dict = {}
    with get_executor() as executor:
        future_to_file = {executor.submit(compute_md5, f): f for f in files}
        for future in as_completed(future_to_file):
            file = future_to_file[future]
            md5 = future.result()
            if md5:
                md5_dict.setdefault(md5, []).append(f)
    return md5_dict


#################################
# NORMALIZATION & UNIQUE NAMING (v1.3, v2.2, v2.4)
#################################
def normalize_text(text):
    """
    Change Log (v1.3, v2.2, v2.4): Normalizes filenames by translating non-ASCII text,
    removing leading numbers, replacing spaces and special characters with underscores, and
    collapsing duplicate underscores.

    Inputs:
        text (str): Original filename (stem).

    Returns:
        str: Normalized string.
    """
    if not text.isascii() and translator:
        try:
            result = translator.translate(text, dest="en")
            text = result.text
        except Exception as e:
            print(f"Translation error for '{text}': {e}")
    text = re.sub(r"[ ~]", "_", text)
    text = "".join(c for c in text if c.isalnum() or c == "_")
    text = re.sub(r"_+", "_", text)
    text = re.sub(r"^\d+", "", text)
    while text and not text[0].isalpha():
        text = text[1:]
    text = text.rstrip("_")
    return text if text else "File"


def generate_unique_filename(target_dir, base, ext):
    """
    Change Log (v1.3): Generates a unique filename in the target directory.

    Inputs:
        target_dir (Path): Destination directory.
        base (str): Normalized base name.
        ext (str): File extension (including dot).

    Returns:
        str: Unique filename.
    """
    candidate = f"{base}{ext}"
    count = 1
    while (target_dir / candidate).exists():
        candidate = f"{base}_{count}{ext}"
        count += 1
    return candidate


#################################
# GROUPING: GET GROUP LABEL (Word-Based) & Refinement (v2.4.4, v2.4.5 Reduced)
#################################
def get_group_label(norm_names):
    """
    Change Log (v2.4.4, v2.4.5 Reduced): Creates a group label based on the intersection
    of words in all normalized filenames. Additionally, if the computed label starts with "c" followed by digits
    or with "chapter" followed by digits, that prefix is removed. Also, if the resulting label ends with '_epub', '_pdf', '_cbr', or '_cbz',
    those are removed. Finally, if the label is only numeric or empty, "Ungrouped" is returned.

    Inputs:
        norm_names (list[str]): List of normalized filename strings.

    Returns:
        str: The refined group label.
    """
    split_names = [name.split("_") for name in norm_names if name]
    if not split_names:
        return "Group"
    common_words = set(split_names[0])
    for words in split_names[1:]:
        common_words.intersection_update(set(words))
    common_ordered = [word for word in split_names[0] if word in common_words]
    group_label = "_".join(common_ordered) if common_ordered else split_names[0][0]

    # Remove unwanted prefixes.
    unwanted_prefixes = ["arhp_club_", "chapter_", "c_", "Chap_", "The_"]
    for prefix in unwanted_prefixes:
        if group_label.lower().startswith(prefix):
            group_label = group_label[len(prefix) :]
    # Remove unwanted postfixes.
    unwanted_postfixes = ["_epub", "_pdf", "_cbr", "_cbz"]
    for postfix in unwanted_postfixes:
        if group_label.lower().endswith(postfix):
            group_label = group_label[: -len(postfix)]
    if not any(ch.isalpha() for ch in group_label):
        return "Ungrouped"
    return group_label


#################################
# FUZZY GROUPING (v2.4 Enhanced)
#################################
def group_files_by_similarity(files, threshold=90):
    """
    Change Log (v2.4): Groups files by comparing their normalized filenames using a fuzzy threshold.
    Uses the normalized names for grouping based on an 80% similarity threshold.

    Inputs:
        files (list[Path]): List of file paths.
        threshold (int): Default is 80%.

    Returns:
        list of tuples: Each tuple is (list_of_files, list_of_normalized_names).
    """
    n = len(files)
    normalized_names = [normalize_text(f.stem) for f in files]
    parent = list(range(n))
    rank = [0] * n

    def find(i):
        if parent[i] != i:
            parent[i] = find(parent[i])
        return parent[i]

    def union(i, j):
        pi, pj = find(i), find(j)
        if pi == pj:
            return
        if rank[pi] < rank[pj]:
            parent[pi] = pj
        else:
            parent[pj] = pi
            if rank[pi] == rank[pj]:
                rank[pi] += 1

    for i in range(n):
        for j in range(i + 1, n):
            sim = compare_similarity(
                normalized_names[i].lower(), normalized_names[j].lower()
            )
            if sim >= threshold:
                union(i, j)

    groups = {}
    for i in range(n):
        root = find(i)
        groups.setdefault(root, []).append(files[i])
    grouped_norm_names = {}
    for i, name in enumerate(normalized_names):
        root = find(i)
        grouped_norm_names.setdefault(root, []).append(name)
    result = []
    for root in groups:
        result.append((groups[root], grouped_norm_names[root]))
    return result


#################################
# PROCESSING EACH GROUP (Reduced - Move & Rename Only)
#################################
def process_group(group_tuple, dest_dir):
    """
    Change Log (v2.4.5 Reduced): Processes a group of files (if group size >=2). The group label is computed by
    extracting common words from the normalized filenames and refining it by removing specified unwanted prefixes
    and postfixes. Groups with only numerical labels are converted to "Ungrouped". The files in the group are moved into a
    subdirectory named after the refined group label. Only the subdirectory name and the count of files moved is printed.

    Inputs:
        group_tuple (tuple): (list_of_files, list_of_normalized_names)
        dest_dir (Path): Destination directory.

    Returns:
        str: Minimal summary string in the format "<Group Label>: <count> files moved".
    """
    files, norm_names = group_tuple
    if len(files) < 2:
        return ""
    group_label = get_group_label(norm_names)
    group_label = normalize_text(group_label)
    target_dir = dest_dir / group_label
    target_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    for file in files:
        new_filename = generate_unique_filename(
            target_dir, normalize_text(file.stem), file.suffix
        )
        shutil.move(str(file), str(target_dir / new_filename))
        count += 1
    return f"{group_label}: {count} files moved"


#################################
# REMOVE EMPTY DIRECTORIES
#################################
def remove_empty_directories(src_dir):
    """
    Recursively removes empty directories from the src_dir.

    Change Log (v2.4.7): Added to clean-up source directories after moving files.

    Inputs:
        src_dir (Path): The source directory from which empty folders will be removed.
    """
    # Walk the directory tree in bottom-up order.
    for root, dirs, files in os.walk(src_dir, topdown=False):
        for dir_name in dirs:
            dir_path = Path(root) / dir_name
            try:
                # Remove directory if empty.
                if not any(dir_path.iterdir()):
                    dir_path.rmdir()
                    print(f"Removed empty directory: {dir_path}")
            except Exception as e:
                print(f"Error removing directory {dir_path}: {e}")


#################################
# MAIN FUNCTION
#################################
def main():
    """
    Main entry point:
      - Parses command-line arguments (--source and --destination).
      - Recursively gathers files of supported types from the source directory.
      - Normalizes filenames and groups them by shared words (80% similarity threshold).
      - Only processes groups with at least 2 files.
      - Moves files into subdirectories named after the refined group labels.
      - Prints the group directory name and the count of files moved for each group.
      - After processing, removes any empty directories from the source directory.

    Command-line options:
         --source       : Source directory.
         --destination  : Destination directory for organized files.
    """
    parser = argparse.ArgumentParser(
        description="Fast File Organizer (Reduced): Move & rename PDF, EPUB, CBR, CBZ, ZIP, and RAR files grouped by shared words (80% similarity)."
    )
    parser.add_argument(
        "--source", type=str, required=True, help="Source directory containing files."
    )
    parser.add_argument(
        "--destination",
        type=str,
        required=True,
        help="Destination directory for organized files.",
    )
    args = parser.parse_args()

    source_dir = Path(args.source).resolve()
    dest_dir = Path(args.destination).resolve()

    if not source_dir.is_dir():
        print(f"Error: Source directory '{source_dir}' does not exist.")
        return
    dest_dir.mkdir(parents=True, exist_ok=True)

    files = [
        f
        for f in source_dir.rglob("*")
        if f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS
    ]
    if not files:
        print("No matching files found.")
        return
    print(f"Found {len(files)} files to process.")

    print(f"Grouping files using {external_similarity} (90% similarity)...")
    groups = group_files_by_similarity(files, threshold=90)
    print(f"Formed {len(groups)} groups in total.")

    groups = [group for group in groups if len(group[0]) >= 2]
    print(f"Processing {len(groups)} groups (ignoring singleton groups).")

    executor = get_executor()
    futures = [executor.submit(process_group, group, dest_dir) for group in groups]
    total_groups = len(futures)
    processed = 0
    for future in as_completed(futures):
        processed += 1
        result = future.result()
        if result:
            print(f"Processed: {result}")
        print(f"Progress: Processed group {processed}/{total_groups}")
    executor.shutdown()

    print("Removing empty directories from source...")
    remove_empty_directories(source_dir)

    print("Operation complete.")


if __name__ == "__main__":
    main()
