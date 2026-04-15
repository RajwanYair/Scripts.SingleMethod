import os
import shutil
import subprocess
import hashlib
import datetime
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict

# Third-party libraries
import magic
from mutagen.mp3 import MP3
from mutagen.flac import FLAC
from mutagen.aac import AAC
from pikepdf import Pdf
from tika import parser

# Check if ExifTool, FFmpeg, MediaInfo, PyPDF2, and Mutagen are installed
def check_utility(utility_name):
    try:
        subprocess.run([utility_name, "-h"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        return True
    except FileNotFoundError:
        return False
    except subprocess.CalledProcessError:
        return False

# Utility setup
ExifTool_installed = check_utility("exiftool")
FFmpeg_installed = check_utility("ffmpeg")
MediaInfo_installed = check_utility("mediainfo")
Mutagen_installed = check_utility("mutagen")
Tika_installed = check_utility("java")  # Tika requires Java runtime
PyPDF2_installed = check_utility("pdftotext")  # For PyPDF2 use pdf2text instead in subprocess if needed

# Get metadata from file (supports ExifTool, FFmpeg, MediaInfo, etc.)
def get_metadata(file_path):
    metadata = {}
    try:
        if ExifTool_installed:
            metadata = get_exiftool_metadata(file_path)
        elif FFmpeg_installed and file_path.suffix in ['.mp4', '.avi', '.mov']:
            metadata = get_ffmpeg_metadata(file_path)
        elif MediaInfo_installed:
            metadata = get_mediainfo_metadata(file_path)
        elif Mutagen_installed and file_path.suffix in ['.mp3', '.flac', '.aac']:
            metadata = get_mutagen_metadata(file_path)
        elif PyPDF2_installed and file_path.suffix == '.pdf':
            metadata = get_pypdf2_metadata(file_path)
        elif Tika_installed and file_path.suffix in ['.docx', '.xlsx', '.pptx', '.odt']:
            metadata = get_tika_metadata(file_path)
    except Exception as e:
        print(f"Error extracting metadata from {file_path}: {e}")
    return metadata

# ExifTool metadata extraction
def get_exiftool_metadata(file_path):
    result = subprocess.run(["exiftool", "-DateTimeOriginal", file_path], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    metadata = {}
    if result.returncode == 0:
        output = result.stdout.decode().strip()
        date_str = output.split(":")[-1].strip()
        metadata['year'], metadata['month'], metadata['day'] = map(int, date_str.split(":"))
    return metadata

# FFmpeg metadata extraction
def get_ffmpeg_metadata(file_path):
    result = subprocess.run(["ffmpeg", "-i", str(file_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    metadata = {}
    if result.returncode == 0:
        output = result.stderr.decode()
        date_line = next((line for line in output.split("\n") if "Creation Time" in line), None)
        if date_line:
            date_str = date_line.split(":")[-1].strip()
            datetime_obj = datetime.datetime.strptime(date_str, "%Y-%m-%d %H:%M:%S")
            metadata['year'] = datetime_obj.year
            metadata['month'] = datetime_obj.month
            metadata['day'] = datetime_obj.day
    return metadata

# MediaInfo metadata extraction
def get_mediainfo_metadata(file_path):
    result = subprocess.run(["mediainfo", "--Output=JSON", str(file_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    metadata = {}
    if result.returncode == 0:
        output = result.stdout.decode()
        data = json.loads(output)
        if 'general' in data:
            creation_date = data['general'].get('file_creation_date', None)
            if creation_date:
                datetime_obj = datetime.datetime.strptime(creation_date, "%Y-%m-%dT%H:%M:%S")
                metadata['year'] = datetime_obj.year
                metadata['month'] = datetime_obj.month
                metadata['day'] = datetime_obj.day
    return metadata

# Mutagen metadata extraction
def get_mutagen_metadata(file_path):
    metadata = {}
    try:
        if file_path.suffix == '.mp3':
            audio = MP3(file_path)
        elif file_path.suffix == '.flac':
            audio = FLAC(file_path)
        elif file_path.suffix == '.aac':
            audio = AAC(file_path)
        # Example for MP3
        if 'TDRC' in audio.tags:  # Tag for creation year
            year = audio.tags['TDRC']
            metadata['year'] = int(year) if year else None
    except Exception as e:
        print(f"Error extracting audio metadata: {e}")
    return metadata

# PDF metadata extraction
def get_pypdf2_metadata(file_path):
    metadata = {}
    try:
        pdf = Pdf.open(file_path)
        metadata['year'] = pdf.docinfo.get('/CreationDate', None)
    except Exception as e:
        print(f"Error extracting PDF metadata: {e}")
    return metadata

# Tika metadata extraction
def get_tika_metadata(file_path):
    metadata = {}
    try:
        raw = parser.from_file(str(file_path))
        metadata['year'] = raw['metadata'].get('Creation-Date', None)
    except Exception as e:
        print(f"Error extracting Tika metadata: {e}")
    return metadata

# Handle file renaming if duplicates exist
def handle_duplicates(file_path, dest_path):
    if dest_path.exists():
        if os.path.getsize(file_path) == os.path.getsize(dest_path):
            if file_hash(file_path) == file_hash(dest_path):
                return None  # Identical file, skip
            else:
                # Append counter to the filename
                base, ext = dest_path.stem, dest_path.suffix
                counter = 1
                new_dest = dest_path.with_name(f"{base}_{counter}{ext}")
                while new_dest.exists():
                    counter += 1
                    new_dest = dest_path.with_name(f"{base}_{counter}{ext}")
                return new_dest
        return dest_path
    return None

# Compute file hash (MD5)
def file_hash(file_path):
    hash_md5 = hashlib.md5()
    with open(file_path, 'rb') as f:
        for chunk in iter(lambda: f.read(4096), b""):
            hash_md5.update(chunk)
    return hash_md5.hexdigest()

# Main processing function
def process_file(file_path, dest_base):
    if not file_path.is_file():
        return
    
    # Get metadata
    metadata = get_metadata(file_path)
    if not metadata.get('year', None):
        return  # Ignore files with year "0000" or no metadata

    year, month = metadata['year'], metadata['month']
    ext = file_path.suffix.lower().strip('.')
    
    # Build destination directory
    dest_dir = dest_base / ext / str(year) / f"{month:02d}"
    dest_dir.mkdir(parents=True, exist_ok=True)
    
    # Handle duplicates
    dest_path = dest_dir / file_path.name
    dest_path = handle_duplicates(file_path, dest_path)
    
    if dest_path:
        shutil.move(file_path, dest_path)  # Move the file to its destination

# Multithreading for concurrent processing of files
def organize_files(src_dir, dest_base):
    files_to_process = list(Path(src_dir).rglob('*'))
    with ThreadPoolExecutor(max_workers=16) as executor:
        executor.map(lambda file: process_file(file, dest_base), files_to_process)

# Example usage
if __name__ == "__main__":
    source_directory = "/mnt/t/ReadEra"
    destination_directory = "/mnt/t/newDir"
    
    organize_files(source_directory, Path(destination_directory))
