#!/bin/tcsh
foreach i (`find . -iname \*jp\*g | xargs dirname | sort -u`)
       jhead -ft -q $i/*
end

