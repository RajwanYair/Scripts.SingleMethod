#!/usr/bin/tcsh
#
# This script organizes files (images, videos, etc.) into directories based on the “oldest”
# date it finds in the file’s metadata. It uses the creation date (via one of the tags), and if
# none is found, it falls back to the file’s last modification date.
#
# Files are moved into folders matching: /mnt/t/newPictures/YYYY/MM
#
# In the event that a file with the same name already exists in the target directory, the script:
#   1. Computes the MD5 checksum of both files.
#   2. If the contents are identical, the file is skipped.
#   3. If the contents differ, a counter is appended to build a new filename (e.g. "IMG_1234_1.jpg")
#      so the file is not overwritten.
#
# Minimal progress messages are printed to the terminal, and detailed output is logged to a logfile.
#

# Set the destination directory and log file.
set dest = "/mnt/t/newPic"
mkdir -p "$dest"
set logfile = "$dest/exif_move_log.txt"

echo "=== Starting file organization ===" |& tee -a $logfile
echo "Working directory: `pwd`" |& tee -a $logfile
echo "Destination: $dest" |& tee -a $logfile
echo "" |& tee -a $logfile

# Process all files recursively, excluding the destination directory itself.
foreach file (`find . -type f -not -path "$dest/*"`)
  
  echo "Processing file: $file" |& tee -a $logfile
  
  # Determine which date tag to use.
  # Try the creation date tags in order.
  set date_val = ""
  set date_val = "`exiftool -s -s -s -CreateDate \"$file\"`"
  if ("$date_val" == "") then
      set date_val = "`exiftool -s -s -s -MediaCreateDate \"$file\"`"
  endif
  if ("$date_val" == "") then
      set date_val = "`exiftool -s -s -s -QuickTime:CreateDate \"$file\"`"
  endif
  
  # Fallback: use the file’s modification date.
  if ("$date_val" == "") then
      set date_val = "`exiftool -s -s -s -FileModifyDate \"$file\"`"
  endif
  
  # Assume the date is in a standard format (e.g. "YYYY:MM:DD hh:mm:ss")
  # and extract the year and month.
  set year = `echo $date_val | cut -c1-4`
  set month = `echo $date_val | cut -c6-7`
  
  # Build the target directory and create it if needed.
  set target_dir = "$dest/$year/$month"
  mkdir -p "$target_dir"
  
  # Determine the destination file path.
  set base = `basename "$file"`
  set target_file = "$target_dir/$base"
  
  # If no file with that name exists in the target location, move the file.
  if (! -e "$target_file") then
      echo "Moving $file -> $target_file" |& tee -a $logfile
      mv "$file" "$target_file"
  else
      # A file with the same name exists.
      # Compute an MD5 checksum for both files.
      set src_hash = `md5sum "$file" | awk '{print $1}'`
      set dest_hash = `md5sum "$target_file" | awk '{print $1}'`
      
      if ("$src_hash" == "$dest_hash") then
          echo "Duplicate file (same content), skipping: $file" |& tee -a $logfile
      else
          # Contents differ. Prepare to generate an alternative filename.
          set counter = 1
          # Separate the filename into a "name" and an "extension" part.
          set filename_no_ext = "$base"
          set extension = ""
          if ( "$base" =~ *.* ) then
              set filename_no_ext = `echo "$base" | sed 's/\(.*\)\..*/\1/'`
              set extension = `echo "$base" | sed 's/.*\.\(.*\)/\1/'`
          endif
          
          # Find a new filename that does NOT exist in the target directory.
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
