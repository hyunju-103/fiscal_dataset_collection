
# WBFD Better Data — All 10 Sources

## Run
```bat
python -m pip install -r requirements.txt
python common.py
```

## Scope follows the assignment exactly

### Core API automation
1. OECD
2. ECLAC
3. Eurostat
4. ADB
5. AIH / AfDB

### Additional sources to explore
6. IDB
7. CIAT
8. BCEAO
9. CEMAC / BEAC
10. AMF

## Important status semantics
- `SUCCESS`: actual country-year numeric observations were downloaded and validated.
- `PARTIAL`: some datasets/series worked but others did not.
- `PARTIAL_EXPORT_PORTAL`: the official institution provides fiscal data and an export mechanism, but no documented anonymous API was verified.
- `PARTIAL_NO_PUBLIC_API`: the official database is verified, but no documented public machine API was found.
- `FAILED`: expected actual data could not be retrieved/validated.

The package deliberately does **not** invent undocumented private endpoints just to produce a green SUCCESS status.

## ADB correction
ADB now prioritizes `GG_GF` and `GG`, and follows ADB's documented SDMX key:
`FREQUENCY.INDICATOR(S).ECONOMY_CODE(S)`.
Country detection includes `ECONOMY_CODE`. Every request saves a column list and 20-row sample before validation.

## Additional source findings
- CIAT: CIATData and BID-CIAT/joint revenue-statistics resources are valid for detailed tax data, but no documented anonymous API was confirmed.
- BCEAO: EDEN has a Public Finance sector with TOFE and External Public Debt, and supports Excel export.
- CEMAC/BEAC: BDEMF covers the public sector and supports PDF/HTML/XLSX/XLS export with public/public access.
- AMF: Arab Economic Database contains government-finance time series and can query in domestic currency or USD; no documented public API was confirmed.


## Stability patch
- Eurostat: bulk files are now parsed in 250,000-row chunks; large `gov_10a_exp` no longer needs to fit in RAM.
- IDB: resource selection, download size, datastore totals and pagination progress are printed.
- AfDB: SSL retry with `verify=False` is restricted to the official `dataportal.opendataforafrica.org` host.
- ADB: existing stable version already prioritizes GG/GG_GF and recognizes ECONOMY_CODE.


## Stable v3 patch
- Eurostat: restored the previously successful inventory-provided bulk CSV URL.
- Eurostat: fixed gzip magic-byte detection (`b"\x1f\x8b"`) and parses the decompressed CSV in 250,000-row chunks.
- AfDB: one persistent requests.Session is used; after the first SSL certificate failure on the official AIH host, verify=False is reused for that host for the rest of the run.


## Stable v4 Eurostat correction
Eurostat was reverted to the earlier working inventory-provided bulk CSV source.
Only two stability changes were added:
1. parse in 200,000-row chunks to avoid RAM exhaustion;
2. write all intermediate/append files in the local OS temp directory, then move each completed file into the OneDrive project folder once.
The output directory now includes HHMMSS to avoid same-day file collisions.
