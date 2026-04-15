#!/bin/tcsh
foreach i (`find . -iname \*jp\*g | xargs dirname | sort -u`)
       jhead -ft -q $i/*
end

#grep creation_time  /tmp/1 | awk -F\: '{print $2}' | sort -u | sed 's#\-#\_#g' | awk '{print $1}'
#2023_11_09T18
#/mnt/f/Pictures/2000/07$ ffmpeg -i 20231109_200007.mp4  -dump 2> /tmp/1

