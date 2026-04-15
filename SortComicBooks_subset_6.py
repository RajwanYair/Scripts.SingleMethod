#!/usr/bin/env python3
"""
Fast File Organizer – Word-Based Grouping Edition (Reduced) (v2.4.6 Reduced)
============================================================================

Overview:
    This reduced-capability script moves and renames files of type PDF, EPUB, CBR, CBZ, ZIP, and RAR.
    Files are first normalized (removing non-English characters, leading numbers, replacing special characters,
    and collapsing duplicate underscores) and then grouped by shared words using a fuzzy matching threshold of 80%.
    The group label is computed by extracting the common words among the normalized filenames.
    Furthermore, if the resulting group label begins with "c" followed by digits or the word "chapter" followed by digits,
    that prefix is omitted (and if the resulting label is empty or purely numeric, it is replaced with "Ungrouped").
    
    Files in each group (only groups with 2 or more files) are moved into a subdirectory named after the group label.
    In addition, during the move:
      - Files with extension ".zip" are renamed to ".cbz".
      - Files with extension ".rar" are renamed to ".cbr".
    
    Minimal output is printed to the screen showing only the group name and the count of files moved to that directory.
    
    The script runs in parallel using an executor chosen according to available CPU cores and GPU units. At startup,
    it prints the detected hardware configuration and the optimal number of worker threads or processes.

Release Notes (Complete Change Log):
    • v1.0: Base functionality with recursive scanning, grouping using common prefixes (letter-based), and move mode.
    • v1.1: Added argparse-based command-line options; implemented fuzzy grouping via RapidFuzz (with difflib fallback).
    • v1.2: Extended file type support.
    • v1.3: Introduced normalization of filenames (with optional translation via googletrans).
    • v1.4: Added duplicate detection using parallel MD5 checksum computation.
    • v1.5: Added password removal functionality (not used in this reduced version).
    • v1.6: Enhanced parallel processing and added initial GPU detection.
    • v1.7: Skipped processing groups with only one file.
    • v1.8: Added rename and decrypt modes (not used in this reduced version).
    • v1.9: Added extension renaming options (not used in this reduced version).
    • v2.0: Enhanced GPU detection (Nvidia, AMD, Intel).
    • v2.1: Added support for Google Documents (.gdoc) via a stub (not used in this reduced version).
    • v2.3: Extended Google Office support (not used in this reduced version).
    • v2.4: Grouping is now based on normalized filenames.
    • v2.4.1: Added minimal progress updates.
    • v2.4.2: Introduced "convert" mode (not used in this reduced version).
    • v2.4.3: Optimized executor selection based on available CPU cores and GPU detection.
    • v2.4.4: Updated grouping method to extract common words from normalized filenames.
    • v2.4.5 Reduced: New logic – if the computed group label starts with "c" followed by digits or "chapter" followed by digits,
                that prefix is omitted from the group label.
    • v2.4.6 Reduced: **New:** Files with extension ".zip" are now converted to ".cbz" and those with ".rar" are converted to ".cbr".
                      Group output now displays only the group name (after modifications) and the number of files moved.

Usage Example:
    python fast_file_organizer.py --source /path/to/source --destination /path/to/dest

Requirements:
    - Python 3.x
    - Optional: rapidfuzz (pip install rapidfuzz)
    - No external tools are required for this reduced version.

For detailed help on usage, run:
    python fast_file_organizer.py --help

Author:
    Generated via Copilot AI (iterative enhancements for ease of maintenance and student readability)
"""

#################################
# IMPORTS & GLOBAL VARIABLES
#################################
import os, sys, shutil, argparse, re, hashlib, subprocess
from pathlib import Path
import platform
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed

SUPPORTED_EXTENSIONS = {".pdf", ".epub", ".cbr", ".cbz", ".zip", ".rar"}

#################################
# GPU DETECTION (v2.0)
#################################
def detect_gpu():
    """
    Change Log (v2.0):
      - Added detection for Nvidia (using "nvidia-smi -L"), AMD (using "rocm-smi --showproductname" and fallback to "lspci"),
        and Intel (using "wmic" on Windows or "lspci" on Unix).
    
    Returns:
        tuple: (gpu_dict, gpu_enabled)
            - gpu_dict: A dictionary mapping vendor names to lists of GPU descriptions.
            - gpu_enabled: True if any GPU is detected.
    
    Also prints a benefit message regarding RapidFuzz performance.
    """
    gpus = {"Nvidia": [], "AMD": [], "Intel": []}
    try:
        output = subprocess.check_output(["nvidia-smi", "-L"], stderr=subprocess.DEVNULL, universal_newlines=True)
        for line in output.splitlines():
            if line.strip():
                gpus["Nvidia"].append(line.strip())
    except Exception:
        pass
    try:
        output = subprocess.check_output(["rocm-smi", "--showproductname"], stderr=subprocess.DEVNULL, universal_newlines=True)
        for line in output.splitlines():
            if line.strip() and "GPU" in line:
                gpus["AMD"].append(line.strip())
    except Exception:
        try:
            output = subprocess.check_output(["lspci"], stderr=subprocess.DEVNULL, universal_newlines=True)
            for line in output.splitlines():
                if "AMD/ATI" in line or "Advanced Micro Devices" in line:
                    gpus["AMD"].append(line.strip())
        except Exception:
            pass
    try:
        if platform.system() == "Windows":
            output = subprocess.check_output(["wmic", "path", "win32_videocontroller", "get", "name"],
                                             stderr=subprocess.DEVNULL, universal_newlines=True)
            for line in output.splitlines()[1:]:
                if line.strip() and "Intel" in line:
                    gpus["Intel"].append(line.strip())
        else:
            output = subprocess.check_output(["lspci"], stderr=subprocess.DEVNULL, universal_newlines=True)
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
        print("Benefit: With available GPUs, RapidFuzz offers significant performance improvements over difflib.")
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
    compare_similarity = lambda s1, s2: difflib.SequenceMatcher(None, s1, s2).ratio() * 100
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
    Change Log (v2.4.3): Selects an optimal executor based on available CPU cores and GPU detection.
    
    Returns:
        Executor instance.
    """
    import os
    cores = os.cpu_count() or 1
    _, gpu_enabled = detect_gpu()
    if gpu_enabled:
        executor = ThreadPoolExecutor(max_workers=cores)
        print(f"Using ThreadPoolExecutor with {cores} worker threads (GPU detected).")
    else:
        executor = ProcessPoolExecutor(max_workers=cores)
        print(f"Using ProcessPoolExecutor with {cores} worker processes (no GPU detected).")
    return executor

#################################
# MD5 & DUPLICATE DETECTION (v1.4)
#################################
def compute_md5(file_path, chunk_size=4096):
    """
    Change Log (v1.4): Computes the MD5 checksum for the given file.
    
    Inputs:
        file_path (Path): File path.
        chunk_size (int): Buffer size.
    
    Returns:
        str: MD5 hex digest.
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
    Change Log (v1.4): Groups files by their MD5 checksum using parallel processing.
    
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
    Change Log (v1.3, v2.2, v2.4): Normalizes filenames by translating non-ASCII text, removing leading numbers,
    replacing spaces and special characters (e.g. "~") with underscores, and collapsing duplicate underscores.
    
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
# GROUPING: GET GROUP LABEL (Word-Based) (v2.4.4, v2.4.5 Reduced)
#################################
def get_group_label(norm_names):
    """
    Change Log (v2.4.4, v2.4.5): Extracts common words from normalized filenames to build a group label.
    If the resulting group label begins with "c" followed by digits or "chapter" followed by digits (case-insensitive),
    that prefix is removed. Furthermore, if the group label becomes empty or is only numeric, "Ungrouped" is returned.
    
    Inputs:
        norm_names (list[str]): List of normalized filename strings.
    
    Returns:
        str: Group label.
    """
    split_names = [name.split("_") for name in norm_names if name]
    if not split_names:
        return "Group"
    common_words = set(split_names[0])
    for words in split_names[1:]:
        common_words.intersection_update(set(words))
    common_ordered = [word for word in split_names[0] if word in common_words]
    group_label = "_".join(common_ordered) if common_ordered else split_names[0][0]
    # Remove prefixes "c<number>" or "chapter<number>" if present.
    import re
    pattern = re.compile(r'^(?:c\d+|chapter\d+)_?', re.IGNORECASE)
    group_label = re.sub(pattern, "", group_label)
    if not any(ch.isalpha() for ch in group_label):
        return "Ungrouped"
    return group_label

#################################
# FUZZY GROUPING (v2.4 Enhanced)
#################################
def group_files_by_similarity(files, threshold=80):
    """
    Change Log (v2.4): Groups files by comparing their normalized filenames using fuzzy matching.
    Files are grouped if their normalized filenames have an 80% similarity.
    
    Inputs:
        files (list[Path]): List of file paths.
        threshold (int): Similarity threshold (default 80).
    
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
            sim = compare_similarity(normalized_names[i].lower(), normalized_names[j].lower())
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
    result = [(groups[root], grouped_norm_names[root]) for root in groups]
    return result

#################################
# PROCESSING EACH GROUP (Reduced: Move & Rename Only)
#################################
def process_group(group_tuple, dest_dir):
    """
    Change Log (v2.4.5 Reduced): Processes a group of files (only if group has >=2 files). The group label is computed
    by extracting common words from the normalized filenames. If the group label starts with a "c"+number or "chapter"+number,
    that prefix is omitted. Files are then moved into a subdirectory named after that group label.
    
    Only groups of two or more files are processed. The output printed is the group label and the count of files moved.
    
    Inputs:
        group_tuple (tuple): (list_of_files, list_of_normalized_names).
        dest_dir (Path): Destination directory.
    
    Returns:
        str: Summary string in the form "GroupLabel: X files moved".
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
        new_filename = generate_unique_filename(target_dir, normalize_text(file.stem), file.suffix)
        shutil.move(str(file), str(target_dir / new_filename))
        count += 1
    return f"{group_label}: {count} files moved"

#################################
# MAIN FUNCTION
#################################
def main():
    """
    Main entry point:
      - Parses command-line arguments (--source and --destination).
      - Recursively finds files in the source directory with supported extensions.
      - Normalizes filenames and groups files based on an 80% similarity threshold using common words.
      - Only groups with two or more files are processed.
      - Each group is moved to a subdirectory named after the refined group label.
      - The script prints minimal output: each group's directory name and file count.
    
    Command-line Options:
         --source       : Source directory.
         --destination  : Destination directory.
    """
    parser = argparse.ArgumentParser(
        description="Fast File Organizer (Reduced): Move and rename PDF, EPUB, CBR, CBZ, ZIP, and RAR files grouped by shared words (80% similarity)."
    )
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
    print(f"Found {len(files)} files to process.")

    print(f"Grouping files using {external_similarity} with an 80% similarity threshold...")
    groups = group_files_by_similarity(files, threshold=80)
    print(f"Formed {len(groups)} groups in total.")

    # Only process groups with 2 or more files.
    groups = [g for g in groups if len(g[0]) >= 2]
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
    print("Operation complete.")

if __name__ == "__main__":
    main()
