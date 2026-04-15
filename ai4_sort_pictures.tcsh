#!/usr/bin/tcsh
#
# This script organizes only supported media files (pictures and videos) into directories
# based on the oldest date found. Any file that does not have a supported extension is skipped.
#
# Date extraction order:
#   1. Use EXIF metadata (if available) from one of:
#         - CreateDate
#         - MediaCreateDate
#         - QuickTime:CreateDate
#   2. Otherwise attempt to extract a date from the filename using patterns:
#         a. YYYY[-_ ]MM[-_ ]DD
#         b. DD[-_ ]MM[-_ ]YYYY
#   3. Fallback to the file’s FileModifyDate.
#
# Files are moved to: /mnt/t/newPictures/YYYY/MM
#
# If a file with the same name already exists and the content is different (verified via MD5),
# a counter is appended to the filename. Identical duplicates are skipped.
#
# Minimal progress is output to the terminal and detailed logs are saved to a logfile.
#

# Destination directory and logfile
set dest = "/mnt/t/newPictur44444"
mkdir -p "$dest"
set logfile = "$dest/exif_move_log.txt"

echo "=== Starting file organization ===" |& tee -a $logfile
echo "Working directory: `pwd`" |& tee -a $logfile
echo "Destination: $dest" |& tee -a $logfile
echo "" |& tee -a $logfile

# Define the list of supported (picture/video) extensions (in lowercase)
set supported_ext = ("jpg" "jpeg" "png" "tiff" "tif" "bmp" "gif" "heic" "cr2" "nef" "arw" "dng" "mp4" "mov" "avi" "mkv" "wmv" "flv" "webm")

# Process all files recursively (excluding the destination tree)
foreach file (`find . -type f `)
    # Obtain file extension in lowercase; if no extension, returns an empty string.
    set ext = `echo "$file" | awk -F. '{if (NF > 1) {print tolower($NF);} else {print ""}}'`
    
    # Check if the extension is within the supported list.
    set supported = 0
    foreach se ($supported_ext)
       if ("$ext" == "$se") then
           set supported = 1
           break
       endif
    end
    
    if ($supported == 0) then
        echo "Skipping unsupported file: $file" |& tee -a $logfile
        continue
    endif

    echo "Processing supported file: $file" |& tee -a $logfile

    #
    # 1. Try to obtain the date using EXIF-derived metadata.
    #
    set date_val = "`exiftool -s -s -s -CreateDate \"$file\"`"
    if ("$date_val" == "") then
        set date_val = "`exiftool -s -s -s -MediaCreateDate \"$file\"`"
    endif
    if ("$date_val" == "") then
        set date_val = "`exiftool -s -s -s -QuickTime:CreateDate \"$file\"`"
    endif

    #
    # 2. If no metadata date is found, try to extract a date from the filename.
    #
    if ("$date_val" == "") then
        set fname = `basename "$file"`
        # Pattern a: YYYY[-_ ]MM[-_ ]DD (e.g. "20220315", "2022-03-15", "2022 03 15")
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
        
        # Pattern b: DD[-_ ]MM[-_ ]YYYY (e.g. "15032022")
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
    # 3. Fallback: Use FileModifyDate if no date has been found.
    #
    if ("$date_val" == "") then
       set date_val = "`exiftool -s -s -s -FileModifyDate \"$file\"`"
    endif

    #
    # Extract the year and month (assumes the date is in a form like "YYYY:MM:DD ...").
    #
    set year = `echo "$date_val" | cut -c1-4`
    set month = `echo "$date_val" | cut -c6-7`
    
    # Prepare target directory and create if necessary.
    set target_dir = "$dest/$year/$month"
    mkdir -p "$target_dir"
    
    # Define destination file path.
    set base = `basename "$file"`
    set target_file = "$target_dir/$base"
    
    #
    # 4. Move the file, handling duplicates:
    #    If a file with the same name already exists, compare MD5 hashes.
    #
    if (! -e "$target_file") then
        echo "Moving $file -> $target_file" |& tee -a $logfile
        mv "$file" "$target_file"
    else
        set src_hash = `md5sum "$file" | awk '{print $1}'`
        set dest_hash = `md5sum "$target_file" | awk '{print $1}'`
        
        if ("$src_hash" == "$dest_hash") then
            echo "Identical duplicate detected, skipping: $file" |& tee -a $logfile
        else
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
