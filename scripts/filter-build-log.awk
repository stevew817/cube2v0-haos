# Shorten a Buildroot build log for the CI console.
#
# Keeps the step lines (">>> package version Step", "==> " from build.sh),
# every warning and error with the source and caret lines the compiler prints
# after it, the "In function" / "In file included from" lines before it, and
# make's "***" failures. Everything else goes only to the full log, which the
# workflow saves as an artifact.
#
#   ./build.sh 2>&1 | tee build.log | awk -f scripts/filter-build-log.awk

BEGIN { after = 0; kept = 0; total = 0 }

{
    total++
    keep = 0
    if ($0 ~ /^(>>>|==>|ERROR|WARNING|FAIL)/) {
        keep = 1
    } else if ($0 ~ /(^|[^[:alnum:]_\/.-])([Ww]arning|[Ee]rror|fatal error|ERROR|FATAL)( [0-9]+)?:/ \
            || $0 ~ /^make(\[[0-9]+\])?: \*\*\*/ \
            || $0 ~ /: In (function|member function|constructor|destructor|instantiation)|^In file included from|^ +from .*[:,]$/ \
            || $0 ~ /^(fatal|error|panic):|^Traceback |^[A-Za-z]*Error: / \
            || $0 ~ /failed: |Connection timed out|returned error: [0-9]+|ERROR [0-9]+:/) {
        keep = 1
        after = 2
    } else if (after > 0) {
        keep = 1
        after--
    }
    if (keep) {
        print
        fflush()
        kept++
    }
}

END {
    printf "==> Log filter: showed %d of %d lines; the full log is in the build-log artifact\n", kept, total
}
