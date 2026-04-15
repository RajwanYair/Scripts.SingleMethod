"""
Core file organizer logic.

Refactored from ultimate_orginizer_5.py — provides all pure and testable
functions for duplicate detection, filename normalisation, fuzzy grouping,
archive optimisation, and file operations.
"""

from __future__ import annotations

import hashlib
import logging
import mmap
import os
import re
import shutil
import subprocess
import tempfile
from collections import defaultdict
from concurrent.futures import Executor, ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from enum import Enum
from pathlib import Path
from typing import Generator

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

EXTERNAL_TIMEOUT: int = 120

SUPPORTED_EXTS: frozenset[str] = frozenset(
    {
        # Comics
        ".cbz", ".cbr", ".cb7", ".cbt", ".cba",
        # Ebooks
        ".epub", ".mobi", ".azw", ".kfx", ".fb2", ".lit", ".ibooks", ".txt",
        # Documents
        ".pdf", ".docx", ".xlsx", ".pptx", ".doc", ".xls", ".ppt",
        ".odt", ".ods", ".odp", ".rtf",
        # Archives
        ".zip", ".rar", ".7z",
        # Google Office stubs
        ".gdoc", ".gsheet", ".gslides",
    }
)

ARCHIVE_EXTS: frozenset[str] = frozenset(
    {".zip", ".rar", ".7z", ".cbz", ".cbr", ".cb7", ".cbt", ".cba"}
)

UNWANTED_PREFIXES: list[str] = ["chapter_", "ch_", "episode_"]
UNWANTED_POSTFIXES: list[str] = ["_pdf", "_epub", "_cbr", "_cbz"]


# ---------------------------------------------------------------------------
# Operation mode
# ---------------------------------------------------------------------------

class OperationMode(str, Enum):
    MOVE = "move"
    COPY = "copy"
    RENAME = "rename"
    DECRYPT = "decrypt"
    CONVERT = "convert"


# ---------------------------------------------------------------------------
# Optional dependencies — import lazily so unit tests work without them
# ---------------------------------------------------------------------------

def _try_import_rapidfuzz():  # type: ignore[return]
    try:
        from rapidfuzz import fuzz

        return lambda a, b: fuzz.token_set_ratio(a, b), "RapidFuzz"
    except ImportError:
        import difflib

        return (
            lambda a, b: difflib.SequenceMatcher(None, a, b).ratio() * 100,
            "difflib",
        )


_similarity, SIM_BACKEND = _try_import_rapidfuzz()


# ---------------------------------------------------------------------------
# Subprocess helper
# ---------------------------------------------------------------------------

def safe_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess | None:
    """Run a subprocess with timeout, returning *None* on failure."""
    try:
        return subprocess.run(cmd, timeout=EXTERNAL_TIMEOUT, **kwargs)
    except subprocess.TimeoutExpired:
        logger.warning("Command timed out (%ss): %s", EXTERNAL_TIMEOUT, " ".join(cmd))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Command failed: %s → %s", " ".join(cmd), exc)
    return None


# ---------------------------------------------------------------------------
# GPU detection & executor selection
# ---------------------------------------------------------------------------

def detect_gpu() -> bool:
    """Return *True* if an NVIDIA GPU is available via ``nvidia-smi``."""
    try:
        subprocess.check_output(
            ["nvidia-smi", "-L"],
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        logger.debug("Detected NVIDIA GPU.")
        return True
    except Exception:  # noqa: BLE001
        return False


def get_executor(max_workers: int | None, gpu_enabled: bool) -> Executor:
    """Return a thread pool (GPU) or process pool (CPU) executor."""
    workers = max_workers or os.cpu_count() or 1
    if gpu_enabled:
        logger.info("Using ThreadPoolExecutor (%d threads)", workers)
        return ThreadPoolExecutor(max_workers=workers)
    logger.info("Using ProcessPoolExecutor (%d processes)", workers)
    return ProcessPoolExecutor(max_workers=workers)


# ---------------------------------------------------------------------------
# Duplicate detection
# ---------------------------------------------------------------------------

def group_by_size(files: list[Path]) -> dict[int, list[Path]]:
    """Bucket *files* by byte size; return only buckets with >1 entry."""
    buckets: dict[int, list[Path]] = defaultdict(list)
    for f in files:
        try:
            buckets[f.stat().st_size].append(f)
        except OSError as exc:
            logger.debug("stat() failed for %s: %s", f, exc)
    return {s: lst for s, lst in buckets.items() if len(lst) > 1}


def compute_md5(path: Path, threshold: int = 4_194_304) -> str:
    """Return the MD5 hex-digest of *path*; empty string on error.

    Files ≥ *threshold* bytes are read via ``mmap`` for efficiency.
    """
    try:
        size = path.stat().st_size
        if size >= threshold:
            with open(path, "rb") as fh, mmap.mmap(fh.fileno(), 0, mmap.ACCESS_READ) as mm:
                return hashlib.md5(mm).hexdigest()  # noqa: S324
        digest = hashlib.md5()  # noqa: S324
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(4096), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except Exception as exc:  # noqa: BLE001
        logger.debug("MD5 error %s: %s", path.name, exc)
        return ""


def group_duplicates(
    files: list[Path],
    executor: Executor,
) -> dict[str, list[Path]]:
    """Return a mapping of MD5 → paths for groups with >1 identical file."""
    dup_map: dict[str, list[Path]] = {}
    for bucket in group_by_size(files).values():
        futs = {executor.submit(compute_md5, f): f for f in bucket}
        for fut in as_completed(futs):
            f = futs[fut]
            md5 = fut.result()
            if md5:
                dup_map.setdefault(md5, []).append(f)
    return {m: lst for m, lst in dup_map.items() if len(lst) > 1}


# ---------------------------------------------------------------------------
# Filename normalisation
# ---------------------------------------------------------------------------

def normalize_text(text: str) -> str:
    """Normalise *text* to a clean snake_case token suitable for directory names.

    - Lower-case
    - Replace non-word chars with ``_``
    - Collapse consecutive underscores
    - Strip leading digits
    - Fallback to ``"file"`` if the result is empty
    """
    t = text.lower()
    t = re.sub(r"[^\w]+", "_", t)
    t = re.sub(r"_+", "_", t).strip("_")
    t = re.sub(r"^\d+", "", t)
    return t or "file"


def pad_numbers(text: str, width: int = 4) -> str:
    """Zero-pad all embedded numeric sequences in *text* to *width* digits."""
    return re.sub(r"\d+", lambda m: m.group(0).zfill(width), text)


def unique_name(directory: Path, base: str, ext: str) -> str:
    """Return a filename that does not already exist in *directory*.

    Appends ``_1``, ``_2`` … if the base name is taken.
    """
    name = base + ext
    i = 1
    while (directory / name).exists():
        name = f"{base}_{i}{ext}"
        i += 1
    return name


# ---------------------------------------------------------------------------
# Fuzzy grouping
# ---------------------------------------------------------------------------

def group_by_similarity(
    files: list[Path],
    threshold: int = 85,
) -> list[tuple[list[Path], list[str]]]:
    """Group *files* by filename similarity using a union-find approach.

    Returns a list of ``(file_list, stem_list)`` tuples.
    """
    stems = [pad_numbers(normalize_text(f.stem)) for f in files]
    token_sets = [set(s.split("_")) for s in stems]
    n = len(files)

    # Bucket by 3-char prefix to limit O(n²) comparisons
    buckets: dict[str, list[int]] = defaultdict(list)
    for idx, s in enumerate(stems):
        buckets[s[:3]].append(idx)

    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for idxs in buckets.values():
        if len(idxs) < 2:
            continue
        for i in range(len(idxs)):
            for j in range(i + 1, len(idxs)):
                a, b = idxs[i], idxs[j]
                if not token_sets[a].intersection(token_sets[b]):
                    continue
                if _similarity(stems[a], stems[b]) >= threshold:
                    union(a, b)

    clusters: dict[int, list[int]] = defaultdict(list)
    for i in range(n):
        clusters[find(i)].append(i)

    return [
        ([files[i] for i in grp], [stems[i] for i in grp])
        for grp in clusters.values()
    ]


# ---------------------------------------------------------------------------
# Label refinement
# ---------------------------------------------------------------------------

def refine_label(names: list[str]) -> str:
    """Derive a clean group label from normalised stem *names*.

    Picks the intersection of tokens across all names, removes unwanted
    prefixes/postfixes, and joins with underscores.
    """
    lists = [n.split("_") for n in names if n]
    if not lists:
        return "Ungrouped"
    common = set(lists[0])
    for lst in lists[1:]:
        common &= set(lst)
    ordered = [w for w in lists[0] if w in common]
    label = "_".join(ordered) if ordered else lists[0][0]
    low = label.lower()
    for prefix in UNWANTED_PREFIXES:
        if low.startswith(prefix):
            label = label[len(prefix):]
            low = label.lower()
    for postfix in UNWANTED_POSTFIXES:
        if low.endswith(postfix):
            label = label[: -len(postfix)]
    return label or "Ungrouped"


# ---------------------------------------------------------------------------
# Archive optimisation
# ---------------------------------------------------------------------------

def optimize_archive(path: Path, target_dir: Path, demo: bool = False) -> Path:
    """Extract *path*, convert PNG/GIF→JPEG@80%, repack as ``.cbr``.

    Requires: ``7z`` (or py7zr/rarfile), PIL (Pillow).
    """
    try:
        import py7zr  # noqa: PLC0415
        have_py7zr = True
    except ImportError:
        have_py7zr = False

    try:
        import rarfile  # noqa: PLC0415
        have_rarfile = True
    except ImportError:
        have_rarfile = False

    try:
        from PIL import Image  # noqa: PLC0415
        have_pil = True
    except ImportError:
        have_pil = False

    stem = path.stem
    tmp = Path(tempfile.mkdtemp(prefix=f"opt_{stem}_"))

    ext = path.suffix.lower()
    if demo:
        logger.debug("[Demo] Extract %s → %s", path.name, tmp)
    else:
        try:
            if ext in (".zip", ".cbz"):
                shutil.unpack_archive(str(path), str(tmp), "zip")
            elif ext in (".7z", ".cb7", ".cbt", ".cba") and have_py7zr:
                with py7zr.SevenZipFile(path, "r") as z7:
                    z7.extractall(tmp)
            elif ext in (".rar", ".cbr") and have_rarfile:
                rf = rarfile.RarFile(path)
                rf.extractall(tmp)
            else:
                raise RuntimeError("No dedicated extractor available")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Library extract failed %s: %s", path.name, exc)
            safe_run(
                ["7z", "x", "-y", f"-o{tmp}", str(path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    if have_pil and not demo:
        for img_path in tmp.rglob("*"):
            if img_path.suffix.lower() in (".png", ".gif"):
                jpg = img_path.with_suffix(".jpg")
                try:
                    from PIL import Image  # noqa: PLC0415
                    with Image.open(img_path) as im:
                        im.convert("RGB").save(jpg, "JPEG", quality=80)
                    img_path.unlink()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Image convert failed %s: %s", img_path.name, exc)

    new_cbr = target_dir / f"{stem}.cbr"
    if demo:
        logger.debug("[Demo] Repack → %s", new_cbr.name)
    else:
        try:
            if shutil.which("rar"):
                safe_run(
                    ["rar", "a", "-r", str(new_cbr)]
                    + [str(p) for p in tmp.rglob("*")],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            else:
                zip_base = target_dir / f"{stem}.zip"
                shutil.make_archive(str(zip_base.with_suffix("")), "zip", tmp)
                zip_base.replace(new_cbr)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Repack failed %s: %s", path.name, exc)
        try:
            shutil.rmtree(tmp)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Cleanup failed %s: %s", tmp, exc)

    return new_cbr


# ---------------------------------------------------------------------------
# File operations
# ---------------------------------------------------------------------------

def remove_password(path: Path, password: str, demo: bool = False) -> Path:
    """Attempt to strip password-protection from *path*.

    Supports PDF (qpdf), Office (msoffcrypto), ZIP (7z / pyzipper).
    Returns *path* unchanged if decryption is unavailable or fails.
    """
    if demo:
        logger.debug("[Demo] Decrypt %s", path.name)
        return path

    ext = path.suffix.lower()

    # PDF via qpdf
    if ext == ".pdf" and shutil.which("qpdf"):
        out = path.with_stem(path.stem + "_decrypted")
        res = safe_run(
            ["qpdf", "--decrypt", f"--password={password}", str(path), str(out)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if res and res.returncode == 0 and out.exists():
            logger.debug("qpdf decrypted %s", path.name)
            return out

    # Office via msoffcrypto
    if ext in {".docx", ".xlsx", ".pptx"}:
        try:
            import msoffcrypto  # noqa: PLC0415
            import io

            out = path.with_stem(path.stem + "_decrypted")
            with open(path, "rb") as fh:
                office_file = msoffcrypto.OfficeFile(fh)
                office_file.load_key(password=password)
                with open(out, "wb") as out_fh:
                    office_file.decrypt(out_fh)
            logger.debug("msoffcrypto decrypted %s", path.name)
            return out
        except Exception as exc:  # noqa: BLE001
            logger.debug("msoffcrypto failed %s: %s", path.name, exc)

    # ZIP / archive via 7z
    if ext in {".zip", ".cbz", ".cb7", ".cbt"} and shutil.which("7z"):
        tmp_dir = Path(tempfile.mkdtemp(prefix="decrypt_"))
        res = safe_run(
            ["7z", "e", f"-p{password}", f"-o{tmp_dir}", str(path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if res and res.returncode == 0:
            out = path.with_stem(path.stem + "_decrypted")
            shutil.make_archive(str(out.with_suffix("")), "zip", tmp_dir)
            shutil.rmtree(tmp_dir, ignore_errors=True)
            cbz = out.with_suffix(".zip")
            final = cbz.rename(cbz.with_suffix(ext))
            logger.debug("7z decrypted %s", path.name)
            return final
        shutil.rmtree(tmp_dir, ignore_errors=True)

    logger.debug("No decryption available for %s", path.name)
    return path


def convert_to_pdf(path: Path, outdir: Path, demo: bool = False) -> Path:
    """Convert *path* to PDF using LibreOffice headless mode."""
    pdf = outdir / f"{path.stem}.pdf"
    if demo:
        logger.debug("[Demo] Convert %s → %s", path.name, pdf.name)
        return pdf
    outdir.mkdir(parents=True, exist_ok=True)
    res = safe_run(
        ["soffice", "--headless", "--convert-to", "pdf", "--outdir", str(outdir), str(path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if not (res and pdf.exists()):
        logger.warning("Conversion failed: %s", path.name)
        return path
    return pdf


def convert_google(path: Path, demo: bool = False) -> Path:
    """Stub-convert Google Office format to PDF by copying."""
    pdf = path.with_suffix(".pdf")
    if demo:
        logger.debug("[Demo] Google convert %s", path.name)
        return pdf
    try:
        shutil.copy2(path, pdf)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Google stub-convert failed %s: %s", path.name, exc)
        return path
    return pdf


# ---------------------------------------------------------------------------
# Group processing
# ---------------------------------------------------------------------------

def process_group(
    files: list[Path],
    names: list[str],
    outdir: Path,
    mode: OperationMode,
    password: str = "",
    demo: bool = False,
    optimize_archives: bool = False,
) -> tuple[str, list[str], list[str], dict[str, int]]:
    """Process a single similarity-group of files.

    Returns ``(label, file_names, summary_lines, action_counts)``.
    """
    raw = refine_label(names)
    label = pad_numbers(normalize_text(raw))
    target = outdir / label
    summary: list[str] = [f"[Group] '{label}' ({len(files)} files)"]
    file_list = [f.name for f in files]
    counts: dict[str, int] = defaultdict(int)

    if mode in (OperationMode.MOVE, OperationMode.COPY, OperationMode.CONVERT) and not demo:
        target.mkdir(parents=True, exist_ok=True)

    for f in files:
        try:
            if optimize_archives and f.suffix.lower() in ARCHIVE_EXTS:
                f = optimize_archive(f, target, demo)  # noqa: PLW2901
                summary.append(f"  Optimized {f.name}")
                counts["optimized"] += 1

            if mode in (OperationMode.MOVE, OperationMode.COPY):
                work = f
                if password:
                    work = remove_password(work, password, demo)
                    if work is not f:
                        counts["decrypted"] += 1
                base = pad_numbers(normalize_text(work.stem))
                destn = unique_name(target, base, work.suffix)
                dest = target / destn
                if demo:
                    summary.append(f"  [Demo] {mode.value} {work.name} → {label}/{destn}")
                else:
                    if mode is OperationMode.MOVE:
                        shutil.move(str(work), str(dest))
                    else:
                        shutil.copy2(str(work), str(dest))
                    summary.append(f"  {mode.value.title()}d {work.name} → {label}/{destn}")
                counts[f"{mode.value}d"] += 1

            elif mode is OperationMode.RENAME:
                work = f
                if password:
                    work = remove_password(work, password, demo)
                    if work is not f:
                        counts["decrypted"] += 1
                base = pad_numbers(f"{label}_{normalize_text(work.stem)}")
                newn = unique_name(work.parent, base, work.suffix)
                if demo:
                    summary.append(f"  [Demo] rename {work.name} → {newn}")
                else:
                    work.rename(work.parent / newn)
                    summary.append(f"  Renamed {work.name} → {newn}")
                counts["renamed"] += 1

            elif mode is OperationMode.DECRYPT:
                if password:
                    if demo:
                        summary.append(f"  [Demo] decrypt {f.name}")
                    else:
                        remove_password(f, password, False)
                        summary.append(f"  Decrypted {f.name}")
                    counts["decrypted"] += 1

            elif mode is OperationMode.CONVERT:
                if f.suffix.lower() in {".gdoc", ".gsheet", ".gslides"}:
                    outp = convert_google(f, demo)
                else:
                    outp = convert_to_pdf(f, target, demo)
                summary.append(f"  Converted {f.name} → {outp.name}")
                counts["converted"] += 1

        except Exception as exc:  # noqa: BLE001
            logger.warning("Skipping %s due to error: %s", f.name, exc)

    return label, file_list, summary, dict(counts)


# ---------------------------------------------------------------------------
# Directory utilities
# ---------------------------------------------------------------------------

def prune_empty_dirs(root: Path, demo: bool = False) -> Generator[Path, None, None]:
    """Yield (and optionally remove) empty directories under *root* bottom-up."""
    for dirpath, dirs, files in os.walk(root, topdown=False):
        p = Path(dirpath)
        if not any(p.iterdir()):
            if demo:
                logger.debug("[Demo] rmdir %s", p)
            else:
                try:
                    p.rmdir()
                except OSError as exc:
                    logger.warning("rmdir failed %s: %s", p, exc)
            yield p


def iter_supported_files(root: Path) -> Generator[Path, None, None]:
    """Yield all files under *root* whose extension is in SUPPORTED_EXTS."""
    for f in root.rglob("*"):
        if f.is_file() and f.suffix.lower() in SUPPORTED_EXTS:
            yield f
