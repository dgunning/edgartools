# N-PORT fixtures

Verbatim `primary_doc.xml` files from SEC EDGAR, gzip-compressed with Python's
`gzip.compress(data, compresslevel=9, mtime=0)` so the bytes are reproducible. Never edit a
file here; to replace one, download it again from SEC and recompress it.

| Fund | Form | Period | Filed | Accession | File |
|---|---|---|---|---|---|
| Templeton Emerging Markets Income Fund (TEI) | NPORT-P | 2026-09-30 | 2026-11-25 | `0002071691-26-028385` | `tei_2026-09/primary_doc.xml.gz` |

TEI is used by `tests/issues/regression/test_issue_2133.py`: 91 of its 151 holdings state their
currency as `<currencyConditional curCd=".." exchangeRt=".."/>`. Fetched on 2026-12-15 from
https://www.sec.gov/Archives/edgar/data/909112/000207169126028385/primary_doc.xml.

## SHA-256 of the decompressed files

```
500a51ca05d8bd57777d5f34b4d611212383474359c910562331446c68fd5b77  tei_2026-09/primary_doc.xml
```
