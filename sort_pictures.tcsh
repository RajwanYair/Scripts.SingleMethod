#!/usr/bin/tcsh
#
foreach yy (2000 2001 2002 2003 2004 2005 2006 2007 2008 2009 2010 2011 2012 2013 2014 2015 2016 2017 2018 2019 2020 2021 2022 2023 2024)
	foreach mm (01 02 03 04 05 06 08 09 10 11 12)
		setenv mydir /mnt/t/newPictures/$yy/$mm/
		mkdir -vp $mydir
		echo "##### Start: $yy $mm ############################ $mydir"
		find .  -type f \( -name \*${yy}${mm}\* -o -name \*${yy}\_${mm}\* -o -name \*${yy}\-${mm}\* \) -exec mv -v '{}' $mydir \;
	end
end
find /mnt/t -type d -exec rmdir --ignore-fail-on-non-empty -v '{}' \;
