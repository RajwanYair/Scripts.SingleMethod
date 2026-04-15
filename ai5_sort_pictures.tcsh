#!/usr/bin/tcsh
#
# This script organizes supported media files (pictures and videos) into directories
# based on the oldest date found.
#
# Date extraction logic for a supported file:
#   1. Use the Unix stat command first:
#         - Try to obtain the file's birth time via "stat -c %w".
#         - If not available (or empty), use the modification time ("stat -c %y").
#      The resulting date is then formatted to "YYYY:MM:DD".
#
#   2. If exiftool detects a creation date—checking in order:
#         - CreateDate
#         - MediaCreateDate
#         - QuickTime:CreateDate
#      then that date will override the stat result.
#
#   3. If still no date is found, attempt to extract one from the filename by looking for:
#         a. YYYY[-_ ]MM[-_ ]DD
#         b. DD[-_ ]MM[-_ ]YYYY
#
#   4. As a final fallback, use exiftool to retrieve the FileModifyDate.
#
# Files are then moved to /mnt/t/newPictures/YYYY/MM.
#
# Duplicate handling: If a file with the same name already exists in the target directory,
# MD5 sums are calculated. If the files differ, a counter is appended to the new filename.
#
# Minimal progress messages are printed to the terminal and detailed logs are saved to a logfile.
#

# Set the destination directory and log file.
set dest = "/mnt/t/newPictures55555"
mkdir -p "$dest"
set logfile = "$dest/exif_move_log.txt"

echo "=== Starting file organization ===" |& tee -a $logfile
echo "Working directory: `pwd`" |& tee -a $logfile
echo "Destination: $dest" |& tee -a $logfile
echo "" |& tee -a $logfile

# Define a list of supported (picture/video) extensions (all lowercase).
#set supported_ext = ("jpg" "jpeg" "png" "tiff" "tif" "bmp" "gif" "heic" "cr2" "nef" "arw" "dng" "mp4" "mov" "avi" "mkv" "wmv" "flv" "webm")
set supported_ext = ("jpg" "jpeg" "tiff" "tif" "bmp" "gif" "heic" "cr2" "nef" "arw" "dng" "mp4" "mov" "avi" "mkv" "wmv" "flv" "webm")

# Process all files recursively (excluding files in the destination tree).
foreach file (`find . -type f `)
    
    # Extract the file extension in lowercase.
    set ext = `echo "$file" | awk -F. '{if (NF > 1) {print tolower($NF);} else {print ""}}'`
    
    # Check if the file's extension is in our supported list.
    set supported = 0
    foreach se ($supported_ext)
       if ("$ext" == "$se") then
           set supported = 1
           break
       endif
    end
    
    if ($supported == 0) then
	    #echo "Skipping unsupported file: $file" |& tee -a $logfile
        continue
    endif

    echo "Processing supported file: $file" |& tee -a $logfile

    ############################################
    # 1. Get a date using the Unix stat command #
    ############################################
    set sdate = `stat -c %w "$file"`
    echo "SDATE1 $sdate"
    if ("$sdate" == "-" || "$sdate" == "") then
         set sdate = `stat -c %y "$file"`
	 echo "SDATE2 $sdate"
    endif

    # Extract only the date part and convert dashes to colons.
    set sdate_formatted = ""
    if ("$sdate" != "") then
         set sdate_formatted = `echo "$sdate" | cut -d' ' -f1 | sed 's/-/:/g'`
	 echo "SDATE2 $sdate_formatted"
    endif

    ###############################################
    # 2. Try to obtain a creation date with exiftool #
    ###############################################
    set exif_date = ""
    set exif_date = "`exiftool -s -s -s -CreateDate \"$file\"`"
    echo "SDATE3 $exif_date"
    if ("$exif_date" == "") then
         set exif_date = "`exiftool -s -s -s -MediaCreateDate \"$file\"`"
	 echo "SDATE4 $exif_date"
    endif
    if ("$exif_date" == "") then
         set exif_date = "`exiftool -s -s -s -QuickTime:CreateDate \"$file\"`"
	 echo "SDATE5 $exif_date"
    endif

    # If exiftool returns a date, override the stat result.
    if ("$exif_date" != "") then
         set date_val = "$exif_date"
    else
         set date_val = "$sdate_formatted"
    endif
    echo "SDATE6 $exif_date"

    #####################################################
    # 3. If no date yet, try to extract the date from the filename.
    #####################################################
    if ("$date_val" == "") then
        set fname = `basename "$file"`
        # Pattern a: YYYY[-_ ]MM[-_ ]DD (e.g. "20220315", "2022-03-15", or "2022 03 15")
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

    #####################################################
    # 4. As a final fallback, use exiftool to get FileModifyDate.
    #####################################################
    if ("$date_val" == "") then
         set date_val = "`exiftool -s -s -s -FileModifyDate \"$file\"`"
    endif

    #####################################################
    # Extract the year and month from the detected date  #
    # (assumes format "YYYY:MM:DD..." or similar)        #
    #####################################################
    set year = `echo "$date_val" | cut -c1-4`
    set month = `echo "$date_val" | cut -c6-7`
    
    # Prepare the target directory.
    set target_dir = "$dest/$year/$month"
    mkdir -p "$target_dir"
    
    #####################################################
    # 5. Move the file, handling duplicates:            #
    #    If a file with the same name exists, compare      #
    #    MD5 checksums.                                   #
    #####################################################
    set base = `basename "$file"`
    set target_file = "$target_dir/$base"
    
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
