#!/usr/bin/env python3
import os
import shutil
import argparse
import re

# Try to use RapidFuzz (better performance). If not, fallback to difflib.
try:
    from rapidfuzz import fuzz
    # RapidFuzz's fuzz.ratio returns a percentage (0-100).
    compare_similarity = lambda s1, s2: fuzz.ratio(s1, s2)
    external_library_used = "RapidFuzz"
except ImportError:
    print("Warning: 'RapidFuzz' library not found. For better performance, install it via 'pip install rapidfuzz'.")
    import difflib
    # difflib returns a float between 0.0 and 1.0; multiplying by 100 gives a percentage.
    compare_similarity = lambda s1, s2: difflib.SequenceMatcher(None, s1, s2).ratio() * 100
    external_library_used = "difflib"

# ============================
# Default settings – edit these as needed:
# ============================
DEFAULT_THRESHOLD = 85  # similar percentage (0 to 100)
DEFAULT_MODE = "demo"   # either "demo" or "move"
DEFAULT_SOURCE_DIR = "./source"        # default source directory (change as needed)
DEFAULT_DESTINATION_DIR = "./destination"  # default destination (root) directory for groups
DEFAULT_EXTENSIONS = [".cbz", ".cbr", ".pdf"]  # list the file extensions to process

# ============================
# Utility Functions
# ============================

def get_files(source, extensions):
    """
    Recursively finds files under a source directory matching given extensions.
    """
    files_list = []
    for root, _, files in os.walk(source):
        for f in files:
            if os.path.splitext(f)[1].lower() in extensions:
                files_list.append(os.path.join(root, f))
    return files_list

def sanitize_dir_name(name):
    """
    Sanitizes a string to be used as a directory name by stripping whitespace,
    replacing spaces with underscores, and removing invalid characters.
    """
    name = name.strip().replace(" ", "_")
    # Remove characters not allowed on Windows and Linux.
    name = re.sub(r'[\\/:*?"<>|]', '', name)
    return name or "Unsorted"

def compute_common_prefix(strings):
    """
    Computes a common prefix from a list of strings (character-by-character).
    """
    if not strings:
        return ""
    prefix = os.path.commonprefix(strings)
    return prefix.strip()

# ---------------------------
# Grouping with Union-Find
# ---------------------------
def group_files_by_similarity(files, threshold):
    """
    Groups files by comparing the base filename (without extension) using a
    similarity function. A union‐find (disjoint set) algorithm joins files if any two
    have a similarity above the threshold.
    """
    n = len(files)
    base_names = [os.path.splitext(os.path.basename(f))[0] for f in files]

    # Initialize union-find structures.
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
        # Union by rank:
        if rank[pi] < rank[pj]:
            parent[pi] = pj
        else:
            parent[pj] = pi
            if rank[pi] == rank[pj]:
                rank[pi] += 1

    # Compare every unique pair.
    for i in range(n):
        for j in range(i + 1, n):
            similarity = compare_similarity(base_names[i].lower(), base_names[j].lower())
            if similarity >= threshold:
                union(i, j)

    # Assemble groups based on union-find results.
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

# ============================
# Main Function with CLI Options
# ============================
def main():
    parser = argparse.ArgumentParser(
        description="Sort files by filename similarity and move them into grouped subdirectories."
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
        help="Mode: 'demo' to preview changes, 'move' to execute the moves (default: %(default)s)."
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

    # Display the configuration.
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

    # Group files according to filename similarity.
    groups = group_files_by_similarity(files, threshold)
    print(f"Identified {len(groups)} group(s) based on filename similarity.\n")

    # Display group details.
    for idx, (group_files, group_basenames) in enumerate(groups, 1):
        common_label = compute_common_prefix(group_basenames)
        if len(common_label) < 3:  # If too short, fall back to a generic name.
            common_label = f"Group_{idx}"
        common_label = sanitize_dir_name(common_label)
        print(f"Group {idx}: Label '{common_label}'")
        for file, base in zip(group_files, group_basenames):
            print(f"  {base}  -->  {file}")
        print("")

    # In demo mode, only display the actions.
    if mode == "demo":
        print("=== DEMO MODE: The following moves would be executed ===\n")
        for idx, (group_files, group_basenames) in enumerate(groups, 1):
            common_label = compute_common_prefix(group_basenames)
            if len(common_label) < 3:
                common_label = f"Group_{idx}"
            common_label = sanitize_dir_name(common_label)
            target_dir = os.path.join(dest_dir, common_label)
            print(f"Would create directory: {target_dir}")
            for file in group_files:
                print(f"  Would move: {file}  -->  {target_dir}")
            print("")
    else:
        # In move mode, actually perform the file moves.
        print("=== MOVE MODE: Moving files to destination directories ===\n")
        for idx, (group_files, group_basenames) in enumerate(groups, 1):
            common_label = compute_common_prefix(group_basenames)
            if len(common_label) < 3:
                common_label = f"Group_{idx}"
            common_label = sanitize_dir_name(common_label)
            target_dir = os.path.join(dest_dir, common_label)
            os.makedirs(target_dir, exist_ok=True)
            for file in group_files:
                try:
                    shutil.move(file, target_dir)
                    print(f"Moved: {file}  -->  {target_dir}")
                except Exception as e:
                    print(f"Error moving {file}: {e}")
            print("")
    print("Operation complete.")

if __name__ == '__main__':
    main()
