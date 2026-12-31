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

Read by `tests/issues/regression/test_issue_2075.py`, `test_issue_2074.py` and `test_issue_2079.py`.

## aapl, cost, hd, jnj, mcd, nke/8k_2025: six earnings 8-Ks, saved 2026-11-28

The EX-99.1 press release of each earnings 8-K, not a primary document. Each file
holds the exhibit's bytes exactly as SEC serves them at
`https://www.sec.gov/Archives/edgar/data/<CIK>/<accession without dashes>/<file name>`.

| File | Company (CIK) | Accession | Filed | Raw size | SHA-256 (decompressed) |
|---|---|---|---|---|---|
| `aapl/8k_2025/a8-kex991q1202512282024.htm.gz` | Apple Inc. (320193) | 0000320193-25-000007 | 2025-01-30 | 140,331 bytes | `d6a9b9b8c8e5aa6f85f319fd08b6860e6b144443f087e414526fda4265efa6b4` |
| `cost/8k_2025/costex9918-k3625.htm.gz` | Costco Wholesale Corp (909832) | 0000909832-25-000012 | 2025-03-06 | 144,808 bytes | `bb598ef367f0141037933f38f50cc1143e3fcda923d0eb457b54d9f809e31b2c` |
| `hd/8k_2025/hd_exhibit991x02022025.htm.gz` | The Home Depot, Inc. (354950) | 0000354950-25-000030 | 2025-02-25 | 213,857 bytes | `58f508c4585cb15ae5137f46d69b1603d34b851c33d575f456b4a6991326870e` |
| `jnj/8k_2025/a2024q4exhibit9912.htm.gz` | Johnson & Johnson (200406) | 0000200406-25-000007 | 2025-01-22 | 150,005 bytes | `78704c16042e251ee926c1626d16c216f853cfca2bfdf22b8a758d430caea0f9` |
| `mcd/8k_2025/exhibit991-12312024.htm.gz` | McDonald's Corp (63908) | 0000063908-25-000006 | 2025-02-10 | 236,425 bytes | `f1f0ff3978e5652fbb59fd28eb0975b2314b96e4a645b5e5883d3c08775a2d85` |
| `nke/8k_2025/q2fy25exhibit991er.htm.gz` | NIKE, Inc. (320187) | 0000320187-24-000069 | 2024-12-19 | 286,429 bytes | `7885d1bfb9c15c539233e896a26c24e4f4747b41b43b6833ffc5457ccbec6ce9` |

Read by `tests/issues/regression/test_issue_2076.py`; aapl, cost and nke by `test_issue_2079.py` too.

## orcl/8k_2024: Oracle Corporation (CIK 1341439), saved 2026-11-28

The EX-99.1 press release of an earnings 8-K, not a primary document. The file
holds the exhibit's bytes exactly as SEC serves them at
`https://www.sec.gov/Archives/edgar/data/1341439/000095017024134537/orcl-ex99_1.htm`.

| File | Accession | Filed | Raw size | SHA-256 (decompressed) |
|---|---|---|---|---|
| `orcl-ex99_1.htm.gz` | 0000950170-24-134537 | 2024-12-09 | 1,482,351 bytes | `8710f5189fef2c8aa8cbe7ae189b09efe620c3512b72fbf19d3f35763a1bffd2` |

Read by `tests/issues/regression/test_issue_2074.py`.

## de, cat, pfe/8k_2025: three earnings 8-Ks, saved 2026-12-17

The earnings press release exhibit of each 8-K (EX-99.1 for Deere and Caterpillar, EX-99 for
Pfizer), not a primary document. Each file holds the exhibit's bytes exactly as SEC serves them at
`https://www.sec.gov/Archives/edgar/data/<CIK>/<accession without dashes>/<file name>`.

| File | Company (CIK) | Accession | Filed | Raw size | SHA-256 (decompressed) |
|---|---|---|---|---|---|
| `de/8k_2025/de-20250213xex99d1.htm.gz` | Deere & Company (315189) | 0001558370-25-000892 | 2025-02-13 | 1,645,758 bytes | `0d739767c83cdc79ec5fd57128a977feedc80720ef234d075dcf38da3165d4e3` |
| `cat/8k_2025/cat_exx991x4qx2024xearning.htm.gz` | Caterpillar Inc. (18230) | 0000018230-25-000004 | 2025-01-30 | 1,231,256 bytes | `4918d99148183eea7ed5d9ce014e16455c131418dba2afd0b611317a2038a701` |
| `pfe/8k_2025/pfe-12312024xex99.htm.gz` | Pfizer Inc. (78003) | 0000078003-25-000017 | 2025-02-04 | 961,153 bytes | `da24a7345b2d0dabc1b74a601e7f32d47321bf97c7fe57046fd31b20b7be2c90` |

Read by `tests/issues/regression/test_issue_2082_caption_periods.py`.

## plxs/8k_2025: Plexus Corp. (CIK 785786), saved 2026-12-22

The EX-99.1 press release of an earnings 8-K, not a primary document. The file
holds the exhibit's bytes exactly as SEC serves them at
`https://www.sec.gov/Archives/edgar/data/785786/000078578625000006/plxsf25q1earningsrelease-e.htm`.

| File | Accession | Filed | Raw size | SHA-256 (decompressed) |
|---|---|---|---|---|
| `plxsf25q1earningsrelease-e.htm.gz` | 0000785786-25-000006 | 2025-01-22 | 273,913 bytes | `d8509a3155d77cd996658724739141d428dd52b3ee5c2d36cfd57e870c62888a` |

Read by `tests/issues/regression/test_issue_2185.py` and `test_issue_2215.py`.

## sbux, grmn/8k_2026: two earnings 8-Ks, saved 2026-12-31

The EX-99.1 press release of each earnings 8-K, not a primary document. Each file
holds the exhibit's bytes exactly as SEC serves them at
`https://www.sec.gov/Archives/edgar/data/<CIK>/<accession without dashes>/<file name>`.

| File | Company (CIK) | Accession | Filed | Raw size | SHA-256 (decompressed) |
|---|---|---|---|---|---|
| `sbux/8k_2026/sbux-09272026xearningsrele.htm.gz` | Starbucks Corp (829224) | 0000829224-26-000154 | 2026-10-29 | 855,024 bytes | `bffb34c582081adfbdff988dfba6c341c91ed02b3916eed52a532e5d0ce3d656` |
| `grmn/8k_2026/grmn-ex99_1.htm.gz` | Garmin Ltd (1121788) | 0001193125-26-435066 | 2026-10-28 | 1,097,516 bytes | `2537d0504b2c0e5ed5fd7edc6952d7d4825ecef660ba9555b028b19a868a4eb0` |

Read by `tests/issues/regression/test_issue_2215.py`.
