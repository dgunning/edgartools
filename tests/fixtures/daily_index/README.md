# SEC daily-index fixtures

Verbatim daily form indexes from SEC EDGAR: `<year>/QTR<n>/form.<yyyymmdd>.idx.gz` here is
`https://www.sec.gov/Archives/edgar/daily-index/<year>/QTR<n>/form.<yyyymmdd>.idx`,
downloaded on 2026-12-10 and compressed at level 9 with mtime 0
(`gzip.compress(data, 9, mtime=0)`), so decompressing gives back exactly what SEC served.
Never edit a file here. To replace one, download it again and check its SHA-256.

A daily index lists the filings SEC disseminated that day, which includes filings filed
earlier. `2012/QTR4/form.20121004.idx` holds 53 filings dated in 2012 Q3, such as Advanced
Series Trust's 485BPOS `0001104659-12-050598`, filed 2012-07-24. The quarterly full index
files them under 2012 Q3.

Used by `tests/core/test_empty_full_index_fallback.py`.

| Index | Gzipped bytes | Decompressed bytes | Rows | Rows filed in 2012 Q3 | SHA-256 of decompressed content |
|---|---|---|---|---|---|
| `2012/QTR3/form.20120926.idx.gz` | 41,948 | 286,300 | 1,893 | 1,837 | `60d8da028509aab96e1e4bf947e26a74ffe4f4d1130fdf9c336898894b316afb` |
| `2012/QTR4/form.20121004.idx.gz` | 52,342 | 365,877 | 2,420 | 53 | `3e8ea19e5dcb024d55190ad617b4460b38e9eac323580227600dd1c7418adaeb` |
