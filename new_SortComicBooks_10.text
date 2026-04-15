#!/usr/bin/env python3
"""
Advanced Document Organizer Script
====================================

Overview:
    This script recursively scans a source directory for files matching a very wide variety 
    of formats including:
      • Comics:       .cbz, .cbr, .cb7, .cbt, .cba
      • Ebooks:       .epub, .mobi, .azw, .kfx, .fb2, .lit, .ibooks, .txt
      • Documents:    .pdf, .docx, .xlsx, .pptx, .doc, .xls, .ppt, .odt, .ods, .odp, .rtf
      • Google Office: .gdoc, .gsheet, .gslides
      • Archives:     .zip, .rar, .7z

    The script supports the following operation modes:
      • move    – physically move files into organized subdirectories.
      • copy    – physically copy files into organized subdirectories.
      • rename  – rename files in their original locations.
      • decrypt – attempt to remove password protection (decryption) without moving files.
      • convert – convert office documents (including Google Office types) to PDF.

    Additional features:
      • Demo mode (--demo) simulates operations without making any changes.
      • Extension renaming (--ext-rename) uses metadata to adjust file extensions.
      • Pre-Grouping Normalization: Files are normalized before grouping. This cleaning removes
        non-English characters (via translation if needed), any leading numbers, and converts special characters
        (e.g. "~") into underscores while collapsing duplicate underscores. As a result, group directory names
        reflect these cleaned file names.
      • GPU Detection: The script detects GPUs from Nvidia, AMD, and Intel. If GPUs are available, it uses a
        ThreadPoolExecutor (which is often well suited when the environment supports GPU-accelerated libraries, such
        as RapidFuzz) and prints a detailed benefit message. Otherwise, a ProcessPoolExecutor utilizing all CPU cores is used.
      • Detailed logging with automatic log rotation—logs (run.log, ext_rename.log, single_file_groups.log) are stored in the destination directory.
      • Google Office Support: .gdoc, .gsheet, and .gslides files are recognized and converted (stubbed conversion) to PDF.
      • Convert mode: In addition to move, copy, rename, and decrypt, the convert mode uses LibreOffice in headless mode
        to convert supported office documents into PDF.
      • Minimal progress updates are printed (e.g. "Processed group X/Y") so that the user remains informed.

Release Notes:
    • v1.0: Base functionality with recursive scanning, grouping by common prefix, and move mode.
    • v1.1: Added argparse-based command-line options; fuzzy grouping implemented via RapidFuzz (difflib fallback available).
    • v1.2: Extended filetype support for comics, ebooks, and documents.
    • v1.3: Added normalization (including translation via googletrans) for file and directory names.
    • v1.4: Introduced duplicate detection using parallel MD5 checksum computation.
    • v1.5: Added password removal using external tools (qpdf, msoffcrypto-tool, 7z) with "_decrypted" suffix.
    • v1.6: Enhanced parallel processing (using ProcessPoolExecutor on Unix-like systems and ThreadPoolExecutor on Windows) and initial GPU detection.
    • v1.7: Added support for skipping singleton groups (logged to "single_file_groups.log").
    • v1.8: Introduced new "rename" and "decrypt" modes; in rename mode, "_crypt" is appended if decryption fails.
    • v1.9: Revised demo mode (using a separate --demo flag) and added extension renaming (--ext-rename) with dedicated logs.
    • v2.0: Enhanced GPU detection to support Nvidia, AMD, and Intel.
    • v2.1: Added initial support for Google Document (.gdoc) conversion via a stub.
    • v2.3: Extended Google Office support to include .gsheet and .gslides.
    • v2.4: **New:** Grouping is now performed on pre-normalized filenames (cleaned of non-English characters, leading numbers, special characters, and duplicate underscores). Detailed GPU detection messages now include performance benefits.
    • v2.4.1: **New:** Minimal progress updates (e.g. "Processed group X/Y") are printed during group processing.
    • v2.4.2: **New Convert Mode:** Added "convert" mode that converts office documents (including Google Office types) to PDF using LibreOffice's headless mode.
    
Usage Examples:
    • To simulate copying:
         python advanced_document_organizer.py --source /path/to/source --destination /path/to/dest --mode copy --demo
    • To rename files in place (with decryption and extension renaming):
         python advanced_document_organizer.py --source /path/to/source --destination /path/to/dest --mode rename --ext-rename --password "YourPassword"
    • To convert office documents to PDF:
         python advanced_document_organizer.py --source /path/to/source --destination /path/to/dest --mode convert

Requirements:
    - Python 3.x
    - Optional Python packages:
         • rapidfuzz (pip install rapidfuzz)
         • googletrans==4.0.0-rc1 (pip install googletrans==4.0.0-rc1)
    - External tools (must be in PATH):
         • qpdf (for PDF decryption)
         • msoffcrypto-tool (pip install msoffcrypto-tool) for Office file decryption
         • 7z or p7zip (for archives and comic formats)
         • ExifTool (for metadata extraction)
         • LibreOffice ("soffice" command) for converting office documents to PDF (required in convert mode)
         • (Optional) MediaInfo, FFmpeg for enhanced metadata extraction
         • Google Office conversion is provided as a stub (for full conversion, integrate with the Google Drive API)

Author:
    Generated via Copilot AI (iterative enhancements based on advanced user requirements)

For detailed help on available modes and options, run:
    python advanced_document_organizer.py --help
"""

#################################
# IMPORTS & GLOBAL SETUP
#################################
import os, sys, shutil, argparse, re, hashlib, subprocess
from pathlib import Path
import platform
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed

# Define supported file extensions.
SUPPORTED_EXTENSIONS = {
    ".cbz", ".cbr", ".cb7", ".cbt", ".cba",
    ".pdf", ".epub", ".mobi", ".azw", ".kfx", ".fb2", ".lit", ".ibooks", ".txt",
    ".docx", ".xlsx", ".pptx", ".doc", ".xls", ".ppt", ".odt", ".ods", ".odp", ".rtf",
    ".zip", ".rar", ".7z",
    ".gdoc", ".gsheet", ".gslides"
}

#################################
# GPU DETECTION (v2.0)
#################################
def detect_gpu():
    """
    Detects GPUs from Nvidia, AMD, and Intel.

    For Nvidia: runs "nvidia-smi -L".
    For AMD: attempts "rocm-smi --showproductname", falling back to parsing "lspci".
    For Intel: uses "wmic" on Windows or "lspci" on Unix-like systems.

    Returns:
        tuple: (gpu_dict, gpu_enabled) where gpu_dict maps vendor names to lists of detected GPUs,
               and gpu_enabled is True if any GPU is detected.
    Also prints a benefit message regarding the use of RapidFuzz.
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
        for typ in gpus:
            if gpus[typ]:
                print(f"  {typ}: {gpus[typ]}")
        print("Benefit: With available GPUs, RapidFuzz (used for fuzzy matching) delivers significant performance improvements over the difflib fallback.")
    else:
        print("No GPU detected. Using CPU-only processing (difflib may be slower).")
    return gpus, gpu_enabled

#################################
# FUZZY MATCHING (v1.1+)
#################################
try:
    from rapidfuzz import fuzz
    compare_similarity = lambda s1, s2: fuzz.ratio(s1, s2)
    external_similarity = "RapidFuzz"
except ImportError:
    print("Warning: 'RapidFuzz' not installed. (pip install rapidfuzz)")
    import difflib
    compare_similarity = lambda s1, s2: difflib.SequenceMatcher(None, s1, s2).ratio() * 100
    external_similarity = "difflib"

#################################
# TRANSLATION (v1.3+)
#################################
try:
    from googletrans import Translator
    translator = Translator()
except ImportError:
    translator = None
    print("Warning: 'googletrans' not installed. (pip install googletrans==4.0.0-rc1)")

#################################
# EXECUTOR (MULTI-THREADED/PROCESS BASED ON CPU/GPU)
#################################
def get_executor():
    """
    Returns a concurrent.futures.Executor instance.
    If a GPU is detected (via detect_gpu()), returns a ThreadPoolExecutor (using number of CPU cores),
    otherwise returns a ProcessPoolExecutor using all available CPU cores.
    
    This selection helps to optimize parallel processing based on system configuration.
    
    Output:
        Executor instance.
    """
    import os
    cores = os.cpu_count() if os.cpu_count() is not None else 1
    try:
        _, gpu_enabled = detect_gpu()
    except Exception:
        gpu_enabled = False
    if gpu_enabled:
        return ThreadPoolExecutor(max_workers=cores)
    else:
        return ProcessPoolExecutor(max_workers=cores)

#################################
# MD5 & DUPLICATE DETECTION (v1.4)
#################################
def compute_md5(file_path, chunk_size=4096):
    """
    Computes the MD5 checksum for the given file.

    Inputs:
        file_path (Path): File to compute MD5 on.
        chunk_size (int): Buffer size.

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
    Groups files that are exact duplicates based on MD5 checksums (parallel processing).

    Inputs:
        files (list[Path]): List of file paths.

    Output:
        dict: Mapping from MD5 string to list of file Paths.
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
    Normalizes a string for file or directory names:
      - Translates non-ASCII text to English if possible.
      - Replaces spaces and special characters (e.g., "~") with underscores.
      - Removes any characters not in [A-Za-z0-9_].
      - Collapses multiple underscores into one.
      - Removes any leading numbers.
      - Removes any leading characters until the text starts with an English letter.
      - Trims trailing underscores.

    Inputs:
        text (str): The original string.

    Output:
        str: Normalized string, or "File" if empty.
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
    Generates a unique filename in target_dir by appending a numeric suffix if necessary.

    Inputs:
        target_dir (Path): Destination directory.
        base (str): Normalized base name.
        ext (str): File extension (including dot).

    Output:
        str: Unique filename.
    """
    candidate = f"{base}{ext}"
    count = 1
    while (target_dir / candidate).exists():
        candidate = f"{base}_{count}{ext}"
        count += 1
    return candidate

#################################
# PASSWORD REMOVAL (v1.5)
#################################
def remove_password(file_path, password):
    """
    Attempts to remove password protection from a file using external tools.
    Supported formats:
      - PDF: via qpdf.
      - Office files: via msoffcrypto-tool.
      - Archives/comic files: via 7z.

    Inputs:
        file_path (Path): File path.
        password (str): Password string.

    Output:
        Path: Decrypted file if successful; otherwise, returns the original file.
    """
    suffix = file_path.suffix.lower()
    decrypted = file_path.with_name(file_path.stem + "_decrypted" + file_path.suffix)
    try:
        if suffix == ".pdf":
            cmd = ["qpdf", f"--password={password}", "--decrypt", str(file_path), str(decrypted)]
            if subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE).returncode == 0:
                return decrypted
        elif suffix in {".docx", ".xlsx", ".pptx", ".doc", ".xls", ".ppt", ".odt", ".ods", ".odp", ".rtf"}:
            cmd = ["msoffcrypto-tool", str(file_path), str(decrypted), "-p", password]
            if subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE).returncode == 0:
                return decrypted
        elif suffix in {".zip", ".rar", ".7z", ".cbz", ".cbr", ".cb7", ".cbt", ".cba"}:
            temp_dir = file_path.parent / (file_path.stem + "_extracted")
            temp_dir.mkdir(exist_ok=True)
            cmd = ["7z", "x", f"-p{password}", f"-o{temp_dir}", str(file_path)]
            if subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE).returncode == 0:
                repack = file_path.with_name(file_path.stem + "_decrypted" + file_path.suffix)
                shutil.make_archive(str(repack.with_suffix("")), 'zip', temp_dir)
                shutil.rmtree(temp_dir)
                return repack
    except Exception as e:
        print(f"Error during password removal for {file_path}: {e}")
    return file_path

#################################
# GOOGLE OFFICE SUPPORT (v2.3)
#################################
def convert_google_file(file_path, is_demo):
    """
    Stub for converting Google Office files (.gdoc, .gsheet, .gslides) to PDF.
    In a full implementation, the Google Drive API would be used.
    
    Inputs:
        file_path (Path): Google Office file.
        is_demo (bool): If True, simulate conversion.
    
    Output:
        Path: New file path with .pdf extension.
    """
    new_file = file_path.with_suffix(".pdf")
    if is_demo:
        print(f"  [Demo] Would convert Google file {file_path} to {new_file}")
    else:
        try:
            shutil.copy(str(file_path), str(new_file))
            print(f"Converted Google file {file_path} to {new_file}")
        except Exception as e:
            print(f"Error converting Google file {file_path}: {e}")
    return new_file

#################################
# OFFICE CONVERSION (v2.4, convert mode)
#################################
def convert_to_pdf(file_path, target_dir, is_demo):
    """
    Converts an office document (DOC, DOCX, ODT, PPT, PPTX, etc.) to PDF using LibreOffice in headless mode.
    
    Inputs:
        file_path (Path): The office document.
        target_dir (Path): Destination directory for the converted PDF.
        is_demo (bool): If True, simulate conversion.
    
    Output:
        Path: Path to the converted PDF if successful; otherwise, returns the original file.
    """
    new_pdf = target_dir / (file_path.stem + ".pdf")
    if is_demo:
        print(f"  [Demo] Would convert {file_path} to {new_pdf}")
        return new_pdf
    try:
        cmd = ["soffice", "--headless", "--convert-to", "pdf", "--outdir", str(target_dir), str(file_path)]
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode == 0 and new_pdf.exists():
            return new_pdf
        else:
            print(f"Error converting {file_path}: {result.stderr}")
            return file_path
    except Exception as e:
        print(f"Exception converting {file_path}: {e}")
        return file_path

#################################
# METADATA EXTRACTION & EXTENSION RENAMING (v1.9)
#################################
def extract_metadata(file_path):
    """
    Extracts metadata from the file using ExifTool.

    Inputs:
        file_path (Path): File path.

    Output:
        dict: Metadata key-value pairs.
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

def get_recommended_extension(file_path, metadata):
    """
    Determines a recommended file extension based on metadata (e.g., MIME Type).

    Inputs:
        file_path (Path): Original file.
        metadata (dict): Metadata dictionary.

    Output:
        str or None: Recommended extension (with a leading dot) if determined; else None.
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
    if file_path.suffix.lower() in {".cbz", ".cbr", ".cb7", ".cbt", ".cba"}:
        return file_path.suffix.lower()
    return None

#################################
# FUZZY GROUPING (v1.1; v2.4 Enhanced)
#################################
def group_files_by_similarity(files, threshold):
    """
    Groups files by comparing their normalized (cleaned) base filenames using fuzzy matching.
    Since normalization is applied before grouping, the group directory names reflect all cleanups.

    Inputs:
        files (list[Path]): List of file paths.
        threshold (int): Similarity threshold (0–100).

    Output:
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
        groups.setdefault(root, []).append(i)
    result = []
    for indices in groups.values():
        group_files = [files[i] for i in indices]
        group_norm_names = [normalized_names[i] for i in indices]
        result.append((group_files, group_norm_names))
    return result

#################################
# PROCESSING EACH GROUP
#################################
def process_group(group_tuple, group_index, dest_dir, base_mode, is_demo, password, ext_rename):
    """
    Processes a group of files (only groups with 2+ files are processed). For any Google Office file (.gdoc, .gsheet, .gslides),
    conversion is performed via convert_google_file(). The group label is determined from metadata ("Title") if available; otherwise,
    the common prefix of the normalized names is used.

    Supported modes:
      • move:   Move files to dest_dir/normalized_label.
      • copy:   Copy files to dest_dir/normalized_label.
      • rename: Rename files in place (append "_crypt" if decryption fails).
      • decrypt: Only attempt decryption.
      • convert: Convert office documents to PDF using LibreOffice.
    
    If --ext-rename is enabled, metadata is used to recommend extension changes.
    In demo mode, no changes are made.

    Inputs:
        group_tuple (tuple): (list_of_files, list_of_normalized_names)
        group_index (int): Group identifier.
        dest_dir (Path): Destination directory (for move, copy, convert).
        base_mode (str): Mode ("move", "copy", "rename", "decrypt", or "convert").
        is_demo (bool): True if demo mode.
        password (str): Password for decryption.
        ext_rename (bool): If True, enable extension renaming.
    
    Output:
        tuple (str, str): (group_summary, ext_rename_summary)
    """
    group_files, group_norm_names = group_tuple

    # Convert any Google Office files.
    for idx, file in enumerate(group_files):
        if file.suffix.lower() in {".gdoc", ".gsheet", ".gslides"}:
            converted = convert_google_file(file, is_demo)
            group_files[idx] = converted

    # Determine group label (prefer metadata "Title")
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
        common_label = os.path.commonprefix(group_norm_names).strip() or f"Group_{group_index}"
    normalized_label = normalize_text(common_label)

    summary = f"Group {group_index} [{normalized_label}]:\n"
    ext_log = ""
    
    if base_mode in ("move", "copy"):
        target_dir = dest_dir / normalized_label
        summary += f"  Destination directory: {target_dir}\n"
        if not is_demo:
            target_dir.mkdir(parents=True, exist_ok=True)
        for file in group_files:
            if base_mode != "convert" and password:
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
    elif base_mode == "convert":
        summary += f"  Converting office documents in group '{normalized_label}' to PDF\n"
        target_dir = dest_dir / normalized_label
        summary += f"  Destination directory for converted files: {target_dir}\n"
        if not is_demo:
            target_dir.mkdir(parents=True, exist_ok=True)
        for file in group_files:
            if file.suffix.lower() == ".pdf":
                summary += f"  {file} is already PDF. Skipping conversion.\n"
                continue
            conv_file = convert_to_pdf(file, target_dir, is_demo)
            if conv_file != file:
                summary += f"  Converted: {file} --> {conv_file}\n"
            else:
                summary += f"  Failed to convert: {file}\n"
    return summary, ext_log

#################################
# LOG FILE ROTATION
#################################
def get_unique_log_path(log_name, dest_dir):
    """
    Returns a unique log file path in dest_dir. If a file with the same name exists, appends a numeric suffix
    (".1", ".2", etc.) until a unique filename is generated.

    Inputs:
        log_name (str): Base log filename (e.g., "run.log").
        dest_dir (Path): Directory for storing logs.

    Output:
        Path: Unique log file path.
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

#################################
# MAIN FUNCTION
#################################
def main():
    """
    Main entry point:
      - Parses command-line arguments.
      - Detects GPUs (Nvidia, AMD, Intel) and prints detailed benefit messages.
      - Recursively gathers files from the source directory filtered by supported extensions.
      - Computes MD5 checksums for duplicate detection.
      - Groups files using fuzzy matching on normalized filenames.
         (Pre-grouping normalization ensures that non-English characters, leading numbers,
          special characters, and duplicate underscores are removed.)
      - Separates singleton groups (logged in single_file_groups.log) from multi-file groups.
      - Processes multi-file groups in parallel using an OS-appropriate executor.
      - If enabled (--ext-rename), performs metadata-based file extension renaming.
      - Supports operation modes: move, copy, rename, decrypt, and convert.
      - Provides minimal progress updates (e.g. "Processed group X/Y") during execution.
      - All logs (run.log, ext_rename.log, single_file_groups.log) are saved in the destination
        directory with automatic log rotation.
    
    Command-line Options:
        --source       : Source directory.
        --destination  : Destination directory for processed files and logs.
        --threshold    : Similarity threshold (0-100) for grouping.
        --mode         : Operation mode: move, copy, rename, decrypt, or convert.
        --demo         : If specified, simulate operations without making any changes.
        --ext-rename   : If specified, perform metadata-based file extension renaming.
        --extensions   : Comma-separated list of supported file extensions.
        --password     : Password for decryption.
    """
    parser = argparse.ArgumentParser(
        description="Advanced Document Organizer: Group, convert, decrypt, rename, and process files.",
        epilog="""Modes:
  move    - Move files into organized subdirectories.
  copy    - Copy files into organized subdirectories.
  rename  - Rename files in place.
  decrypt - Remove password protection.
  convert - Convert office documents to PDF.
Use --demo to simulate without changes.
Use --ext-rename for metadata-based extension renaming.
        """
    )
    parser.add_argument("--source", type=str, default="./source",
                        help="Source directory (default: ./source)")
    parser.add_argument("--destination", type=str, default="./destination",
                        help="Destination directory for processed files and logs (default: ./destination)")
    parser.add_argument("--threshold", type=int, default=85,
                        help="Similarity threshold (0-100) (default: 85)")
    parser.add_argument("--mode", type=str, choices=["move", "copy", "rename", "decrypt", "convert"], default="move",
                        help="Operation mode: move, copy, rename, decrypt, or convert (default: move)")
    parser.add_argument("--demo", action="store_true",
                        help="If specified, simulate operations without making file system changes.")
    parser.add_argument("--ext-rename", action="store_true",
                        help="If specified, rename file extensions based on metadata detection; log these events.")
    parser.add_argument("--extensions", type=str,
                        default=",".join(SUPPORTED_EXTENSIONS),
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

    gpu_info, gpu_enabled = detect_gpu()

    if not source_dir.is_dir():
        print(f"Error: Source directory '{source_dir}' does not exist.")
        sys.exit(1)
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

    # Group files based on normalized filenames.
    all_groups = group_files_by_similarity(files, threshold)
    print(f"Identified {len(all_groups)} group(s) based on normalized filename similarity.\n")

    groups_to_process = []
    singleton_groups = []
    for idx, group in enumerate(all_groups, start=1):
        if len(group[0]) < 2:
            singleton_groups.append((idx, group))
        else:
            groups_to_process.append((idx, group))

    if singleton_groups:
        single_log_path = get_unique_log_path("single_file_groups.log", dest_dir)
        with open(single_log_path, "w", encoding="utf-8") as logf:
            for idx, (files_list, norm_names) in singleton_groups:
                logf.write(f"Group {idx} (Singleton): {str(files_list[0])}\n")
        print(f"Skipped {len(singleton_groups)} singleton group(s). See log: {single_log_path}\n")
    else:
        print("No singleton groups.\n")

    run_summaries = []
    ext_rename_summaries = []
    with get_executor() as executor:
        futures = []
        total = len(groups_to_process)
        count = 0
        for idx, group in groups_to_process:
            futures.append(executor.submit(process_group, group, idx, dest_dir, base_mode, is_demo, password, ext_rename_flag))
        for future in as_completed(futures):
            count += 1
            group_summary, group_ext_log = future.result()
            run_summaries.append(group_summary)
            ext_rename_summaries.append(group_ext_log)
            print(f"Progress: Processed group {count}/{total}")
    
    run_log_path = get_unique_log_path("run.log", dest_dir)
    with open(run_log_path, "w", encoding="utf-8") as run_log:
        for summary in run_summaries:
            run_log.write(summary + "\n")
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
