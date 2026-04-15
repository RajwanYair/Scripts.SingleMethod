#!/usr/bin/tcsh

foreach i (`find /mnt/t/ -type d`)
	rmdir $i --ignore-fail-on-non-empty -v
end
