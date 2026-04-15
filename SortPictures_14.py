"""
Organize Files by Creation Date with Password Removal, Robust Metadata Extraction,
File Series Grouping, and Parallel Processing

Files are transferred into:
    DEST/normalizedExt/YYYY/MM/
— where "normalizedExt" is a Windows‑friendly file extension and the new filename
  begins with the file's creation date (YYYYMMDD_) and a sanitized (and optionally translated)
  base name.
  
Features:
  • Multiple metadata extraction methods (os.stat, ExifTool, Tikara, MediaInfo, EbookLib,
    Pillow EXIF, Hachoir, filename parsing, and ExifTool FileModifyDate) with a chain approach.
  • Skips files with no valid date.
  • Removes any pre‑existing date prefix before prepending the new one.
  • Normalizes file extensions:
         .cbz → .zip, .cbr → .rar, .tiff → .tif, and forces lower case.
  • Optionally translates each word (excluding the extension) to English if googletrans is available.
  • Supports password removal for PDFs (PyPDF2), Office files (msoffcrypto‑tool) and ZIP archives (pyzipper).
  • Caches MD5 checksums for duplicate detection.
  • Processes files in parallel with a thread pool (user‑specified --threads or defaults to os.cpu_count()).
  • Minimal console progress (a progress bar if tqdm is available) plus a full log saved to a log file.
  • After processing, groups similar files (>=90% name similarity) into series folders.
  • Checks for GPU availability using “nvidia-smi” (GPU usage is logged but not integrated into processing).

External Dependencies (must be in your PATH):
  • ExifTool, FFmpeg, MediaInfo
Python Packages (install via pip as needed):
  • python-magic (or python-magic-bin on Windows), mutagen, PyPDF2, tikara, EbookLib,
    msoffcrypto-tool, pyzipper, Pillow, hachoir, and optionally googletrans==4.0.0rc1, tqdm
"""
