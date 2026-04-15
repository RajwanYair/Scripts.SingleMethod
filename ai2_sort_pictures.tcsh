#!/usr/bin/tcsh
#
# This script organizes files (pictures, videos, or any file)
# into directories based on the oldest date found.
#
# It uses the following logic to determine the date:
#   1. Check EXIF metadata for:
#         a. CreateDate
#         b. MediaCreateDate
#         c. QuickTime:CreateDate
#
#   2. If no metadata date is available, then check the filename
#      for a date pattern in one of these formats:
#         a. YYYY[-_ ]MM[-_ ]DD
#         b. DD[-_ ]MM[-_ ]YYYY
#
#   3. If still no date is found, use FileModifyDate.
#
# Files are moved to: /mnt/t/newPictures/YYYY/MM
#
# Duplicate file handling: if a destination file exists and its content
# differs, append a counter to the filename. (Files with the same content are skipped.)
#
# Progress messages are printed to the terminal and detailed information is
# logged to a logfile in the destination directory.
#

# Set the destination directory and log file.
set dest = "/mnt/t/newPictures"
mkdir -p "$dest"
set logfile = "$dest/exif_move_log.txt"

echo "=== Starting file organization ===" |& tee -a $logfile
echo "Working directory: `pwd`" |& tee -a $logfile
echo "Destination: $dest" |& tee -a $logfile
echo "" |& tee -a $logfile

# Process all files recursively while excluding destination directory.
foreach file (`find . -type f -not -path "$dest/*"`)
    echo "Processing file: $file" |& tee -a $logfile

    # 1. Try to get date from EXIF metadata.
    set date_val = ""
    set date_val = "`exiftool -s -s -s -CreateDate \"$file\"`"
    if ("$date_val" == "") then
        set date_val = "`exiftool -s -s -s -MediaCreateDate \"$file\"`"
    endif
    if ("$date_val" == "") then
        set date_val = "`exiftool -s -s -s -QuickTime:CreateDate \"$file\"`"
    endif

    # 2. If no metadata date found, try the filename for a date pattern.
    if ("$date_val" == "") then
        set fname = `basename "$file"`
        
        # First try pattern: YYYY[-_ ]MM[-_ ]DD (e.g. "20220315", "2022-03-15", or "2022 03 15")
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
        
        # If still no date, try pattern: DD[-_ ]MM[-_ ]YYYY (e.g. "15032022")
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

    # 3. Fallback: If no date has yet been found, use FileModifyDate.
    if ("$date_val" == "") then
       set date_val = "`exiftool -s -s -s -FileModifyDate \"$file\"`"
    endif

    # Extract year and month (assuming format "YYYY:MM:DD..." for metadata)
    set year = `echo "$date_val" | cut -c1-4`
    set month = `echo "$date_val" | cut -c6-7`
    
    # Prepare target directory.
    set target_dir = "$dest/$year/$month"
    mkdir -p "$target_dir"
    
    # Determine destination file path.
    set base = `basename "$file"`
    set target_file = "$target_dir/$base"
    
    # Duplicate handling:
    if (! -e "$target_file") then
        echo "Moving $file -> $target_file" |& tee -a $logfile
        mv "$file" "$target_file"
    else
        # A file with the same name exists.
        # Compute MD5 checksums of both files.
        set src_hash = `md5sum "$file" | awk '{print $1}'`
        set dest_hash = `md5sum "$target_file" | awk '{print $1}'`
        
        if ("$src_hash" == "$dest_hash") then
            echo "Duplicate file (same content), skipping: $file" |& tee -a $logfile
        else
            # Files differ in content. Append a counter to create a new filename.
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
            
            echo "Name collision with different content, moving as $new_target_file" |& tee -a $logfile
            mv "$file" "$new_target_file"
        endif
    endif

end

echo "Organization complete." |& tee -a $logfile
echo "Cleaning up empty directories..." |& tee -a $logfile
find . -type d -empty -exec rmdir -v {} \; |& tee -a $logfile
echo "All operations finished." |& tee -a $logfile
