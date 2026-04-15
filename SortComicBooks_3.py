#!/usr/bin/env python3
"""
Comic/Ebook Organizer Script
=============================

Description:
    This Python script organizes comic book, ebook, and archive files based on filename similarity.
    It recursively scans a source directory for files matching specified extensions, groups
    files whose base filenames (without extension) are similar (using fuzzy matching), and then either
    simulates (demo mode) or executes moving files into new organized directories.
    Additionally, the script renames files and directories so that:
      • They contain only English words (non-English words are translated to English if possible).
      • They do not start with numbers or unwanted special characters (only English letters at the start).
      • They do not end with an underscore.
      
Features:
    - Fuzzy matching using RapidFuzz when installed; falls back to difflib if not.
    - Configurable threshold, file extensions, source/destination directories, and mode (demo vs move).
    - Default extensions include popular comic formats (.cbz, .cbr) as well as ebooks/archives (.pdf, .epub, .zip, .rar, .7z).
    - Automatic renaming to ensure file/directory names contain only English words and follow formatting rules.
    - Demo mode to preview changes without modifying files.
    - Fully documented with clear function-level docstrings and release notes.

Prompt:
    This script was generated based on the user's requirements:
      "Have several files in multi directories of comics, I want to create a python script in Linux or Windows that will sort
       files by filename similarity ...", with further enhancements:
           • Use of external libraries only if installed, or provide installation instructions.
           • Default file extensions to cover all common comic ebook/archive formats.
           • Renaming files so they contain only English words, starting with letters and with no trailing underscores.
           • Full documentation including release notes and detailed function docstrings.
      
Release Notes:
    v1.0: Initial version introduced file grouping by similarity and moving functions.
    v1.1: Added command-line options via argparse, and implemented RapidFuzz usage with difflib fallback.
    v1.2: Extended default file extensions to include .epub, .zip, .rar, .7z, .pdf, as well as comic-specific formats.
    v1.3: Implemented renaming functionality to ensure only English words in file/directory names using googletrans.
    v1.4: Added full documentation, detailed function-level docstrings, and consolidated code for improved clarity and performance.

Usage:
    python comic_organizer.py --source <source_directory> --destination <destination_directory> 
                              --threshold 85 --mode demo --extensions ".cbz,.cbr,.pdf,.epub,.zip,.rar,.7z"

Requirements:
    - Python 3.x
    - (Optional) rapidfuzz (install with: pip install rapidfuzz) for improved fuzzy matching performance.
    - (Optional) googletrans==4.0.0-rc1 (install with: pip install googletrans==4.0.0-rc1) for translation.

Author:
    Generated via Copilot AI based on user requirements.
"""

import os
import shutil
import argparse
import re

# -----------------------------------------------------------------------------
# Fuzzy Matching Import: Try to use RapidFuzz for better performance; otherwise, fallback to difflib.
# -----------------------------------------------------------------------------
try:
    from rapidfuzz import fuzz
    compare_similarity = lambda s1, s2: fuzz.ratio(s1, s2)
    external_library_used = "RapidFuzz"
except ImportError:
    print("Warning: 'RapidFuzz' library not found. For improved performance, install it with 'pip install rapidfuzz'.")
    import difflib
    compare_similarity = lambda s1, s2: difflib.SequenceMatcher(None, s1, s2).ratio() * 100
    external_library_used = "difflib"

# -----------------------------------------------------------------------------
# Translation Import: Try to import googletrans for translation of non-English text.
# -----------------------------------------------------------------------------
try:
    from googletrans import Translator
    translator = Translator()
except ImportError:
    translator = None
    print("Warning: 'googletrans' not found. To translate non-English text, install it with:\n\n    pip install googletrans==4.0.0-rc1\n")

# -----------------------------------------------------------------------------
# Default Settings (editable)
# -----------------------------------------------------------------------------
DEFAULT_THRESHOLD = 85                # Similarity percentage threshold (0 to 100)
DEFAULT_MODE = "demo"                 # 'demo' to preview, 'move' to execute file moving
DEFAULT_SOURCE_DIR = "./source"       # Default source directory; update as needed.
DEFAULT_DESTINATION_DIR = "./destination"   # Default destination directory (root for group directories)

# Default file extensions: includes popular comic book, ebook, and archive formats.
DEFAULT_EXTENSIONS = [".cbz", ".cbr", ".pdf", ".epub", ".zip", ".rar", ".7z"]

# -----------------------------------------------------------------------------
# Utility Functions
# -----------------------------------------------------------------------------
def get_files(source, extensions):
    """
    Recursively scan the provided source directory and return a list of file paths
    whose file extensions match any in the provided extensions list.

    Inputs:
        source (str): The directory path to search within.
        extensions (list of str): A list of file extensions (e.g., [".pdf", ".cbz"]).

    Output:
        list of str: List containing full paths to files that match the extensions.
    """
    files_list = []
    for root, _, files in os.walk(source):
        for f in files:
            if os.path.splitext(f)[1].lower() in extensions:
                files_list.append(os.path.join(root, f))
    return files_list

def normalize_text(text, translator=translator):
    """
    Normalize a string to be safely used as a file or directory name.
    Process includes:
      - Translating non-ASCII text to English (if a translator is available).
      - Replacing spaces with underscores.
      - Removing any characters that are not alphanumeric or underscores.
      - Removing leading characters until the string starts with an English letter.
      - Stripping any trailing underscores.

    Inputs:
        text (str): The original text (e.g., filename or dirname).
        translator (object, optional): A translator object; if None, translation is skipped.

    Output:
        str: The normalized text.
    """
    # Translate if non-ASCII text is detected and translator is available.
    if not text.isascii():
        if translator:
            try:
                result = translator.translate(text, dest='en')
                text = result.text
            except Exception as e:
                print(f"Translation error for '{text}': {e}")
        else:
            print(f"Non-ASCII text detected but translation is not available for '{text}'.")
    
    # Replace spaces with underscores.
    text = text.replace(" ", "_")
    # Remove any character that is not alphanumeric or an underscore.
    text = "".join(c for c in text if c.isalnum() or c == '_')
    # Remove any leading characters until it begins with an English letter.
    while text and not text[0].isalpha():
        text = text[1:]
    # Remove any trailing underscores.
    text = text.rstrip("_")
    return text if text else "File"

def generate_unique_filename(target_dir, base, ext):
    """
    Generate a unique filename in the target directory by appending a numeric suffix if needed.

    Inputs:
        target_dir (str): The directory where the file will be placed.
        base (str): The base name (without extension) of the file.
        ext (str): The file extension (e.g., ".pdf").

    Output:
        str: A unique filename (base + [optional counter] + ext) that does not yet exist in the target_dir.
    """
    candidate = f"{base}{ext}"
    count = 1
    while os.path.exists(os.path.join(target_dir, candidate)):
        candidate = f"{base}_{count}{ext}"
        count += 1
    return candidate

def compute_common_prefix(strings):
    """
    Compute the common prefix among a list of strings, character by character.

    Inputs:
        strings (list of str): List of strings for which to compute the common prefix.

    Output:
        str: The common prefix string.
    """
    if not strings:
        return ""
    prefix = os.path.commonprefix(strings)
    return prefix.strip()

def group_files_by_similarity(files, threshold):
    """
    Group files based on the similarity of their base filenames (filenames without extension).
    This function uses a union-find (disjoint set) algorithm to join files if any two files
    have a fuzzy similarity score above the specified threshold.

    Inputs:
        files (list of str): List of file paths.
        threshold (int): Similarity threshold (0-100) for grouping files.

    Output:
        list of tuples: Each tuple contains two lists:
            - List of file paths in the same group.
            - List of corresponding base filenames.
    """
    n = len(files)
    base_names = [os.path.splitext(os.path.basename(f))[0] for f in files]

    # Initialize union-find structures.
    parent = list(range(n))
    rank = [0] * n

    def find(i):
        """Return the representative element for index i."""
        if parent[i] != i:
            parent[i] = find(parent[i])
        return parent[i]

    def union(i, j):
        """Union the sets of indices i and j based on rank."""
        pi, pj = find(i), find(j)
        if pi == pj:
            return
        if rank[pi] < rank[pj]:
            parent[pi] = pj
        else:
            parent[pj] = pi
            if rank[pi] == rank[pj]:
                rank[pi] += 1

    # Compare each unique pair for similarity.
    for i in range(n):
        for j in range(i + 1, n):
            similarity = compare_similarity(base_names[i].lower(), base_names[j].lower())
            if similarity >= threshold:
                union(i, j)

    # Build groups based on union-find result.
    groups = {}
    for i in range(n):
        root = find(i)
        groups.setdefault(root, []).append(i)

    result_groups = []
    for indices in groups.values():
        group_files = [files[i] for i in indices]
        group_basenames = [base_names[i] for i in indices]
        result_groups.append((group_files, group_basenames))
    return result_groups

# -----------------------------------------------------------------------------
# Main Execution Function
# -----------------------------------------------------------------------------
def main():
    """
    Main function to parse command-line arguments and execute file grouping,
    renaming, and moving (or simulating the operation).

    Command-line Arguments:
        --source:        Source directory to scan for files.
        --destination:   Destination root directory for grouped files.
        --threshold:     Similarity threshold (0-100) for grouping files.
        --mode:          Mode of operation, either 'demo' (simulate) or 'move' (execute).
        --extensions:    Comma-separated list of file extensions to process.
    
    Behavior:
        - Scans for files in the source directory matching the specified extensions.
        - Groups files with similar base filenames using fuzzy matching.
        - Computes a normalized group label (via common prefix) for each group.
        - In demo mode, simulates directory creation and file move/rename without making changes.
        - In move mode, creates the destination subdirectories and moves/renames files accordingly.
    """
    parser = argparse.ArgumentParser(
        description="Sort files by filename similarity and move (and rename) them into grouped subdirectories."
    )
    parser.add_argument(
        "--source",
        type=str,
        default=DEFAULT_SOURCE_DIR,
        help="Source directory to scan for files (default: %(default)s)."
    )
    parser.add_argument(
        "--destination",
        type=str,
        default=DEFAULT_DESTINATION_DIR,
        help="Destination root directory for grouped files (default: %(default)s)."
    )
    parser.add_argument(
        "--threshold",
        type=int,
        default=DEFAULT_THRESHOLD,
        help="Similarity threshold (0-100) for grouping files (default: %(default)s)."
    )
    parser.add_argument(
        "--mode",
        type=str,
        choices=["demo", "move"],
        default=DEFAULT_MODE,
        help="Mode: 'demo' to preview changes, 'move' to execute file moves (default: %(default)s)."
    )
    parser.add_argument(
        "--extensions",
        type=str,
        default=",".join(DEFAULT_EXTENSIONS),
        help="Comma-separated file extensions to process (default: %(default)s)."
    )
    args = parser.parse_args()

    source_dir = os.path.abspath(args.source)
    dest_dir = os.path.abspath(args.destination)
    threshold = args.threshold
    mode = args.mode.lower()
    extensions = [ext.strip().lower() for ext in args.extensions.split(",") if ext.strip()]

    # Display the current configuration.
    print("\nConfiguration:")
    print(f"  Source directory      : {source_dir}")
    print(f"  Destination directory : {dest_dir}")
    print(f"  File extensions       : {extensions}")
    print(f"  Similarity threshold  : {threshold}%")
    print(f"  Mode                  : {mode}")
    print(f"  Similarity method     : {external_library_used}\n")

    if not os.path.isdir(source_dir):
        print(f"Error: Source directory '{source_dir}' does not exist.")
        return

    files = get_files(source_dir, extensions)
    if not files:
        print("No files found matching the specified extensions.")
        return

    print(f"Found {len(files)} file(s) to process.\n")

    # Group files based on filename similarity.
    groups = group_files_by_similarity(files, threshold)
    print(f"Identified {len(groups)} group(s) based on filename similarity.\n")

    # Display group details (using original basenames).
    for idx, (group_files, group_basenames) in enumerate(groups, 1):
        common_label = compute_common_prefix(group_basenames)
        # Use a generic fallback name if the common prefix is too short.
        if len(common_label) < 3:
            common_label = f"Group_{idx}"
        normalized_dir_name = normalize_text(common_label, translator)
        print(f"Group {idx}: Label '{normalized_dir_name}'")
        for file, base in zip(group_files, group_basenames):
            print(f"  {base}  -->  {file}")
        print("")

    # Process groups according to the chosen mode.
    if mode == "demo":
        print("=== DEMO MODE: The following moves (with renaming) would be executed ===\n")
        for idx, (group_files, group_basenames) in enumerate(groups, 1):
            common_label = compute_common_prefix(group_basenames)
            if len(common_label) < 3:
                common_label = f"Group_{idx}"
            normalized_dir_name = normalize_text(common_label, translator)
            target_dir = os.path.join(dest_dir, normalized_dir_name)
            print(f"Would create directory: {target_dir}")
            
            # Simulate renaming within this directory.
            simulated_names = set()
            for file in group_files:
                original_filename = os.path.basename(file)
                base, ext = os.path.splitext(original_filename)
                new_base = normalize_text(base, translator)
                candidate = f"{new_base}{ext}"
                counter = 1
                # Ensure we simulate a unique filename.
                while candidate in simulated_names:
                    candidate = f"{new_base}_{counter}{ext}"
                    counter += 1
                simulated_names.add(candidate)
                print(f"  Would move and rename: {file}  -->  {os.path.join(target_dir, candidate)}")
            print("")
    else:  # mode == "move"
        print("=== MOVE MODE: Moving and renaming files to destination directories ===\n")
        for idx, (group_files, group_basenames) in enumerate(groups, 1):
            common_label = compute_common_prefix(group_basenames)
            if len(common_label) < 3:
                common_label = f"Group_{idx}"
            normalized_dir_name = normalize_text(common_label, translator)
            target_dir = os.path.join(dest_dir, normalized_dir_name)
            os.makedirs(target_dir, exist_ok=True)
            
            # Process each file in the group.
            for file in group_files:
                original_filename = os.path.basename(file)
                base, ext = os.path.splitext(original_filename)
                new_base = normalize_text(base, translator)
                unique_name = generate_unique_filename(target_dir, new_base, ext)
                new_path = os.path.join(target_dir, unique_name)
                try:
                    shutil.move(file, new_path)
                    print(f"Moved and renamed: {file}  -->  {new_path}")
                except Exception as e:
                    print(f"Error moving {file}: {e}")
            print("")
    print("Operation complete.")

if __name__ == '__main__':
    main()
