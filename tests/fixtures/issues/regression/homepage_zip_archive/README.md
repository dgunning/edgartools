# Filing index page with the submission zip row

`0001045810-21-000064-index.htm.gz` is SEC's filing index page for NVIDIA's 10-Q for the
quarter ended 2021-05-02 (CIK 1045810, accession 0001045810-21-000064), fetched verbatim
on 2026-12-15 and gzipped (`gzip -n -9`) from
`https://www.sec.gov/Archives/edgar/data/1045810/000104581021000064/0001045810-21-000064-index.htm`.

SHA-256 of the decompressed page: `6fbbec95111b43bf2970b41cc510f01f118e2768753073adb42135f034cc27c8`

It is kept because it carries the "Complete submission files archive" row
(`0001045810-21-000064.zip`, 1,999,818 bytes) that SEC began adding to some index pages
in December 2026. Used by `tests/issues/regression/test_homepage_submission_zip_archive.py`.
