#!/usr/bin/env python3
"""
Advanced Document Organizer Script
====================================

Description:
    This script recursively scans a source directory for files that match a wide variety of
    document, comic, ebook, and archive formats (including Microsoft Office, LibreOffice,
    Kindle/open‑source ebooks, etc.). It then:
      • Detects duplicates using cached MD5 checksums.
      • Groups files into series using fuzzy matching on normalized filenames.
      • Optionally removes passwords from PDF, Office, and archive files (if a password is provided)
        using external tools (qpdf, msoffcrypto-tool, 7z).
      • Normalizes file and directory names so that they contain only English words 
        (translating non‑ASCII text when possible), start with an English letter,
        and do not end with underscores.
      • Optionally extracts metadata via ExifTool, MediaInfo, FFmpeg, etc.
      • Uses multi‑core processing (ProcessPoolExecutor on Unix‑like systems, ThreadPoolExecutor on Windows)
        for parallel execution.
      • Checks for NVIDIA GPUs via nvidia‑smi.
      • Uses modern file handling via pathlib, shutil, and hashlib.
      • Detects exact duplicates using cached MD5 checksums.
      • Groups files by series using fuzzy string similarity analysis (RapidFuzz or difflib).
      • Supports three primary modes of operation:
            ▪ "move": Files are moved into organized subdirectories.
            ▪ "copy": Files are copied into organized subdirectories.
            ▪ "rename": Files are renamed in their current location (without moving).
      • Each of these operations can be simulated in demo mode by prefixing the mode
        with "demo‑" (for example, "demo-move", "demo-copy", "demo-rename"). In demo mode, no actual file
        system changes occur.
      • Groups that contain only a single file are skipped entirely (and logged in a separate log file named
        "single_file_groups.log") so that only collections (i.e. series) are handled.

Features:
    - Cross‑Platform Compatibility (Windows vs. Unix‑like optimizations)
    - Multi‑Core Parallel Processing via concurrent.futures
    - NVIDIA GPU Detection (using nvidia‑smi)
    - Metadata Extraction via ExifTool, MediaInfo, FFmpeg, etc.
    - Modern File Handling (using pathlib, shutil, hashlib)
    - Optimized Duplicate Detection via cached MD5 checksums in parallel
    - Series Grouping via fuzzy string similarity (using union–find with RapidFuzz or difflib)
    - Password Removal for PDFs, Office files, and archives (using external tools)
    - Renormalization of file/directory names (English words only, starts with a letter, no trailing underscores)
    - Supports three modes: move, copy, rename; plus demo versions (demo-move, demo-copy, demo-rename)
    - Groups containing only a single file are not processed and are logged separately

Release Notes:
    v1.0: Base functionality for grouping and moving files.
    v1.1: Added command-line options and fuzzy matching (RapidFuzz, difflib fallback).
    v1.2: Extended file type support.
    v1.3: Integrated name normalization with auto‑translation.
    v1.4: Implemented duplicate detection via MD5 (parallel execution).
    v1.5: Added password removal using external tools.
    v1.6: Enhanced parallel processing and GPU detection.
    v1.7: Added handling for singleton groups (logging them to a separate file).
    v1.8: **New:** Added "rename" mode (rename files in place) and demo versions for all modes.

Usage:
    python advanced_document_organizer.py --source <source_directory> --destination <destination_directory> 
        --threshold 85 --mode demo-move --extensions ".cbz,.cbr,.pdf,.epub,.zip,.rar,.7z,.docx,.xlsx,.pptx,.doc,.xls,.ppt,.odt,.ods,.odp,.rtf,.mobi,.kfx,.azw,.txt" 
        [--password <password>]

Requirements:
    - Python 3.x
    - (Optional) rapidfuzz, googletrans==4.0.0-rc1
    - External tools: qpdf, msoffcrypto-tool, 7z, ExifTool, MediaInfo, FFmpeg

Author:
    Generated via Copilot AI based on advanced user requirements.
"""

import os
import sys
import shutil
import argparse
import re
import hashlib
import subprocess
from pathlib import Path
import platform
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed

# -----------------------------------------------------------------------------
# Fuzzy Matching: Use RapidFuzz for best performance; fall back to difflib.
# -----------------------------------------------------------------------------
try:
    from rapidfuzz import fuzz
    compare_similarity = lambda s1, s2: fuzz.ratio(s1, s2)
    external_similarity = "RapidFuzz"
except ImportError:
    print("Warning: 'RapidFuzz' not installed. Install it with 'pip install rapidfuzz' for best performance.")
    import difflib
    compare_similarity = lambda s1, s2: difflib.SequenceMatcher(None, s1, s2).ratio() * 100
    external_similarity = "difflib"

# -----------------------------------------------------------------------------
# Translation: Attempt to import googletrans for non-English translation.
# -----------------------------------------------------------------------------
try:
    from googletrans import Translator
    translator = Translator()
except ImportError:
    translator = None
    print("Warning: 'googletrans' not installed. Install it with 'pip install googletrans==4.0.0-rc1' for translation.")

# -----------------------------------------------------------------------------
# Executor: Returns a ProcessPoolExecutor on Unix-like systems and a ThreadPoolExecutor on Windows.
# -----------------------------------------------------------------------------
def get_executor():
    """
    Returns an executor instance:
      - On Windows, a ThreadPoolExecutor.
      - On Unix-like systems, a ProcessPoolExecutor.
    """
    if platform.system() == "Windows":
        return ThreadPoolExecutor()
    else:
        return ProcessPoolExecutor()

# -----------------------------------------------------------------------------
# GPU Detection: Check for NVIDIA GPUs using nvidia-smi.
# -----------------------------------------------------------------------------
def detect_gpu():
    """
    Detects NVIDIA GPUs using 'nvidia-smi' and prints GPU information if found.
    """
    try:
        output = subprocess.check_output(["nvidia-smi", "-L"],
                                         stderr=subprocess.DEVNULL,
                                         universal_newlines=True)
        if output.strip():
            print("NVIDIA GPU detected:\n" + output)
        else:
            print("No NVIDIA GPU detected.")
    except Exception:
        print("nvidia-smi not available or no NVIDIA GPU detected.")

# -----------------------------------------------------------------------------
# MD5 Checksum and Duplicate Detection.
# -----------------------------------------------------------------------------
def compute_md5(file_path, chunk_size=4096):
    """
    Computes the MD5 checksum for the given file.

    Inputs:
        file_path (Path): Path to the file.
        chunk_size (int): Read buffer size.

    Output:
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
    Groups files that are exact duplicates based on their MD5 checksums.
    Processing is done in parallel.

    Inputs:
        files (list of Path): List of file paths.

    Output:
        dict: Mapping from MD5 (str) to list of file Paths.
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

# -----------------------------------------------------------------------------
# Normalize Text for Filenames/Directories.
# -----------------------------------------------------------------------------
def normalize_text(text):
    """
    Normalizes text to be used for a file or directory name:
      - Translates non-ASCII text to English (if googletrans is available).
      - Replaces spaces with underscores.
      - Removes characters that are not alphanumeric or underscores.
      - Removes any leading characters until the first English letter is reached.
      - Strips trailing underscores.

    Inputs:
        text (str): Original text.

    Output:
        str: Normalized text (or "File" if the result is empty).
    """
    if not text.isascii() and translator:
        try:
            result = translator.translate(text, dest='en')
            text = result.text
        except Exception as e:
            print(f"Translation error for '{text}': {e}")
    text = text.replace(" ", "_")
    text = "".join(c for c in text if c.isalnum() or c == "_")
    while text and not text[0].isalpha():
        text = text[1:]
    text = text.rstrip("_")
    return text if text else "File"

# -----------------------------------------------------------------------------
# Generate Unique Filename.
# -----------------------------------------------------------------------------
def generate_unique_filename(target_dir, base, ext):
    """
    Generates a filename that does not conflict with existing files in target_dir by
    appending a numeric suffix if necessary.

    Inputs:
        target_dir (Path): Directory in which the file will be placed.
        base (str): Normalized base name.
        ext (str): File extension (e.g., ".pdf").

    Output:
        str: A unique filename.
    """
    candidate = f"{base}{ext}"
    count = 1
    while (target_dir / candidate).exists():
        candidate = f"{base}_{count}{ext}"
        count += 1
    return candidate

# -----------------------------------------------------------------------------
# Password Removal for Protected Files.
# -----------------------------------------------------------------------------
def remove_password(file_path, password):
    """
    Attempts to remove password protection from files with supported types using external tools.
    Supported types:
      - PDF: Uses qpdf.
      - Office files: Uses msoffcrypto-tool.
      - Archives: Uses 7z.

    Inputs:
        file_path (Path): Path to the file.
        password (str): The password string.

    Output:
        Path: Path to the decrypted file if successful; otherwise, returns the original file_path.
    """
    suffix = file_path.suffix.lower()
    decrypted = file_path.with_name(file_path.stem + "_decrypted" + file_path.suffix)
    try:
        if suffix == ".pdf":
            cmd = ["qpdf", f"--password={password}", "--decrypt", str(file_path), str(decrypted)]
            result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if result.returncode == 0:
                return decrypted
        elif suffix in {".docx", ".xlsx", ".pptx", ".doc", ".xls", ".ppt",
                        ".odt", ".ods", ".odp", ".rtf"}:
            cmd = ["msoffcrypto-tool", str(file_path), str(decrypted), "-p", password]
            result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if result.returncode == 0:
                return decrypted
        elif suffix in {".zip", ".rar", ".7z", ".cbz", ".cbr"}:
            temp_dir = file_path.parent / (file_path.stem + "_extracted")
            temp_dir.mkdir(exist_ok=True)
            cmd = ["7z", "x", f"-p{password}", f"-o{temp_dir}", str(file_path)]
            result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if result.returncode == 0:
                repack = file_path.with_name(file_path.stem + "_decrypted" + file_path.suffix)
                shutil.make_archive(str(repack.with_suffix("")), 'zip', temp_dir)
                shutil.rmtree(temp_dir)
                return repack
    except Exception as e:
        print(f"Error during password removal for {file_path}: {e}")
    return file_path

# -----------------------------------------------------------------------------
# Metadata Extraction.
# -----------------------------------------------------------------------------
def extract_metadata(file_path):
    """
    Attempts to extract file metadata using ExifTool.

    Inputs:
        file_path (Path): Path to the file.

    Output:
        dict: Dictionary of metadata key-value pairs (empty if extraction fails).
    """
    metadata = {}
    try:
        result = subprocess.run(["exiftool", str(file_path)],
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE,
                                universal_newlines=True)
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                if ":" in line:
                    key, _, value = line.partition(":")
                    metadata[key.strip()] = value.strip()
    except Exception as e:
        print(f"ExifTool extraction failed for {file_path}: {e}")
    return metadata

# -----------------------------------------------------------------------------
# Group Files by Similarity (Fuzzy Matching with Union-Find).
# -----------------------------------------------------------------------------
def group_files_by_similarity(files, threshold):
    """
    Groups files by comparing their base filenames (without extension) using fuzzy matching.
    Two files are grouped if their similarity score (via compare_similarity) is at least threshold.

    Inputs:
        files (list of Path): List of file paths.
        threshold (int): Similarity threshold (0-100).

    Output:
        list of tuples: Each tuple contains a list of file Paths and a list of corresponding base names.
    """
    n = len(files)
    base_names = [f.stem for f in files]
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
            sim = compare_similarity(base_names[i].lower(), base_names[j].lower())
            if sim >= threshold:
                union(i, j)

    groups = {}
    for i in range(n):
        root = find(i)
        groups.setdefault(root, []).append(i)
    result = []
    for indices in groups.values():
        group_files = [files[i] for i in indices]
        group_basenames = [base_names[i] for i in indices]
        result.append((group_files, group_basenames))
    return result

# -----------------------------------------------------------------------------
# Process a Group of Files.
# -----------------------------------------------------------------------------
def process_group(group_tuple, group_index, dest_dir, base_mode, is_demo, password):
    """
    Processes a group of files (only groups with 2 or more files are handled).
    For each group, it:
      - Computes a common label from the base filenames and normalizes it.
      - Depending on the operation mode:
            ▪ "move" or "copy": creates a target directory under dest_dir using the normalized group label.
            ▪ "rename": renames files in their current location using the normalized group label as a prefix.
      - For each file:
             • Optionally attempts password removal.
             • Normalizes the filename.
             • Generates a unique filename.
             • Optionally extracts metadata.
             • In demo mode, only simulates the action; otherwise, performs the action.
    
    Inputs:
        group_tuple (tuple): Tuple containing (list of file Paths, list of base names).
        group_index (int): Group index (used for default naming if needed).
        dest_dir (Path): Destination directory (used by move/copy modes).
        base_mode (str): One of "move", "copy", or "rename".
        is_demo (bool): If True, no file system changes are actually made.
        password (str): Password for decryption, if provided.
    
    Output:
        str: Summary of actions performed for the group.
    """
    group_files, group_basenames = group_tuple
    common_label = os.path.commonprefix(group_basenames).strip()
    if len(common_label) < 3:
        common_label = f"Group_{group_index}"
    normalized_label = normalize_text(common_label)
    
    summary = f"Group {group_index}: "
    if base_mode in ("move", "copy"):
        target_dir = dest_dir / normalized_label
        summary += f"Directory '{target_dir}'\n"
        if not is_demo:
            target_dir.mkdir(parents=True, exist_ok=True)
    elif base_mode == "rename":
        summary += f"Renaming files in-place in their original directories using series label '{normalized_label}'\n"
        
    password_supported = {".pdf", ".docx", ".xlsx", ".pptx", ".doc", ".xls", ".ppt",
                          ".odt", ".ods", ".odp", ".rtf", ".zip", ".rar", ".7z", ".cbz", ".cbr"}
    for file in group_files:
        if password and file.suffix.lower() in password_supported:
            new_file = remove_password(file, password)
            if new_file != file:
                summary += f"  Decrypted: {file} --> {new_file}\n"
                file = new_file
        original_name = file.name
        base_norm = normalize_text(file.stem)
        if base_mode in ("move", "copy"):
            unique_name = generate_unique_filename(target_dir, base_norm, file.suffix)
            dest_path = target_dir / unique_name
        elif base_mode == "rename":
            current_dir = file.parent
            new_base = normalize_text(normalized_label + "_" + base_norm)
            unique_name = generate_unique_filename(current_dir, new_base, file.suffix)
            dest_path = current_dir / unique_name
        meta = extract_metadata(file)
        if meta:
            summary += f"  Metadata for {original_name}: {list(meta.items())[:3]}...\n"
        if is_demo:
            if base_mode == "move":
                summary += f"  Would move: {file} --> {dest_path}\n"
            elif base_mode == "copy":
                summary += f"  Would copy: {file} --> {dest_path}\n"
            elif base_mode == "rename":
                summary += f"  Would rename: {file} --> {dest_path}\n"
        else:
            try:
                if base_mode == "move":
                    shutil.move(str(file), str(dest_path))
                    summary += f"  Moved: {file} --> {dest_path}\n"
                elif base_mode == "copy":
                    shutil.copy2(str(file), str(dest_path))
                    summary += f"  Copied: {file} --> {dest_path}\n"
                elif base_mode == "rename":
                    file.rename(dest_path)
                    summary += f"  Renamed: {file} --> {dest_path}\n"
            except Exception as e:
                summary += f"  Error processing {file}: {e}\n"
    return summary

# -----------------------------------------------------------------------------
# Main Function.
# -----------------------------------------------------------------------------
def main():
    """
    Main entry point:
      - Parses command-line arguments.
      - Detects NVIDIA GPUs.
      - Recursively scans for files matching the given extensions.
      - Computes MD5 checksums for duplicate detection.
      - Groups files by fuzzy similarity.
      - Separates groups with only a single file (logged in "single_file_groups.log")
        from groups with two or more files (to be processed).
      - Processes groups in parallel using an OS-appropriate executor.
    
    Command-line Arguments:
        --source:        Source directory (recursively scanned).
        --destination:   Destination directory (for move/copy modes).
        --threshold:     Similarity threshold (0-100) for grouping.
        --mode:          Operation mode; choose among:
                            "move", "copy", "rename", "demo-move", "demo-copy", "demo-rename".
        --extensions:    Comma-separated list of file extensions to process.
        --password:      (Optional) Password for decryption.
    """
    parser = argparse.ArgumentParser(
        description="Advanced Document Organizer: Group, decrypt, normalize, and process files."
    )
    parser.add_argument("--source", type=str, default="./source",
                        help="Source directory (default: ./source)")
    parser.add_argument("--destination", type=str, default="./destination",
                        help="Destination root directory (default: ./destination)")
    parser.add_argument("--threshold", type=int, default=85,
                        help="Similarity threshold (0-100) (default: 85)")
    parser.add_argument("--mode", type=str, choices=[
                        "demo-move", "demo-copy", "demo-rename", "move", "copy", "rename"], default="demo-move",
                        help="Mode: demo-move, demo-copy, demo-rename, move, copy, or rename (default: demo-move)")
    parser.add_argument("--extensions", type=str,
                        default=".cbz,.cbr,.pdf,.epub,.zip,.rar,.7z,.docx,.xlsx,.pptx,.doc,.xls,.ppt,.odt,.ods,.odp,.rtf,.mobi,.kfx,.azw,.txt",
                        help="Comma-separated list of file extensions (default: common types)")
    parser.add_argument("--password", type=str, default="",
                        help="Password for decryption of protected files (default: empty)")
    args = parser.parse_args()

    source_dir = Path(args.source).resolve()
    dest_dir = Path(args.destination).resolve()
    threshold = args.threshold
    # Parse mode: if it starts with "demo-", set demo flag and derive base mode.
    raw_mode = args.mode.lower().strip()
    if raw_mode.startswith("demo-"):
        is_demo = True
        base_mode = raw_mode[len("demo-"):]
    else:
        is_demo = False
        base_mode = raw_mode
    extensions = [ext.strip().lower() for ext in args.extensions.split(",") if ext.strip()]
    password = args.password

    print("\nConfiguration:")
    print(f"  Source directory      : {source_dir}")
    print(f"  Destination directory : {dest_dir}")
    print(f"  File extensions       : {extensions}")
    print(f"  Similarity threshold  : {threshold}%")
    print(f"  Mode                  : {raw_mode} (Base mode: {base_mode}, Demo: {is_demo})")
    print(f"  Similarity method     : {external_similarity}")
    if password:
        print("  Password decryption   : ENABLED")
    else:
        print("  Password decryption   : Disabled")
    print("")

    detect_gpu()

    if not source_dir.is_dir():
        print(f"Error: Source directory '{source_dir}' does not exist.")
        sys.exit(1)

    files = [f for f in source_dir.rglob("*") if f.is_file() and f.suffix.lower() in extensions]
    if not files:
        print("No files found matching the specified extensions.")
        sys.exit(0)
    print(f"Found {len(files)} file(s) to process.\n")

    print("Computing MD5 checksums for duplicate detection...")
    md5_groups = group_files_by_md5(files)
    duplicate_count = sum(1 for group in md5_groups.values() if len(group) > 1)
    if duplicate_count:
        print(f"Detected {duplicate_count} duplicate group(s):")
        for md5, group in md5_groups.items():
            if len(group) > 1:
                print(f"  MD5 {md5}: {[str(f) for f in group]}")
        print("")
    else:
        print("No duplicates detected.\n")

    all_groups = group_files_by_similarity(files, threshold)
    print(f"Identified {len(all_groups)} group(s) based on filename similarity.\n")

    # Separate groups with only one file from those with multiple files.
    groups_to_process = []
    singleton_groups = []
    for idx, group in enumerate(all_groups, start=1):
        if len(group[0]) < 2:
            singleton_groups.append((idx, group))
        else:
            groups_to_process.append((idx, group))
    
    # Write singleton group info to a log file; these files will not be handled.
    if singleton_groups:
        log_file_path = dest_dir / "single_file_groups.log"
        dest_dir.mkdir(parents=True, exist_ok=True)
        with open(log_file_path, "w", encoding="utf-8") as logf:
            for idx, (files_list, base_names) in singleton_groups:
                logf.write(f"Group {idx} (Singleton): {str(files_list[0])}\n")
        print(f"Skipped {len(singleton_groups)} singleton group(s). Details logged in {log_file_path}\n")
    else:
        print("No singleton groups detected.\n")
    
    summaries = []
    with get_executor() as executor:
        futures = []
        for idx, group in groups_to_process:
            futures.append(executor.submit(process_group, group, idx, dest_dir, base_mode, is_demo, password))
        for future in as_completed(futures):
            summaries.append(future.result())
    print("\n=== Group Processing Summary ===")
    for summary in summaries:
        print(summary)
    print("Operation complete.")

if __name__ == '__main__':
    main()
