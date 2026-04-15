#!/usr/bin/tcsh
#
# This script organizes files (pictures, videos, or any file)
# into directories based on the oldest date found.
#
# It uses this logic to determine the date:
#  1. If the file is recognized as a picture/video (via its extension),
#     try EXIF extraction for:
#         • CreateDate
#         • MediaCreateDate
#         • QuickTime:CreateDate
#
#  2. Otherwise (or if no EXIF date is found), attempt to extract a date from
#     the filename. Supported date patterns in the filename are:
#         a. YYYY[-_ ]MM[-_ ]DD (e.g. "20220315", "2022-03-15", "2022 03 15")
#         b. DD[-_ ]MM[-_ ]YYYY (e.g. "15032022")
#
#  3. As a fallback, use the file’s last modification date (FileModifyDate).
#
# Files are moved to: /mnt/t/newPictures/YYYY/MM
#
# Duplicate filename handling: If a file with the same name already exists, compute MD5
# checksums. If the content differs, append a counter to avoid overwriting.
#
# Progress messages are printed to the terminal while detailed information is logged to a logfile.
#

# Set the destination directory and log file.
set dest = "/mnt/t/newPicture3333"
mkdir -p "$dest"
set logfile = "$dest/exif_move_log.txt"

echo "=== Starting file organization ===" |& tee -a $logfile
echo "Working directory: `pwd`" |& tee -a $logfile
echo "Destination: $dest" |& tee -a $logfile
echo "" |& tee -a $logfile

# Process all files recursively while excluding the destination directory.
foreach file (`find . -type f `)
    echo "Processing file: $file" |& tee -a $logfile

    #
    # 0. Determine if file is a picture or video (based on extension).
    #
    set ext = `echo "$file" | awk -F. '{if (NF>1) {print tolower($NF);} else {print ""}}'`
    set use_exif = 0
    switch ($ext)
        case jpg:
        case jpeg:
        case png:
        case tiff:
        case tif:
        case bmp:
        case gif:
        case heic:
        case cr2:
        case nef:
        case arw:
        case dng:
        case mp4:
        case mov:
        case avi:
        case mkv:
        case wmv:
        case flv:
        case webm:
            set use_exif = 1
            breaksw
        default:
            set use_exif = 0
    endsw

    #
    # 1. Try to obtain the date using EXIF-derived metadata if the file is a picture/video.
    #
    if ( $use_exif == 1 ) then
        set date_val = "`exiftool -s -s -s -CreateDate \"$file\"`"
        if ("$date_val" == "") then
            set date_val = "`exiftool -s -s -s -MediaCreateDate \"$file\"`"
        endif
        if ("$date_val" == "") then
            set date_val = "`exiftool -s -s -s -QuickTime:CreateDate \"$file\"`"
        endif
    else
        set date_val = ""
    endif

    #
    # 2. If no metadata date was found, or if the file isn’t a picture/video,
    #    attempt to extract a date from the filename.
    #
    if ("$date_val" == "") then
        set fname = `basename "$file"`
        # Try pattern: YYYY[-_ ]MM[-_ ]DD
        set candidate = `echo "$fname" | grep -Eo '([0-9]{4}[-_ ]?[0-9]{2}[-_ ]?[0-9]{2})' | head -n1`
        if ("$candidate" != "") then
            set candidate_digits = `echo "$candidate" | sed 's/[^0-9]//g'`
            if ("$candidate_digits" != "") then
                set Y = `echo "$candidate_digits" | cut -c1-4`
                set M = `echo "$candidate_digits" | cut -c5-6`
                set D = `echo "$candidate_digits" | cut -c7-8`
                if ( ($Y + 0 >= 1900) && ($Y + 0 <= 2100) && ($M + 0 >= 1) && ($M + 0 <= 12) && ($D + 0 >= 1) && ($D + 0 <= 31) ) then
                    set date_val = "$Y:$M:$D"
                endif
            endif
        endif

        # If still no date, try pattern: DD[-_ ]MM[-_ ]YYYY
        if ("$date_val" == "") then
            set candidate2 = `echo "$fname" | grep -Eo '([0-9]{2}[-_ ]?[0-9]{2}[-_ ]?[0-9]{4})' | head -n1`
            if ("$candidate2" != "") then
                set candidate2_digits = `echo "$candidate2" | sed 's/[^0-9]//g'`
                if ("$candidate2_digits" != "") then
                    set D = `echo "$candidate2_digits" | cut -c1-2`
                    set M = `echo "$candidate2_digits" | cut -c3-4`
                    set Y = `echo "$candidate2_digits" | cut -c5-8`
                    if ( ($Y + 0 >= 1900) && ($Y + 0 <= 2100) && ($M + 0 >= 1) && ($M + 0 <= 12) && ($D + 0 >= 1) && ($D + 0 <= 31) ) then
                        set date_val = "$Y:$M:$D"
                    endif
                endif
            endif
        endif
    endif

    #
    # 3. As a final fallback, use FileModifyDate.
    #
    if ("$date_val" == "") then
       set date_val = "`exiftool -s -s -s -FileModifyDate \"$file\"`"
    endif

    #
    # Extract the year and month (assumed format "YYYY:MM:DD..." or similar).
    #
    set year = `echo "$date_val" | cut -c1-4`
    set month = `echo "$date_val" | cut -c6-7`
    
    # Prepare the target directory.
    set target_dir = "$dest/$year/$month"
    mkdir -p "$target_dir"
    
    #
    # 4. Determine destination file path and move the file.
    #
    set base = `basename "$file"`
    set target_file = "$target_dir/$base"
    
    # Duplicate filename handling:
    if (! -e "$target_file") then
        echo "Moving $file -> $target_file" |& tee -a $logfile
        mv "$file" "$target_file"
    else
        # A file with the same name already exists.
        # Compute MD5 checksums.
        set src_hash = `md5sum "$file" | awk '{print $1}'`
        set dest_hash = `md5sum "$target_file" | awk '{print $1}'`
        
        if ("$src_hash" == "$dest_hash") then
            echo "Duplicate file (identical content), skipping: $file" |& tee -a $logfile
        else
            # Files differ. Append a counter to create a new filename.
            set counter = 1
            set filename_no_ext = "$base"
            set extension = ""
            if ("$base" =~ *.*) then
                set filename_no_ext = `echo "$base" | sed 's/\(.*\)\..*/\1/'`
                set extension = `echo "$base" | sed 's/.*\.\(.*\)/\1/'`
            endif
            
            while ( -e "$target_dir/${filename_no_ext}_$counter" )
                if ("$extension" != "") then
                    if ( -e "$target_dir/${filename_no_ext}_$counter.$extension" ) then
                        @ counter++
                        continue
                    else
                        break
                    endif
                else
                    break
                endif
            end
            
            if ("$extension" != "") then
                set new_target_file = "$target_dir/${filename_no_ext}_$counter.$extension"
            else
                set new_target_file = "$target_dir/${filename_no_ext}_$counter"
            endif
            
            echo "Name collision with different content. Moving $file -> $new_target_file" |& tee -a $logfile
            mv "$file" "$new_target_file"
        endif
    endif

end

echo "Organization complete." |& tee -a $logfile
echo "Cleaning up empty directories..." |& tee -a $logfile
find . -type d -empty -exec rmdir -v {} \; |& tee -a $logfile
echo "All operations finished." |& tee -a $logfile
