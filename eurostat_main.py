
from __future__ import annotations

import csv
import gzip
import io
import json
import os
import shutil
import tempfile
from pathlib import Path
from datetime import datetime
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse

import pandas as pd

from common import get, standardize, source_settings, filter_years

SOURCE = "EUROSTAT"
INVENTORY_URL = "https://ec.europa.eu/eurostat/api/dissemination/files/inventory"
SDMX_DATAFLOW_BASE = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/dataflow/ESTAT"

# Moderate chunk size: low memory, still fast.
CHUNK_SIZE = 200_000


def first(df, *names):
    return next((x for x in names if x in df.columns), None)


def run_stamp_full():
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _append_query(url: str, **kwargs) -> str:
    parts = list(urlparse(url))
    query = dict(parse_qsl(parts[4], keep_blank_values=True))
    for k, v in kwargs.items():
        if v is not None:
            query[k] = str(v).lower() if isinstance(v, bool) else str(v)
    parts[4] = urlencode(query)
    return urlunparse(parts)


def _decode_inventory(content: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return content.decode(enc)
        except UnicodeDecodeError:
            pass
    return content.decode("utf-8", errors="replace")


def load_inventory() -> pd.DataFrame:
    r = get(
        INVENTORY_URL,
        params={"type": "data", "lang": "en"},
        headers={"Accept": "*/*"},
    )
    text = _decode_inventory(r.content)

    # This is the same inventory approach used in the earlier successful collector.
    try:
        df = pd.read_csv(io.StringIO(text), sep="\t", dtype=str, keep_default_na=False)
        if len(df.columns) <= 1:
            raise ValueError("single-column parse")
    except Exception:
        dialect = csv.Sniffer().sniff(text[:10000], delimiters="\t,;")
        df = pd.read_csv(
            io.StringIO(text),
            sep=dialect.delimiter,
            dtype=str,
            keep_default_na=False,
        )

    if df.empty:
        raise RuntimeError("Eurostat inventory downloaded but contained zero rows.")
    return df


def find_col(df: pd.DataFrame, exact_candidates=()):
    normalized = {str(c).strip().lower(): c for c in df.columns}
    for x in exact_candidates:
        if x.lower() in normalized:
            return normalized[x.lower()]
    return None


def inventory_entry(inventory: pd.DataFrame, dataset: str) -> dict:
    code_col = find_col(inventory, exact_candidates=("Code", "code"))
    if not code_col:
        raise RuntimeError(
            f"Eurostat inventory has no Code column. Columns: {list(inventory.columns)}"
        )

    match = inventory[
        inventory[code_col].astype(str).str.strip().str.lower() == dataset.lower()
    ]
    if match.empty:
        raise RuntimeError(f"Dataset {dataset} not found in Eurostat inventory.")

    row = match.iloc[0].to_dict()

    # Prefer the same CSV bulk-download URL used in the earlier successful collector.
    csv_col = next(
        (
            c for c in inventory.columns
            if "data download url" in str(c).lower() and "csv" in str(c).lower()
        ),
        None,
    )
    if csv_col is None:
        csv_col = next(
            (
                c for c in inventory.columns
                if "url" in str(c).lower() and "csv" in str(c).lower()
            ),
            None,
        )

    if csv_col is None or not str(row.get(csv_col, "")).strip():
        raise RuntimeError(f"No CSV bulk-download URL found for {dataset}.")

    return {"row": row, "csv_url": str(row[csv_col]).strip()}


def preserve_dimension_key(raw: pd.DataFrame) -> pd.Series:
    excluded = {
        "OBS_VALUE", "VALUE", "values",
        "TIME_PERIOD", "time",
        "geo", "GEO",
        "OBS_STATUS", "OBS_FLAG", "CONF_STATUS", "DECIMALS",
    }
    dims = [c for c in raw.columns if c not in excluded]
    if not dims:
        return pd.Series("", index=raw.index, dtype="string")

    out = raw[dims[0]].fillna("").astype(str).map(lambda x: f"{dims[0]}={x}")
    for c in dims[1:]:
        out = out + "|" + raw[c].fillna("").astype(str).map(lambda x: f"{c}={x}")
    return out


def save_structure(dataset: str, structure_dir: Path):
    url = f"{SDMX_DATAFLOW_BASE}/{dataset}/latest?references=all"
    try:
        r = get(url, headers={"Accept": "application/xml, text/xml, */*"})
        path = structure_dir / f"{dataset}_dataflow_latest.xml"
        path.write_bytes(r.content)
        return "SUCCESS", str(path)
    except Exception as e:
        return f"FAILED: {e}", ""


def download_to_local_temp(csv_url: str, target: Path):
    """
    Download to the local Windows temp directory.
    This avoids OneDrive locking a half-written multi-GB CSV.
    """
    url = _append_query(csv_url, compressed=True)
    r = get(url, headers={"Accept": "*/*"}, stream=True)

    total = int(r.headers.get("content-length") or 0)
    done = 0

    with target.open("wb") as f:
        for block in r.iter_content(chunk_size=1024 * 1024):
            if not block:
                continue
            f.write(block)
            done += len(block)
            if total and done % (50 * 1024 * 1024) < 1024 * 1024:
                print(
                    f"      downloaded "
                    f"{done/1024/1024:,.0f}/{total/1024/1024:,.0f} MB"
                )

    return url


def _open_payload(path: Path):
    with path.open("rb") as f:
        sig = f.read(2)
    return gzip.open if sig == b"\x1f\x8b" else open


def iter_csv_chunks(path: Path):
    opener = _open_payload(path)

    with opener(
        path,
        "rt",
        encoding="utf-8-sig",
        errors="replace",
        newline="",
    ) as f:
        sample = f.read(20000)

        if not sample.strip():
            raise RuntimeError("Eurostat bulk file is empty.")

        low = sample.lstrip().lower()
        if low.startswith("<?xml") or low.startswith("<html") or low.startswith("<!doctype"):
            raise RuntimeError(
                "Eurostat bulk link returned XML/HTML instead of CSV. "
                f"Payload prefix: {sample[:300]}"
            )

        # Earlier working files are comma-delimited CSV.
        # Detect defensively but do not change the URL/source.
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
            sep = dialect.delimiter
        except Exception:
            first_line = sample.splitlines()[0]
            counts = {
                ",": first_line.count(","),
                ";": first_line.count(";"),
                "\t": first_line.count("\t"),
            }
            sep = max(counts, key=counts.get)

        print(f"      gzip={opener is gzip.open}, delimiter={repr(sep)}")
        f.seek(0)

        for chunk in pd.read_csv(
            f,
            sep=sep,
            dtype=str,
            chunksize=CHUNK_SIZE,
            low_memory=False,
        ):
            yield chunk


def _append_csv(df: pd.DataFrame, path: Path, first: bool):
    # Path is in local temp, not OneDrive.
    df.to_csv(
        path,
        mode="w" if first else "a",
        header=first,
        index=False,
        encoding="utf-8-sig" if first else "utf-8",
    )


def _finalize(local_file: Path, final_file: Path):
    """
    Move a fully closed file into OneDrive only once.
    shutil.move first; copy+replace fallback for cross-device moves.
    """
    final_file.parent.mkdir(parents=True, exist_ok=True)

    if final_file.exists():
        final_file.unlink()

    try:
        shutil.move(str(local_file), str(final_file))
    except Exception:
        shutil.copy2(local_file, final_file)
        local_file.unlink(missing_ok=True)


def main():
    cfg = source_settings(SOURCE)
    datasets = cfg.get("datasets") or []

    # Unique run folder prevents collision with files from a previous run on the same day.
    stamp = run_stamp_full()
    base = Path(f"eurostat_data_latest_{stamp}")
    data_dir = base / "data"
    structure_dir = base / "structure"
    log_dir = base / "logs"

    for p in (data_dir, structure_dir, log_dir):
        p.mkdir(parents=True, exist_ok=True)

    inventory = load_inventory()
    inventory.to_csv(
        structure_dir / "eurostat_data_inventory.csv",
        index=False,
        encoding="utf-8-sig",
    )

    summary = []

    # One local temp directory for the Eurostat run.
    with tempfile.TemporaryDirectory(prefix="wbfd_eurostat_") as local_tmp:
        local_tmp = Path(local_tmp)
        print(f"  Eurostat local temp: {local_tmp}")

        for dataset in datasets:
            print(f"  EUROSTAT {dataset}")

            download_file = local_tmp / f"{dataset}.download"
            local_raw = local_tmp / f"{dataset}_raw.csv"
            local_std = local_tmp / f"{dataset}_standardized.csv"

            final_raw = data_dir / f"{dataset}_latest_raw.csv"
            final_std = data_dir / f"{dataset}_latest_standardized.csv"

            try:
                entry = inventory_entry(inventory, dataset)
                resolved_url = download_to_local_temp(
                    entry["csv_url"],
                    download_file,
                )

                print(f"      parsing in chunks of {CHUNK_SIZE:,} rows")

                total_rows = 0
                min_year = None
                max_year = None
                first_raw = True
                first_std = True
                download_stamp = datetime.now().isoformat(timespec="seconds")

                for chunk_no, raw in enumerate(iter_csv_chunks(download_file), 1):
                    ycol = first(raw, "TIME_PERIOD", "time", "TIME", "Time")
                    if not ycol:
                        raise RuntimeError(
                            "TIME_PERIOD column not found. "
                            f"Columns: {list(raw.columns)[:50]}"
                        )

                    raw = filter_years(raw, ycol, SOURCE)
                    if raw.empty:
                        continue

                    vcol = first(raw, "OBS_VALUE", "value", "VALUE", "Value")
                    if not vcol:
                        raise RuntimeError(
                            "OBS_VALUE/value column not found. "
                            f"Columns: {list(raw.columns)[:50]}"
                        )

                    raw["PERIOD_ORIGINAL"] = raw[ycol].astype(str)
                    raw["INDICATOR_KEY"] = preserve_dimension_key(raw)

                    std = standardize(
                        raw,
                        "EUROSTAT",
                        country_col=first(raw, "geo", "GEO", "REF_AREA"),
                        year_col=ycol,
                        value_col=vcol,
                        indicator_col="INDICATOR_KEY",
                        unit_col=first(raw, "unit", "UNIT", "UNIT_MEASURE"),
                        currency_col=first(raw, "currency", "CURRENCY"),
                    )

                    for df in (raw, std):
                        df["SOURCE_DATASET"] = dataset
                        df["DOWNLOAD_TIMESTAMP"] = download_stamp
                        df["RETRIEVAL_METHOD"] = (
                            "EUROSTAT_INVENTORY_BULK_CSV_LOCALTEMP_CHUNKED"
                        )

                    _append_csv(raw, local_raw, first_raw)
                    _append_csv(std, local_std, first_std)

                    first_raw = False
                    first_std = False

                    years = pd.to_numeric(std["year"], errors="coerce")
                    if years.notna().any():
                        cmin = int(years.min())
                        cmax = int(years.max())
                        min_year = cmin if min_year is None else min(min_year, cmin)
                        max_year = cmax if max_year is None else max(max_year, cmax)

                    total_rows += len(std)

                    if chunk_no == 1 or chunk_no % 10 == 0:
                        print(
                            f"      processed chunks={chunk_no:,}, "
                            f"kept rows={total_rows:,}"
                        )

                if total_rows == 0:
                    raise RuntimeError(
                        f"{dataset} has no observations after year filtering."
                    )

                # Close processing completely, then move finished files to OneDrive.
                _finalize(local_raw, final_raw)
                _finalize(local_std, final_std)

                structure_status, structure_file = save_structure(
                    dataset,
                    structure_dir,
                )

                (structure_dir / f"{dataset}_inventory_entry.json").write_text(
                    json.dumps(
                        entry["row"],
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )

                summary.append({
                    "dataset": dataset,
                    "rows": total_rows,
                    "actual_min_year": min_year,
                    "actual_max_year": max_year,
                    "status": "SUCCESS",
                    "retrieval_method": (
                        "EUROSTAT_INVENTORY_BULK_CSV_LOCALTEMP_CHUNKED"
                    ),
                    "resolved_data_url": resolved_url,
                    "structure_status": structure_status,
                    "structure_file": structure_file,
                    "raw_file": str(final_raw),
                    "standardized_file": str(final_std),
                })

                print(
                    f"    SUCCESS rows={total_rows:,} "
                    f"years={min_year}-{max_year}"
                )

            except Exception as e:
                print(f"    FAILED: {e}")
                summary.append({
                    "dataset": dataset,
                    "rows": 0,
                    "status": "FAILED",
                    "message": str(e),
                })

    summary_df = pd.DataFrame(summary)
    summary_df.to_csv(
        log_dir / "download_summary_latest.csv",
        index=False,
        encoding="utf-8-sig",
    )

    print(f"\nEurostat output root: {base.resolve()}")
    return summary_df


if __name__ == "__main__":
    main()
