#!/usr/bin/env perl
use strict;
use warnings;
use Getopt::Long;
use File::Find;
use File::Copy;
use File::Path qw(make_path remove_tree);
use File::Basename;
use File::Spec;
use Digest::MD5;
use POSIX qw(strftime);
use Cwd;
use Fcntl qw(:flock);
use JSON;
use Image::ExifTool qw(:Public);

# For multi-threading on Windows:
use if $^O eq 'MSWin32', 'threads';
use if $^O eq 'MSWin32', 'Thread::Queue';

# For CPU detection (cross-platform)
use Sys::CPU;

###############################################################################
# GLOBAL VARIABLES & DEFAULT OPTIONS
###############################################################################

# Default destination directory (adjust as needed)
my $DEST = '/mnt/t/newPictures';

# Transfer mode: "copy" (default) or "move"
my $ACTION = 'copy';

# Enable series grouping by default
my $GROUP_SIMILAR = 1;

# Number of parallel threads; if not set, auto-detect using Sys::CPU or environment variable on Windows
my $THREADS;
GetOptions("dest=s"    => \$DEST,
           "action=s"  => \$ACTION,      # Allowed values: copy or move
           "threads=i" => \$THREADS,
           "no-group"  => sub { $GROUP_SIMILAR = 0 },
           "help"      => sub { usage(); exit 0; }
          ) or usage();

# Auto-detect number of CPU cores if THREADS is not provided.
$THREADS //= ( Sys::CPU::cpu_count() || ($^O eq "MSWin32" ? $ENV{'NUMBER_OF_PROCESSORS'} : 4) );

# Log file using File::Spec for cross-platform paths.
my $LOGFILE = File::Spec->catfile($DEST, "exif_move_log.txt");

# Supported file extensions
my %SUPPORTED_EXT = map { $_ => 1 } qw(
    jpg png tif bmp gif heic cr2 nef arw dng svg ai hdr raf
    mp4 mov avi mkv wmv flv webm asf mxf mts rm swf mod 3gp m4v
    mp3 ogg wav flac aac m4a wma alac voc au amr m4b
    zip rar 7z tar gz bz2 xz iso
    docx pdf pptx xlsx odt ods odp epub rtf txt csv mobi azw3 fb2 lit
    wmf
    gdoc gsheet gslide gdraw gform gtable
);

# Password-protected file extensions and candidate passwords.
my @PASSWORD_LIST = ("@Manhwa_Arena", "\\@Manhwa_Arena");
my %PASSWORD_PROTECTED_EXT = map { $_ => 1 } qw(pdf docx xlsx pptx zip cbz cb7 cbt);

# MD5-cache for duplicate detection.
my %md5_cache;

###############################################################################
# USAGE MESSAGE
###############################################################################
sub usage {
    print <<"USAGE";
Usage: perl $0 [--dest <destination_directory>] [--action copy|move] [--threads <number>] [--no-group]

Options:
  --dest      Destination directory to store organized files.
  --action    File transfer mode: "copy" (default) or "move".
  --threads   Number of parallel threads (default: auto-detected).
  --no-group  Disable grouping of similar (series) files.
USAGE
}

###############################################################################
# UTILITY FUNCTIONS
###############################################################################

# Check whether a command exists in the PATH.
sub command_exists {
    my ($cmd) = @_;
    my $which = `which $cmd 2>/dev/null`;
    return $which ? 1 : 0;
}

# Check external dependencies; warn the user if any are missing.
sub check_dependencies {
    my %tools = (
         'exiftool'  => 'sudo apt-get install libimage-exiftool-perl (or choco install exiftool)',
         'mediainfo' => 'sudo apt-get install mediainfo (or choco install mediainfo)',
         'ffmpeg'    => 'sudo apt-get install ffmpeg (or choco install ffmpeg)',
         '7z'        => 'sudo apt-get install p7zip-full (or choco install 7zip.install)',
    );
    foreach my $tool (keys %tools) {
        unless (command_exists($tool)) {
            print "WARNING: $tool not found. To install, run: $tools{$tool}\n";
        }
    }
}
check_dependencies();

# Detect GPU information using "nvidia-smi" (if available). Works on both Linux and Windows.
sub detect_gpu_info {
    if (command_exists("nvidia-smi")) {
        # Query GPU name (requires nvidia-smi version that supports --query-gpu)
        my $gpu_name = `nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null`;
        chomp($gpu_name);
        return $gpu_name if $gpu_name;
    }
    return "";
}
my $GPU_INFO = detect_gpu_info();
if ($GPU_INFO) {
    file_log("GPU detected: $GPU_INFO");
}

# Clean (sanitize) a filename by replacing non-word characters with an underscore.
sub clean_filename {
    my ($filename) = @_;
    $filename =~ s/[^\w\.-]+/_/g;
    $filename =~ s/_+/_/g;
    $filename =~ s/^_+//;
    return $filename;
}

# If the file’s name isn’t “clean,” rename it.
sub update_filename_if_needed {
    my ($filepath) = @_;
    my $base = basename($filepath);
    my $cf = clean_filename($base);
    if ($cf ne $base) {
        my $dir    = dirname($filepath);
        my $new_fp = File::Spec->catfile($dir, $cf);
        if (rename $filepath, $new_fp) {
            file_log("Renamed file '$base' to '$cf'.");
            return $new_fp;
        } else {
            file_log("Error renaming file $filepath: $!");
            return $filepath;
        }
    }
    return $filepath;
}

# Normalize the file extension (e.g. convert .cbz to .zip, .tiff to .tif, etc.)
sub normalize_ext {
    my ($ext) = @_;
    $ext =~ s/^\.//; 
    $ext = lc $ext;
    $ext = "zip" if $ext eq "cbz";
    $ext = "rar" if $ext eq "cbr";
    $ext = "tif" if $ext eq "tiff";
    $ext = "jpg" if $ext eq "jpeg";
    $ext = "docx" if $ext eq "doc";
    $ext = "xlsx" if $ext eq "xls";
    $ext = "pptx" if $ext eq "ppt";
    return $ext;
}

# (Stub) Translate text to English – here we simply replace spaces with underscores.
sub translate_to_english {
    my ($text) = @_;
    $text =~ s/\s+/_/g;
    return $text;
}

# Process the name part of a filename for translation and sanitization.
sub process_filename_name {
    my ($name) = @_;
    my @words = split /_+/, $name;
    my @processed = map { translate_to_english($_) } @words;
    return join "_", @processed;
}

# Generate a new target filename:
# – Remove any previous 8-digit date prefix;
# – Prepend the new date (in YYYYMMDD format);
# – Re-process the remainder of the name.
sub generate_new_target_filename {
    my ($filepath, $date_prefix) = @_;
    my $base = basename($filepath);
    $base = clean_filename($base);
    $base =~ s/^\d{8}_//;            # Remove any old date prefix
    my ($name_part, $ext) = $base =~ /^(.*?)(\.[^.]+)?$/;
    $ext = defined($ext) ? $ext : "";
    my $new_filename = $date_prefix . "_" . process_filename_name($name_part) . $ext;
    $new_filename =~ s/\s+/_/g;
    return $new_filename;
}

# Log messages with a timestamp; uses flock to synchronize writes.
sub file_log {
    my ($message) = @_;
    my $ts   = strftime("[%Y-%m-%d %H:%M:%S]", localtime);
    my $full = "$ts $message\n";
    if (open(my $fh, '>>', $LOGFILE)) {
         flock($fh, LOCK_EX);
         print $fh $full;
         flock($fh, LOCK_UN);
         close($fh);
    }
}

###############################################################################
# METADATA EXTRACTION FUNCTIONS
###############################################################################

# Get date from file stat (using modified time). (Birth time is rarely available cross‑platform.)
sub get_date_stat {
    my ($filepath) = @_;
    my @stats = stat($filepath);
    if (@stats) {
        my $ts = $stats[9];  # st_mtime
        my $date = strftime("%Y:%m:%d", localtime($ts));
        return $date;
    }
    file_log("Error in get_date_stat for $filepath: stat failed");
    return "";
}

# Extract metadata date via exiftool.
sub get_date_exif {
    my ($filepath) = @_;
    return "" unless command_exists("exiftool");
    for my $tag ( "-CreateDate", "-MediaCreateDate", "-QuickTime:CreateDate", "-ASF:FileCreateDate" ) {
        my $cmd = "exiftool -s -s -s $tag " . quotemeta($filepath) . " 2>/dev/null";
        my $out = `$cmd`;
        chomp $out;
        return $out if $out;
    }
    return "";
}

# (Stub) Tikara extraction – not implemented.
sub get_date_tikara {
    my ($filepath) = @_;
    return "";
}

# Extract date from video metadata using mediainfo.
sub get_date_mediainfo {
    my ($filepath) = @_;
    return "" unless command_exists("mediainfo");
    my $json_output = `mediainfo --Output=JSON ` . quotemeta($filepath) . " 2>/dev/null";
    my $date = "";
    if ($json_output) {
        eval {
            my $data = decode_json($json_output);
            if (exists $data->{media}{track}) {
                foreach my $track (@{ $data->{media}{track} }) {
                    for my $key ("Encoded_Date", "Tagged_Date") {
                        if (exists $track->{$key} and $track->{$key} =~ /(\d{4})-(\d{2})-(\d{2})/) {
                            $date = "$1:$2:$3";
                            last;
                        }
                    }
                    last if $date;
                }
            }
        };
    }
    return $date;
}

# (Stub) EPUB/ebook metadata extraction.
sub get_date_ebook {
    my ($filepath) = @_;
    my ($ext) = $filepath =~ /\.([^.]+)$/;
    return "" unless defined $ext and lc($ext) eq "epub";
    # You might use EBook::EPUB here if installed.
    return "";
}

# Use Perl’s Image::ExifTool module to extract the original date.
sub get_date_exif_pil {
    my ($filepath) = @_;
    my $exifTool = Image::ExifTool->new;
    $exifTool->ExtractInfo($filepath);
    my $value = $exifTool->GetValue('DateTimeOriginal') || $exifTool->GetValue('DateTime');
    if ($value and $value =~ /^(\d{4}):(\d{2}):(\d{2})/) {
        return "$1:$2:$3";
    }
    return "";
}

# (Stub) Hachoir extraction – not implemented.
sub get_date_hachoir {
    my ($filepath) = @_;
    return "";
}

# Try to extract a date from the filename (e.g. 20230315 or 15_03_2023 format).
sub get_date_from_filename {
    my ($filepath) = @_;
    my $bname = basename($filepath);
    if ($bname =~ /(\d{4})[-_\s]?(\d{2})[-_\s]?(\d{2})/) {
        my ($Y, $M, $D) = ($1, $2, $3);
        return "$Y:$M:$D" if $Y >= 1900 and $Y <= 2100 and $M >= 1 and $M <= 12 and $D >= 1 and $D <= 31;
    }
    if ($bname =~ /(\d{2})[-_\s]?(\d{2})[-_\s]?(\d{4})/) {
        my ($D, $M, $Y) = ($1, $2, $3);
        return "$Y:$M:$D" if $Y >= 1900 and $Y <= 2100 and $M >= 1 and $M <= 12 and $D >= 1 and $D <= 31;
    }
    return "";
}

# Extract file modification date via exiftool.
sub get_date_filemodify {
    my ($filepath) = @_;
    return "" unless command_exists("exiftool");
    my $cmd = "exiftool -s -s -s -FileModifyDate " . quotemeta($filepath) . " 2>/dev/null";
    my $out = `$cmd`;
    chomp $out;
    return $out;
}

# Chain metadata extraction methods in order. Returns the first non-empty result.
sub extract_date {
    my ($filepath) = @_;
    my @methods = (
        \&get_date_stat,
        \&get_date_exif,
        \&get_date_tikara,
        \&get_date_mediainfo,
        \&get_date_ebook,
        \&get_date_exif_pil,
        \&get_date_hachoir,
        \&get_date_from_filename,
        \&get_date_filemodify,
    );
    foreach my $method (@methods) {
        my $d = $method->($filepath);
        return $d if $d;
    }
    return "";
}

###############################################################################
# PASSWORD REMOVAL FUNCTIONS
###############################################################################

# Remove PDF passwords via qpdf.
sub remove_pdf_password {
    my ($filepath, $passwords_ref) = @_;
    return 1 unless -e $filepath;
    if (command_exists("qpdf")) {
        my $output = `qpdf --show-encryption ` . quotemeta($filepath) . " 2>/dev/null";
        if ($output !~ /encrypted/i) {
            return 1;
        }
        foreach my $pwd (@$passwords_ref) {
            my $temp_path = $filepath . ".temp";
            my $cmd = "qpdf --password=" . quotemeta($pwd) . " --decrypt " .
                      quotemeta($filepath) . " " . quotemeta($temp_path) . " 2>/dev/null";
            if (system($cmd) == 0) {
                rename $temp_path, $filepath;
                file_log("Removed password from PDF $filepath using password: $pwd");
                return 1;
            }
        }
        file_log("Warning: Failed to remove password from PDF $filepath.");
        return 1;
    } else {
        file_log("qpdf not available; cannot remove PDF password.");
        return 1;
    }
}

# Remove Office document passwords using msoffcrypto-cli.
sub remove_office_password {
    my ($filepath, $passwords_ref) = @_;
    my ($ext) = $filepath =~ /\.([^.]+)$/;
    return 1 unless defined($ext) and ($ext eq "docx" or $ext eq "xlsx" or $ext eq "pptx");
    return 1 unless command_exists("msoffcrypto-cli");
    foreach my $pwd (@$passwords_ref) {
        my $temp_path = $filepath . ".temp";
        my $cmd = "msoffcrypto-cli " . quotemeta($filepath) . " " . quotemeta($temp_path)
                . " -p " . quotemeta($pwd) . " 2>/dev/null";
        if (system($cmd) == 0) {
            rename $temp_path, $filepath;
            file_log("Decrypted Office file $filepath using password: $pwd");
            return 1;
        }
    }
    file_log("Warning: Failed to remove password from Office file $filepath.");
    return 1;
}

# Remove ZIP file passwords using 7z.
sub remove_zip_password {
    my ($filepath, $passwords_ref) = @_;
    return 1 unless -e $filepath;
    if (command_exists("7z")) {
        my $list_cmd    = "7z l " . quotemeta($filepath) . " 2>/dev/null";
        my $list_output = `$list_cmd`;
        # If not encrypted, nothing needs to be done.
        if ($list_output =~ /Encrypted\s*=\s*No/i) {
            return 1;
        }
        foreach my $pwd (@$passwords_ref) {
            my $temp_dir = $filepath . ".temp_dir";
            make_path($temp_dir);
            my $extract_cmd = "7z x " . quotemeta($filepath) . " -o" . quotemeta($temp_dir)
                            . " -p" . quotemeta($pwd) . " -y 2>/dev/null";
            if (system($extract_cmd) == 0) {
                my $new_zip = $filepath . ".new";
                my $create_cmd = "7z a " . quotemeta($new_zip) . " \"" . $temp_dir . "/*\" -y 2>/dev/null";
                if (system($create_cmd) == 0) {
                    rename $new_zip, $filepath;
                    file_log("Removed password from ZIP file $filepath using password: $pwd");
                    remove_tree($temp_dir);
                    return 1;
                }
                remove_tree($temp_dir);
            }
        }
        file_log("Warning: Failed to remove password from ZIP file $filepath.");
        return 1;
    } else {
        file_log("7z not available; cannot remove ZIP password.");
        return 1;
    }
}

# Dispatch password removal based on file extension.
sub remove_file_password {
    my ($filepath, $passwords_ref) = @_;
    my ($ext) = $filepath =~ /\.([^.]+)$/;
    $ext = normalize_ext($ext // "");
    return 1 unless exists $PASSWORD_PROTECTED_EXT{$ext};
    if ($ext eq "pdf") {
        return remove_pdf_password($filepath, $passwords_ref);
    } 
    elsif ($ext eq "docx" or $ext eq "xlsx" or $ext eq "pptx") {
        return remove_office_password($filepath, $passwords_ref);
    } 
    elsif ($ext eq "zip" or $ext eq "cbz" or $ext eq "cb7" or $ext eq "cbt") {
        return remove_zip_password($filepath, $passwords_ref);
    }
    return 1;
}

###############################################################################
# MD5 CHECKSUM (WITH CACHING)
###############################################################################
sub md5sum {
    my ($filepath) = @_;
    return $md5_cache{$filepath} if exists $md5_cache{$filepath};
    my $md5 = Digest::MD5->new;
    if (open(my $fh, '<', $filepath)) {
        binmode($fh);
        $md5->addfile($fh);
        close($fh);
        $md5_cache{$filepath} = $md5->hexdigest;
        return $md5_cache{$filepath};
    } else {
        file_log("Error computing MD5 for $filepath: $!");
        return "";
    }
}

###############################################################################
# FILE TRANSFER (COPY OR MOVE)
###############################################################################
sub transfer_file {
    my ($src, $dst) = @_;
    if ($ACTION eq "move") {
        move($src, $dst) or file_log("Error moving $src to $dst: $!");
    }
    else {
        copy($src, $dst) or file_log("Error copying $src to $dst: $!");
    }
}

###############################################################################
# SERIES GROUPING (GROUP SIMILAR FILES)
###############################################################################

# Simple similarity function based on the longest common substring.
sub simple_similarity {
    my ($s1, $s2) = @_;
    my $lcs = longest_common_substring($s1, $s2);
    my $minlen = length($s1) < length($s2) ? length($s1) : length($s2);
    return $minlen ? ( length($lcs) / $minlen ) : 0;
}

# Naively compute the longest common substring.
sub longest_common_substring {
    my ($s1, $s2) = @_;
    my $max = "";
    for my $i (0 .. length($s1)-1) {
        for my $j (1 .. length($s1)-$i) {
            my $sub = substr($s1, $i, $j);
            if (index($s2, $sub) != -1 and length($sub) > length($max)) {
                $max = $sub;
            }
        }
    }
    return $max;
}

# Group files in a folder that have very similar names according to the threshold.
sub group_similar_files_in_folder {
    my ($folder, $threshold) = @_;
    $threshold //= 0.9;
    opendir(my $dh, $folder) or do {
        file_log("Error opening folder $folder: $!");
        return;
    };
    my @files = grep { -f File::Spec->catfile($folder, $_) } readdir($dh);
    closedir($dh);
    my %base_names;
    foreach my $f (@files) {
        (my $name = $f) =~ s/^\d{8}_//;
        $base_names{$f} = $name;
    }
    my %groups;
    foreach my $f1 (keys %base_names) {
        foreach my $f2 (keys %base_names) {
            next if $f1 ge $f2;
            my $sim = simple_similarity($base_names{$f1}, $base_names{$f2});
            if ($sim >= $threshold) {
                $groups{$f1} //= {};
                $groups{$f1}{$f1} = 1;
                $groups{$f1}{$f2} = 1;
            }
        }
    }
    foreach my $group (values %groups) {
        my @group_files = sort keys %$group;
        next if @group_files < 2;
        my $series_folder = File::Spec->catfile($folder, "series_$group_files[0]");
        make_path($series_folder);
        foreach my $fname (@group_files) {
            my $src = File::Spec->catfile($folder, $fname);
            my $dst = File::Spec->catfile($series_folder, $fname);
            if (move($src, $dst)) {
                file_log("Grouped $fname into series folder $series_folder");
            }
            else {
                file_log("Error grouping file $fname: $!");
            }
        }
    }
}

###############################################################################
# FILE DISCOVERY: RECURSIVELY GATHER FILES
###############################################################################
my @all_files;
sub gather_files {
    my ($root_dir) = @_;
    @all_files = ();
    find(sub { push @all_files, $File::Find::name if -f $_ }, $root_dir);
    return @all_files;
}

###############################################################################
# PROCESS A SINGLE FILE
###############################################################################
sub process_file {
    my ($filepath) = @_;
    $filepath = update_filename_if_needed($filepath);
    
    # Normalize file extension.
    my ($ext) = $filepath =~ /\.([^.]+)$/;
    $ext = normalize_ext($ext // "");
    
    # Rename file if extension isn’t correct.
    if ($filepath !~ /\.$ext$/) {
        my $new_fp = $filepath;
        $new_fp =~ s/\.[^.]+$/.$ext/;
        if (rename $filepath, $new_fp) {
            file_log("Renamed extension for $filepath to $new_fp");
            $filepath = $new_fp;
        }
        else {
            file_log("Error renaming file $filepath: $!");
        }
    }
    
    # Skip unsupported files.
    unless (exists $SUPPORTED_EXT{$ext}) {
        file_log("Skipping unsupported file: $filepath");
        return;
    }
    
    # Remove password if needed.
    if (exists $PASSWORD_PROTECTED_EXT{$ext}) {
        remove_file_password($filepath, \@PASSWORD_LIST);
    }
    
    file_log("Processing file: $filepath");
    my $d_val = extract_date($filepath);
    unless ($d_val) {
        file_log("Could not determine date for $filepath. Skipping.");
        return;
    }
    
    # Convert date to YYYYMMDD format.
    my $date_pref = $d_val;
    $date_pref =~ s/://g;
    my ($year, $month) = ($date_pref =~ /^(\d{4})(\d{2})/);
    my $target_dir = File::Spec->catdir($DEST, $ext, $year, $month);
    make_path($target_dir);
    my $new_name = generate_new_target_filename($filepath, $date_pref);
    my $target_file = File::Spec->catfile($target_dir, $new_name);
    
    # If the file does not exist at the target, transfer it; else check for duplicates.
    if (! -e $target_file) {
        file_log("Transferring $filepath -> $target_file");
        transfer_file($filepath, $target_file);
    }
    else {
        my $same = 0;
        eval {
            if (-s $filepath == -s $target_file and md5sum($filepath) eq md5sum($target_file)) {
                $same = 1;
            }
        };
        if ($same) {
            file_log("Identical duplicate for $filepath. Skipping transfer.");
        }
        else {
            my $cnt = 1;
            my ($base, $extpart) = $new_name =~ /^(.*?)(\.[^.]+)$/;
            my $new_target = File::Spec->catfile($target_dir, "${base}_${cnt}$extpart");
            while (-e $new_target) {
                $cnt++;
                $new_target = File::Spec->catfile($target_dir, "${base}_${cnt}$extpart");
            }
            file_log("Name collision. Transferring $filepath -> $new_target");
            transfer_file($filepath, $new_target);
        }
    }
}

###############################################################################
# PARALLEL PROCESSING: CROSS-PLATFORM APPROACH
###############################################################################

# Worker thread for Windows (using threads and Thread::Queue)
sub worker_thread {
    my $q = shift;
    while (defined(my $fp = $q->dequeue_nb())) {
        process_file($fp);
    }
}

###############################################################################
# MAIN FUNCTION
###############################################################################
sub main {
    # Ensure destination directory exists.
    unless (-d $DEST) {
        make_path($DEST);
    }
    open(my $logfh, '>', $LOGFILE);
    print $logfh "=== Starting File Organization ===\n";
    close($logfh);
    
    my $start_dir = getcwd();
    file_log("Working directory: $start_dir");
    file_log("Destination: $DEST");
    file_log("Transfer mode: $ACTION");
    file_log("Using $THREADS parallel threads.");
    
    # Gather files from the working directory.
    my @files = gather_files($start_dir);
    # Exclude files already within the destination.
    @files = grep { index(File::Spec->rel2abs($_), File::Spec->rel2abs($DEST)) ? 1 : 0 } @files;
    file_log("Total files to process: " . scalar(@files));
    
    # CROSS-PLATFORM PARALLEL PROCESSING:
    if ($^O eq 'MSWin32') {
        # Use threads and Thread::Queue on Windows.
        my $q = Thread::Queue->new(@files);
        my @thr;
        for (1 .. $THREADS) {
            push @thr, threads->create(\&worker_thread, $q);
        }
        $q->end();
        $_->join for @thr;
    }
    else {
        # On Linux/Unix, use Parallel::ForkManager.
        use Parallel::ForkManager;
        my $pm = Parallel::ForkManager->new($THREADS);
        foreach my $fp (@files) {
            $pm->start and next;
            process_file($fp);
            $pm->finish;
        }
        $pm->wait_all_children;
    }
    file_log("File Organization Complete.");
    
    # Optionally group similar files into series folders.
    if ($GROUP_SIMILAR) {
        file_log("Starting to group similar files into series...");
        find(sub { 
            if (-d $_) { 
                group_similar_files_in_folder($_); 
            } 
        }, $DEST);
    }
    
    # Clean up empty directories in the source.
    find(sub {
        if (-d $_) {
            opendir(my $dh, $_);
            my @entries = grep { $_ ne '.' and $_ ne '..' } readdir($dh);
            closedir($dh);
            unless (@entries) {
                rmdir($_);
                file_log("Removed empty directory: $_");
            }
        }
    }, $start_dir);
    file_log("All operations finished.");
}

main();

__END__

=pod

=head1 NAME

SortPictures_improved.pl - High-Performance Multi-Platform File Organizer with CPU & GPU Detection

=head1 DESCRIPTION

This enhanced Perl script organizes files by creation date, removes passwords from protected files,
extracts metadata using various methods, groups similar files into series folders, and processes files
in parallel using CPU cores on both Linux and Windows. Additionally, it detects available GPUs via nvidia-smi
and logs GPU details.

=head1 DEPENDENCIES

=over 4

=item * Perl Modules: L<Getopt::Long>, L<File::Find>, L<File::Copy>, L<File::Path>, L<File::Basename>,
L<File::Spec>, L<Digest::MD5>, L<POSIX>, L<Cwd>, L<Fcntl>, L<JSON>, L<Image::ExifTool>, L<Parallel::ForkManager>,
L<Sys::CPU>, L<Thread::Queue> (on Windows)

=item * External Tools:
  exiftool, mediainfo, ffmpeg, qpdf, 7z, and optionally msoffcrypto-cli.
  GPU detection requires nvidia-smi.

=back

=head1 USAGE

  perl SortPictures_improved.pl [--dest <destination_directory>] [--action copy|move]
                                 [--threads <number>] [--no-group]

=head1 AUTHOR

Your Name

=cut
