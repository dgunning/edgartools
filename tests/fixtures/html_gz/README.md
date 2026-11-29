# Gzipped primary documents of real SEC filings

Each `.gz` file is one filing's primary HTML document, exactly as
`Filing.html()` returned it, compressed with gzip level 9 and no name or
timestamp in the header (`gzip -n -9` equivalent), so recompressing the same
text always produces the same bytes. Decompress with `gzip.decompress(...)`;
the SHA-256 below is of the decompressed text.

Do not edit these files; re-fetch instead.

## hsic/10k: Henry Schein, Inc. (CIK 1000228), saved 2026-11-23

| File | Accession | Filed | Raw size | SHA-256 (decompressed) |
|---|---|---|---|---|
| `hsicform10k20201226.htm.gz` | 0001000228-21-000019 | 2021-02-17 | 3.89 MB | `ec5ef613c76802ae01a148893c4dbfe9277ebb840477ef7524e6370ba9971a28` |
| `hsic-20221231.htm.gz` | 0001000228-23-000011 | 2023-02-21 | 3.55 MB | `8d540cfea91ebcd6cecc2d126f073c3f7ddb88b023d032f360ba8355f6cb9f07` |
| `form10k20231230.htm.gz` | 0001000228-24-000011 | 2024-02-28 | 3.58 MB | `c3bd12fbd12c9b38135651c251be18f5616b0d03d114d56bd404e6c2a77dd83e` |

Read by `tests/issues/regression/test_issue_107.py`.

## msft/8k_2024: Microsoft Corporation (CIK 789019), saved 2026-11-28

The EX-99.1 press release of an earnings 8-K, not a primary document. The file
holds the exhibit's bytes exactly as SEC serves them at
`https://www.sec.gov/Archives/edgar/data/789019/000095017024087835/msft-ex99_1.htm`.

| File | Accession | Filed | Raw size | SHA-256 (decompressed) |
|---|---|---|---|---|
| `msft-ex99_1.htm.gz` | 0000950170-24-087835 | 2024-07-30 | 688,044 bytes | `06b207a023bc1efc4d1a8b4bbcf77d5547d390a85c7ba2f2dd88bc1a5c0bb503` |

Read by `tests/issues/regression/test_issue_2075.py` and `test_issue_2074.py`.

## orcl/8k_2024: Oracle Corporation (CIK 1341439), saved 2026-11-28

The EX-99.1 press release of an earnings 8-K, not a primary document. The file
holds the exhibit's bytes exactly as SEC serves them at
`https://www.sec.gov/Archives/edgar/data/1341439/000095017024134537/orcl-ex99_1.htm`.

| File | Accession | Filed | Raw size | SHA-256 (decompressed) |
|---|---|---|---|---|
| `orcl-ex99_1.htm.gz` | 0000950170-24-134537 | 2024-12-09 | 1,482,351 bytes | `8710f5189fef2c8aa8cbe7ae189b09efe620c3512b72fbf19d3f35763a1bffd2` |

Read by `tests/issues/regression/test_issue_2074.py`.
