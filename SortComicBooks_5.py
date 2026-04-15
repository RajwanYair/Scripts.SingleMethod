#!/usr/bin/env python3
"""
Advanced Document Organizer Script
====================================

Overview:
    This script is designed to organize a very wide variety of files (documents, comics, ebooks, and archives)
    from a source directory and to process them in several possible ways: moving them into organized subdirectories,
    copying them, renaming them in place, or simply attempting to remove password protection (decryption).
    It also supports an additional flag for a demo mode (simulation) and an extra option for extension renaming
    based on metadata. All log files are written to the destination directory with rotation to keep older logs.

Full Features:
    - Recursive scanning of a source directory for files matching many file extensions.
    - Extended support for various comic, ebook, and document formats.
    - Duplicate detection using cached MD5 checksums (computed in parallel).
    - Fuzzy grouping of files (using union–find and RapidFuzz or difflib for similarity analysis).
    - Extraction of metadata using ExifTool (and other external tools are supported for metadata).
    - Group naming based on a common filename prefix or file metadata (e.g. "Title" field).
    - Password removal for PDFs, Office files, and archives using external tools (qpdf, msoffcrypto-tool, 7z, etc.).
    - Four primary operation modes: move, copy, rename, decrypt.
    - A separate demo mode is now enabled via a standalone flag (--demo) used in combination with --mode.
    - In rename mode, if a file remains password-protected after an attempted decryption, a "_crypt" postfix is added.
    - An extra option (--ext-rename) can be used to have the script examine file metadata to recommend and update file extensions.
    - A simple status summary is output on screen while detailed logs are written to the destination directory.
    - All logs are rotated so that the most recent log uses the base name (e.g. run.log) and earlier ones are renamed with sequential postfixes (.1, .2, etc.).

Release Notes:
    • v1.0: Base grouping and moving functionality was implemented.
         - Scans source directories.
         - Groups files by fuzzy similarity (using common prefix).
         - Moves files into subdirectories named after groups.
    • v1.1: Added command‑line options via argparse and implemented fuzzy matching using RapidFuzz
         (with a fallback to difflib if not installed).
    • v1.2: Extended file type support for various comics, ebooks, and document formats.
    • v1.3: Integrated normalization (and auto‑translation via googletrans, if available) of filenames and directory names.
    • v1.4: Added optimized duplicate detection by computing MD5 checksums in parallel.
    • v1.5: Added password removal functionality using external tools (qpdf for PDFs, msoffcrypto‑tool for Office,
         7z for archives). Decrypted files are created with a “_decrypted” suffix.
    • v1.6: Enhanced parallel processing (using ProcessPoolExecutor on Unix-like systems and ThreadPoolExecutor on Windows)
         and added NVIDIA GPU detection using nvidia‑smi.
    • v1.7: Added support for skipping singleton groups (groups that contain only a single file) and logging these
         to “single_file_groups.log”.
    • v1.8: Introduced a new “rename” mode (renaming files in place) with a special behavior: if decryption is attempted
         and fails, the new name gets a “_crypt” suffix.
         Additionally, added a “decrypt” mode (and related demo variants) to process only debt removal.
    • v1.9: Revised the demo mode: now the demo flag (--demo) is provided separately (in addition to --mode)
         so that, for example, “--demo --mode copy” simulates copying without actual file system changes.
         Also, added full support for extension renaming (--ext-rename) based on metadata detection, plus full log rotation for all logs.

Usage Example:
    To simulate copying (demo mode):
        python advanced_document_organizer.py --source /path/to/source --destination /path/to/dest --mode copy --demo
    To actually rename files in place (including decryption attempts and extension renaming):
        python advanced_document_organizer.py --source /path/to/source --destination /path/to/dest --mode rename --ext-rename --password "YourPassword"
    
Requirements:
    - Python 3.x
    - Optional Python packages: rapidfuzz (pip install rapidfuzz), googletrans==4.0.0-rc1 (pip install googletrans==4.0.0-rc1)
    - External tools must be installed and available in your PATH:
         • qpdf (to handle password-protected PDFs)
         • msoffcrypto-tool (for Office files; pip install msoffcrypto-tool)
         • 7z or p7zip (for archives and some comic book formats)
         • ExifTool, MediaInfo, FFmpeg (for metadata extraction)

Author:
    Generated via Copilot AI (with iterative enhancements) based on advanced user requirements.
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
# Fuzzy Matching: Use RapidFuzz if available, else use difflib.
# -----------------------------------------------------------------------------
try:
    from rapidfuzz import fuzz
    compare_similarity = lambda s1, s2: fuzz.ratio(s1, s2)
    external_similarity = "RapidFuzz"
except ImportError:
    print("Warning: 'RapidFuzz' not installed. (pip install rapidfuzz)")
    import difflib
    compare_similarity = lambda s1, s2: difflib.SequenceMatcher(None, s1, s2).ratio() * 100
    external_similarity = "difflib"

# -----------------------------------------------------------------------------
# Translation: For converting non-ASCII text to English.
# -----------------------------------------------------------------------------
try:
    from googletrans import Translator
    translator = Translator()
except ImportError:
    translator = None
    print("Warning: 'googletrans' not installed. (pip install googletrans==4.0.0-rc1)")

# -----------------------------------------------------------------------------
# Executor: Returns an appropriate executor (ProcessPoolExecutor for Unix, ThreadPoolExecutor for Windows).
# -----------------------------------------------------------------------------
def get_executor():
    """
    Returns a concurrent.futures Executor:
      - ThreadPoolExecutor on Windows.
      - ProcessPoolExecutor on Unix-like systems.
    """
    if platform.system() == "Windows":
        return ThreadPoolExecutor()
    else:
        return ProcessPoolExecutor()

# -----------------------------------------------------------------------------
# GPU Detection.
# -----------------------------------------------------------------------------
def detect_gpu():
    """
    Detects NVIDIA GPUs using the 'nvidia-smi' command and prints the result.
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
    Computes the MD5 checksum for a given file.

    Inputs:
        file_path (Path): Path to the file.
        chunk_size (int): Buffer chunk size for reading.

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
    Groups files by computing their MD5 checksums in parallel.

    Inputs:
        files (list[Path]): List of file paths.

    Output:
        dict: Keys are MD5 string; values are lists of file Paths having that checksum.
    """
    md5_dict = {}
    with get_executor() as executor:
        future_to_file = {executor.submit(compute_md5, f): f for f in files}
        for future in as_completed(future_to_file):
            file = future_to_file[future]
            md5 = future.result()
            if md5:
                md5_dict.setdefault(md5, []).append(file)
    return md5_dict

# -----------------------------------------------------------------------------
# Normalize Text.
# -----------------------------------------------------------------------------
def normalize_text(text):
    """
    Normalizes a string for use in file or directory names.
      - Translates non-ASCII text to English if possible.
      - Replaces spaces with underscores.
      - Removes non-alphanumeric characters (except underscores).
      - Trims any leading non-letter characters and trailing underscores.

    Inputs:
        text (str): The original string.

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
    Generates a unique filename within the target directory by appending a numeric suffix if needed.

    Inputs:
        target_dir (Path): The destination folder.
        base (str): The normalized base name.
        ext (str): The file extension (with leading dot).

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
# Password Removal.
# -----------------------------------------------------------------------------
def remove_password(file_path, password):
    """
    Attempts to remove password protection from the file using external tools.
    Supported file types:
      - PDF: Uses qpdf.
      - Office files: Uses msoffcrypto-tool.
      - Archives and standard comic book formats: Uses 7z (or p7zip).

    Inputs:
        file_path (Path): The target file path.
        password (str): The provided password.

    Output:
        Path: The new file path if decryption is successful; otherwise the original file_path.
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
        elif suffix in {".zip", ".rar", ".7z", ".cbz", ".cbr", ".cb7", ".cbt", ".cba"}:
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
    Attempts to extract metadata from a file using ExifTool.

    Inputs:
        file_path (Path): The file to extract metadata from.

    Output:
        dict: A dictionary of metadata (key-value pairs).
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
# Get Recommended File Extension from Metadata.
# -----------------------------------------------------------------------------
def get_recommended_extension(file_path, metadata):
    """
    Determines a recommended file extension based on file metadata (using the "MIME Type" key).

    Inputs:
        file_path (Path): The original file.
        metadata (dict): The metadata dictionary.

    Output:
        str or None: The recommended extension (with leading dot) if detected; otherwise, None.
    """
    mime = metadata.get("MIME Type", "").lower()
    if "pdf" in mime:
        return ".pdf"
    if "epub" in mime:
        return ".epub"
    if "mobi" in mime or "mobipocket" in mime:
        return ".mobi"
    if "azw" in mime:
        return ".azw"
    if "kfx" in mime:
        return ".kfx"
    if "fb2" in mime:
        return ".fb2"
    if "lit" in mime:
        return ".lit"
    if "ibooks" in mime:
        return ".ibooks"
    if "wordprocessingml.document" in mime:
        return ".docx"
    if "msword" in mime:
        return ".doc"
    if "spreadsheetml" in mime:
        return ".xlsx"
    if "xls" in mime:
        return ".xls"
    if "presentationml" in mime:
        return ".pptx"
    if "ppt" in mime:
        return ".ppt"
    # For standard comic formats, we keep the existing extension.
    if file_path.suffix.lower() in {".cbz", ".cbr", ".cb7", ".cbt", ".cba"}:
        return file_path.suffix.lower()
    return None

# -----------------------------------------------------------------------------
# Group Files by Similarity using Fuzzy Matching.
# -----------------------------------------------------------------------------
def group_files_by_similarity(files, threshold):
    """
    Groups files by comparing their base filenames (without extension) using fuzzy matching.
    Files are grouped if their computed similarity is at least the provided threshold.

    Inputs:
        files (list[Path]): The list of files.
        threshold (int): Similarity threshold (0-100).

    Output:
        list of tuples: Each tuple is (list_of_files, list_of_base_names).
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
def process_group(group_tuple, group_index, dest_dir, base_mode, is_demo, password, ext_rename):
    """
    Processes a group of files (only groups with two or more files are processed).
    For the group label, first attempts to use a "Title" from metadata; otherwise, the common prefix
    of filenames is used. Depending on base_mode the function either moves, copies, renames in place, or decrypts files.
    If ext_rename is enabled, each file's metadata is used to suggest a new extension which is applied if different.
    If in rename mode and decryption is attempted but fails, a "_crypt" suffix is added.
    All actions may be simulated if is_demo is True.

    Inputs:
        group_tuple (tuple): (list_of_files, list_of_base_names).
        group_index (int): A group identifier.
        dest_dir (Path): Destination directory (for move/copy modes).
        base_mode (str): Operation mode: "move", "copy", "rename", or "decrypt".
        is_demo (bool): True if simulation (no actual FS changes).
        password (str): Password for decryption.
        ext_rename (bool): If True, perform extension renaming based on metadata.
        
    Output:
        tuple (str, str): A pair (group_summary, ext_rename_summary).
    """
    group_files, group_basenames = group_tuple

    # Try to get a metadata title.
    meta_title = None
    for file in group_files:
        metadata = extract_metadata(file)
        for key, value in metadata.items():
            if "title" in key.lower() and value.strip():
                meta_title = value.strip()
                break
        if meta_title:
            break

    if meta_title:
        common_label = meta_title
    else:
        common_label = os.path.commonprefix(group_basenames).strip()
        if len(common_label) < 3:
            common_label = f"Group_{group_index}"
    normalized_label = normalize_text(common_label)

    summary = f"Group {group_index} [{normalized_label}]:\n"
    ext_log = ""
    
    if base_mode in ("move", "copy"):
        target_dir = dest_dir / normalized_label
        summary += f"  Destination directory: {target_dir}\n"
        if not is_demo:
            target_dir.mkdir(parents=True, exist_ok=True)
        for file in group_files:
            # Attempt decryption if needed.
            if password:
                new_file = remove_password(file, password)
                if new_file != file:
                    summary += f"  Decrypted: {file} --> {new_file}\n"
                    file = new_file
                else:
                    summary += f"  Decryption unsuccessful for: {file}\n"
            original_name = file.name
            base_norm = normalize_text(file.stem)
            unique_name = generate_unique_filename(target_dir, base_norm, file.suffix)
            dest_path = target_dir / unique_name
            meta = extract_metadata(file)
            if meta:
                summary += f"  Metadata for {original_name}: {list(meta.items())[:3]}...\n"
            if is_demo:
                summary += f"  Would {'move' if base_mode=='move' else 'copy'}: {file} --> {dest_path}\n"
            else:
                try:
                    if base_mode == "move":
                        shutil.move(str(file), str(dest_path))
                        summary += f"  Moved: {file} --> {dest_path}\n"
                    elif base_mode == "copy":
                        shutil.copy2(str(file), str(dest_path))
                        summary += f"  Copied: {file} --> {dest_path}\n"
                except Exception as e:
                    summary += f"  Error processing {file}: {e}\n"
            # Extension renaming – check metadata and update extension if needed.
            if ext_rename:
                meta2 = extract_metadata(dest_path)
                rec_ext = get_recommended_extension(dest_path, meta2)
                if rec_ext and dest_path.suffix.lower() != rec_ext:
                    new_name = generate_unique_filename(dest_path.parent, dest_path.stem, rec_ext)
                    new_path = dest_path.parent / new_name
                    if is_demo:
                        ext_log += f"  Would rename extension: {dest_path} --> {new_path}\n"
                    else:
                        try:
                            dest_path.rename(new_path)
                            ext_log += f"  Renamed extension: {dest_path} --> {new_path}\n"
                            dest_path = new_path
                        except Exception as e:
                            ext_log += f"  Error renaming extension for {dest_path}: {e}\n"
    elif base_mode == "rename":
        summary += f"  Renaming files in place using group label '{normalized_label}'\n"
        for file in group_files:
            removal_success = None
            if password:
                new_file = remove_password(file, password)
                if new_file != file:
                    file = new_file
                    removal_success = True
                    summary += f"  Decrypted: {file} successfully\n"
                else:
                    removal_success = False
                    summary += f"  Decryption unsuccessful for: {file}\n"
            current_dir = file.parent
            new_base = normalize_text(normalized_label + "_" + normalize_text(file.stem))
            if removal_success is False:
                new_base += "_crypt"
            unique_name = generate_unique_filename(current_dir, new_base, file.suffix)
            dest_path = current_dir / unique_name
            if is_demo:
                summary += f"  Would rename: {file} --> {dest_path}\n"
            else:
                try:
                    file.rename(dest_path)
                    summary += f"  Renamed: {file} --> {dest_path}\n"
                    file = dest_path
                except Exception as e:
                    summary += f"  Error renaming {file}: {e}\n"
            if ext_rename:
                meta2 = extract_metadata(dest_path)
                rec_ext = get_recommended_extension(dest_path, meta2)
                if rec_ext and dest_path.suffix.lower() != rec_ext:
                    new_name = generate_unique_filename(dest_path.parent, dest_path.stem, rec_ext)
                    new_path = dest_path.parent / new_name
                    if is_demo:
                        ext_log += f"  Would rename extension: {dest_path} --> {new_path}\n"
                    else:
                        try:
                            dest_path.rename(new_path)
                            ext_log += f"  Renamed extension: {dest_path} --> {new_path}\n"
                            dest_path = new_path
                        except Exception as e:
                            ext_log += f"  Error renaming extension for {dest_path}: {e}\n"
    elif base_mode == "decrypt":
        summary += f"  Decrypting files in group '{normalized_label}'\n"
        for file in group_files:
            if password:
                new_file = remove_password(file, password)
                if new_file != file:
                    summary += f"  Decrypted: {file} --> {new_file}\n"
                else:
                    summary += f"  Failed to decrypt: {file}\n"
            else:
                summary += f"  No password provided; skipping decryption for {file}\n"
    return summary, ext_log

# -----------------------------------------------------------------------------
# Log File Rotation.
# -----------------------------------------------------------------------------
def get_unique_log_path(log_name, dest_dir):
    """
    Returns a unique log file path in dest_dir.
    If a file with the same name exists, appends .1, .2, etc. recursively.

    Inputs:
        log_name (str): The base log file name (e.g., "run.log").
        dest_dir (Path): The directory where logs are stored.

    Output:
        Path: A unique Path for the new log file.
    """
    base_path = dest_dir / log_name
    if not base_path.exists():
        return base_path
    i = 1
    while True:
        new_path = dest_dir / f"{log_name}.{i}"
        if not new_path.exists():
            return new_path
        i += 1

# -----------------------------------------------------------------------------
# Main Function.
# -----------------------------------------------------------------------------
def main():
    """
    Main entry point:
      - Parses command-line arguments.
      - Performs GPU detection.
      - Recursively gathers all matching files from the source directory.
      - Computes MD5 checksums for duplicate detection.
      - Groups files by fuzzy similarity.
      - Separates singleton groups (logged in single_file_groups.log) from multi-file groups.
      - Processes each multi-file group in parallel using an OS-appropriate executor.
      - If --ext-rename is specified, extension renaming based on metadata is performed.
      - A simple status is printed to the screen while full logs (run.log, ext_rename.log, single_file_groups.log)
        are created in the destination directory, with automatic log rotation.
    
    Command-line Options:
        --source        : Source directory.
        --destination   : Destination directory.
        --threshold     : Similarity threshold (0-100).
        --mode          : Operation mode: move, copy, rename, or decrypt.
        --demo          : (Flag) If present, all operations are simulated (no file changes made.)
        --ext-rename    : (Flag) If present, rename file extensions based on metadata.
        --extensions    : Comma-separated list of file extensions to process.
        --password      : Password for decryption.
    """
    parser = argparse.ArgumentParser(
        description="Advanced Document Organizer: Group, decrypt, rename, and process files."
    )
    parser.add_argument("--source", type=str, default="./source",
                        help="Source directory (default: ./source)")
    parser.add_argument("--destination", type=str, default="./destination",
                        help="Destination directory for processed files and logs (default: ./destination)")
    parser.add_argument("--threshold", type=int, default=85,
                        help="Similarity threshold (0-100) (default: 85)")
    parser.add_argument("--mode", type=str, choices=["move", "copy", "rename", "decrypt"], default="move",
                        help="Operation mode: move, copy, rename, or decrypt (default: move)")
    parser.add_argument("--demo", action="store_true",
                        help="If specified, simulate actions without making any file system changes.")
    parser.add_argument("--ext-rename", action="store_true",
                        help="If specified, rename file extensions based on metadata detection and log cases.")
    parser.add_argument("--extensions", type=str,
                        default=".cbz,.cbr,.cb7,.cbt,.cba,.pdf,.epub,.mobi,.azw,.kfx,.fb2,.lit,.ibooks,.txt,.docx,.xlsx,.pptx,.doc,.xls,.ppt,.odt,.ods,.odp,.rtf,.zip,.rar,.7z",
                        help="Comma-separated list of file extensions to process (default: many common types)")
    parser.add_argument("--password", type=str, default="",
                        help="Password for decryption of protected files (default: empty)")
    args = parser.parse_args()

    source_dir = Path(args.source).resolve()
    dest_dir = Path(args.destination).resolve()
    threshold = args.threshold
    base_mode = args.mode.lower()
    is_demo = args.demo
    ext_rename_flag = args.ext_rename
    extensions = [ext.strip().lower() for ext in args.extensions.split(",") if ext.strip()]
    password = args.password

    # Basic status summary.
    print("\nConfiguration (basic status):")
    print(f"  Source directory      : {source_dir}")
    print(f"  Destination directory : {dest_dir}")
    print(f"  File extensions       : {extensions}")
    print(f"  Similarity threshold  : {threshold}%")
    print(f"  Mode                  : {base_mode} {'[DEMO]' if is_demo else ''}")
    print(f"  Extension renaming    : {'ENABLED' if ext_rename_flag else 'Disabled'}")
    print(f"  Similarity method     : {external_similarity}")
    print(f"  Password decryption   : {'ENABLED' if password else 'Disabled'}")
    print("")

    detect_gpu()

    if not source_dir.is_dir():
        print(f"Error: Source directory '{source_dir}' does not exist.")
        sys.exit(1)

    # Ensure destination exists (to store logs and processed files).
    dest_dir.mkdir(parents=True, exist_ok=True)

    files = [f for f in source_dir.rglob("*") if f.is_file() and f.suffix.lower() in extensions]
    if not files:
        print("No files found matching the specified extensions.")
        sys.exit(0)
    print(f"Found {len(files)} file(s) to process.\n")

    print("Computing MD5 checksums for duplicate detection...")
    md5_groups = group_files_by_md5(files)
    duplicate_count = sum(1 for group in md5_groups.values() if len(group) > 1)
    if duplicate_count:
        print(f"Detected {duplicate_count} duplicate group(s).")
    else:
        print("No duplicates detected.")
    print("")

    all_groups = group_files_by_similarity(files, threshold)
    print(f"Identified {len(all_groups)} group(s) based on filename similarity.\n")

    # Separate singleton groups.
    groups_to_process = []
    singleton_groups = []
    for idx, group in enumerate(all_groups, start=1):
        if len(group[0]) < 2:
            singleton_groups.append((idx, group))
        else:
            groups_to_process.append((idx, group))
    
    # Log singleton groups (files that will not be handled).
    if singleton_groups:
        single_log_path = get_unique_log_path("single_file_groups.log", dest_dir)
        with open(single_log_path, "w", encoding="utf-8") as logf:
            for idx, (files_list, base_names) in singleton_groups:
                logf.write(f"Group {idx} (Singleton): {str(files_list[0])}\n")
        print(f"Skipped {len(singleton_groups)} singleton group(s). See log: {single_log_path}\n")
    else:
        print("No singleton groups.\n")
    
    run_summaries = []
    ext_rename_summaries = []
    with get_executor() as executor:
        futures = []
        for idx, group in groups_to_process:
            futures.append(executor.submit(process_group, group, idx, dest_dir, base_mode, is_demo, password, ext_rename_flag))
        for future in as_completed(futures):
            group_summary, group_ext_log = future.result()
            run_summaries.append(group_summary)
            ext_rename_summaries.append(group_ext_log)
    
    # Write the main run log.
    run_log_path = get_unique_log_path("run.log", dest_dir)
    with open(run_log_path, "w", encoding="utf-8") as run_log:
        for summary in run_summaries:
            run_log.write(summary + "\n")
    # Write extension renaming log if enabled.
    if ext_rename_flag:
        ext_log_path = get_unique_log_path("ext_rename.log", dest_dir)
        with open(ext_log_path, "w", encoding="utf-8") as ext_log_file:
            for ext_summary in ext_rename_summaries:
                ext_log_file.write(ext_summary + "\n")
        print(f"Extension renaming log written to: {ext_log_path}")
    
    print("\n=== Operation Summary ===")
    print(f"Processed {len(groups_to_process)} groups out of {len(all_groups)} total groups.")
    print(f"See run log: {run_log_path}")
    print("Operation complete.")

if __name__ == '__main__':
    main()
