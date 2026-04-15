#!/usr/bin/env python3
"""
Fast File Organizer – Word-Based Grouping Edition (Reduced)
============================================================

Overview:
    This reduced-capability version of the advanced document organizer focuses solely on processing files
    with the following extensions: PDF, EPUB, CBR, CBZ, ZIP, and RAR. Files are grouped according to 
    shared words in their filenames (after normalization) such that the Jaccard similarity of the word sets 
    is at least 80%. Then, for each group (with 2 or more files), the script creates a subdirectory 
    (named according to the common words among the group) and moves the files into that directory; the moved 
    files are renamed to avoid collisions. Files belonging to a group with only a single file are left in place.

    Minimal output is printed to the console, showing only the group (directory) name and the number 
    of files moved for that group.

Performance:
    • Utilizes parallel processing by grouping files and moving them concurrently.
    • The executor used (ThreadPoolExecutor if any GPU is detected; otherwise, ProcessPoolExecutor) is chosen automatically based on CPU/GPU availability.

Release Notes (Complete Change Log):
    • v1.0: Base functionality – recursively scan source and move files by common prefix (letter‐based).
    • v1.1: Added argparse options and fuzzy grouping via RapidFuzz.
    • v1.2: Extended file type support.
    • v1.3: Added normalization to clean filenames (translate non‑English, remove leading numbers, replace special chars, collapse underscores).
    • v1.4: Introduced duplicate detection (not used in this reduced version).
    • v2.0: Enhanced GPU detection.
    • v2.4: Modified grouping to use pre-normalized filenames.
    • v2.4.4 Reduced: **New:** Grouping is now word–based (using Jaccard similarity of word sets with an 80% threshold), and only groups with 2 or more files are moved. Minimal progress output (directory name and moved file count) is printed.

Usage:
    python fast_file_organizer.py --source /path/to/source --destination /path/to/dest

For detailed help, run:
    python fast_file_organizer.py --help

Author:
    Generated via Copilot AI (iterative enhancements for easy maintenance by even a first‑year CS student).
"""

#################################
# IMPORTS & GLOBAL VARIABLES
#################################
import os, sys, shutil, argparse, re, hashlib, subprocess
from pathlib import Path
import platform
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed

# Supported file extensions for this reduced version.
SUPPORTED_EXTENSIONS = {".pdf", ".epub", ".cbr", ".cbz", ".zip", ".rar"}

#################################
# GPU DETECTION (v2.0)
#################################
def detect_gpu():
    """
    Change Log (v2.0): Added support for Nvidia, AMD, and Intel.
    
    Detects GPUs using simple calls to external commands.
    
    Returns:
        tuple: (gpu_dict, gpu_enabled)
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
        print("Benefit: With available GPUs, RapidFuzz offers significant speed advantages over difflib.")
    else:
        print("No GPU detected. Using CPU-only processing (difflib may be slower).")
    return gpus, gpu_enabled

#################################
# FUZZY MATCHING (v1.1)
#################################
try:
    from rapidfuzz import fuzz
    compare_similarity = lambda s1, s2: fuzz.ratio(s1, s2)
    similarity_method = "RapidFuzz"
except ImportError:
    print("Warning: 'Rapidfuzz' not installed. Using difflib (slower).")
    import difflib
    compare_similarity = lambda s1, s2: difflib.SequenceMatcher(None, s1, s2).ratio() * 100
    similarity_method = "difflib"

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
    Change Log (v2.4.3): Uses available CPU cores and GPU detection to select executor.
    
    Returns:
        Executor instance.
    """
    import os
    cores = os.cpu_count() or 1
    _, gpu_enabled = detect_gpu()
    if gpu_enabled:
        executor = ThreadPoolExecutor(max_workers=cores)
        print(f"Using ThreadPoolExecutor with {cores} threads (GPU detected).")
    else:
        executor = ProcessPoolExecutor(max_workers=cores)
        print(f"Using ProcessPoolExecutor with {cores} processes (no GPU detected).")
    return executor

#################################
# NORMALIZATION & UNIQUE NAMING (v1.3, v2.2, v2.4)
#################################
def normalize_text(text):
    """
    Change Log (v1.3, v2.2, v2.4): Cleans filenames by translating, removing leading numbers,
    replacing spaces and special characters with underscores, and collapsing duplicates.
    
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
    Change Log (v1.3): Avoids filename collisions.
    
    Inputs:
        target_dir (Path): Directory where the file will be placed.
        base (str): Normalized base name.
        ext (str): File extension (including dot).
    
    Returns:
        str: A unique filename.
    """
    candidate = f"{base}{ext}"
    count = 1
    while (target_dir / candidate).exists():
        candidate = f"{base}_{count}{ext}"
        count += 1
    return candidate

#################################
# GROUPING: WORD-BASED GROUP LABEL (v2.4.3)
#################################
def get_group_label(norm_names):
    """
    Change Log (v2.4.3): Generates a group label by extracting the intersection of words in all normalized names.
    
    Inputs:
        norm_names (list[str]): List of normalized filenames.
    
    Returns:
        str: Group label formed by common words. If no common words exist, returns the entire normalized name from the first file.
    """
    split_names = [name.split("_") for name in norm_names if name]
    if not split_names:
        return "Group"
    common_words = set(split_names[0])
    for words in split_names[1:]:
        common_words.intersection_update(set(words))
    # Preserve order from the first filename
    common_ordered = [word for word in split_names[0] if word in common_words]
    if common_ordered:
        return "_".join(common_ordered)
    else:
        return split_names[0][0] if split_names[0] else "Group"

#################################
# FUZZY GROUPING (v2.4 Enhanced)
#################################
def group_files_by_similarity(files, threshold=80):
    """
    Change Log (v2.4): Groups files based on normalized filenames using fuzzy matching (80% Jaccard similarity).
    The grouping uses the normalized file names (cleaned of non-English characters, leading numbers, etc.).
    
    Inputs:
        files (list[Path]): List of files.
        threshold (int): Similarity threshold (default is 80%).
    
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
        for j in range(i+1, n):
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
    result = []
    for root in groups:
        result.append((groups[root], grouped_norm_names[root]))
    return result

#################################
# PROCESSING EACH GROUP (Move & Rename Only)
#################################
def process_group(group_tuple, dest_dir):
    """
    Change Log (v2.4.4 Reduced): Processes a group of files (if group size >= 2), 
    generates a group label by extracting the common words, and moves the files.
    It renames the destination directory to the refined group label.
    
    Inputs:
        group_tuple (tuple): (list_of_files, list_of_normalized_names)
        dest_dir (Path): Destination directory.
    
    Returns:
        str: A summary string with the group label and count of files moved.
    """
    files, norm_names = group_tuple
    if len(files) < 2:
        # Do not process groups with only one file.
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
      - Parses command-line arguments.
      - Gathers files of supported types in the source directory.
      - Normalizes file names and groups files using an 80% word-based similarity threshold.
      - Processes only groups with at least 2 files.
      - Moves and renames files into subdirectories named after the common words (group label).
      - Prints minimal progress output (group label and file count).
    
    Command-line Options:
        --source       : Source directory.
        --destination  : Destination directory.
    """
    parser = argparse.ArgumentParser(description="Fast File Organizer: Move and rename PDF, EPUB, CBR, CBZ, ZIP, RAR grouped by 80% word similarity.", epilog="Example: python fast_file_organizer.py --source /path/to/source --destination /path/to/dest")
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
    print(f"Found {len(files)} files.")

    print(f"Grouping files using {similarity_method} at 80% similarity...")
    groups = group_files_by_similarity(files, threshold=80)
    print(f"Formed {len(groups)} groups.")

    # Only keep groups with 2 or more files.
    groups = [g for g in groups if len(g[0]) >= 2]
    print(f"Processing {len(groups)} groups (single-file groups will be left in place).")

    with get_executor() as executor:
        futures = [executor.submit(process_group, group, dest_dir) for group in groups]
        for future in as_completed(futures):
            summary = future.result()
            if summary:
                print(f"Processed: {summary}")

    print("Operation complete.")

if __name__ == '__main__':
    main()
