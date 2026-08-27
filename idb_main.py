
from __future__ import annotations

import io
import re
from pathlib import Path
from datetime import datetime
import pandas as pd

from common import (
    get, standardize, source_settings, filter_years,
    validate_observations, run_stamp
)

SOURCE = "IDB"
BASE = "https://data.iadb.org/api/action"

FISCAL_RESOURCE_PATTERN = re.compile(
    r"(fiscal|public debt|government debt|gross debt|net debt|"
    r"primary balance|overall balance|government revenue|"
    r"government expenditure|interest payments?)",
    re.I
)


def text_value(x):
    if isinstance(x, dict):
        for lang in ("en", "en-US", "es", "pt", "fr"):
            if x.get(lang):
                return str(x[lang])
        return " ".join(str(v) for v in x.values())
    return str(x or "")


def package_show(package_id):
    js = get(f"{BASE}/package_show", params={"id": package_id}).json()
    if not js.get("success"):
        raise RuntimeError(f"IDB package_show failed: {package_id}")
    return js["result"]


def package_search(query, rows=100):
    js = get(f"{BASE}/package_search", params={"q": query, "rows": rows}).json()
    if not js.get("success"):
        return []
    return js["result"]["results"]


def direct_url(resource):
    for k in ("url", "download_url", "resource_url"):
        v = resource.get(k)
        if v:
            return str(v)
    return None


def resource_name(resource):
    return text_value(resource.get("name") or resource.get("title"))


def fiscal_indicator_resources(pkg):
    out = []
    for r in pkg.get("resources") or []:
        name = resource_name(r)
        fmt = text_value(r.get("format")).upper()

        if name.strip().lower() in {
            "latin macro watch - dataset",
            "latin macro watch dataset - legacy",
        }:
            continue

        if FISCAL_RESOURCE_PATTERN.search(name) and (fmt == "CSV" or r.get("datastore_active")):
            out.append(r)

    def score(r):
        n = resource_name(r).lower()
        s = 0
        if "millions of lcu" in n:
            s += 100
        if "current prices" in n:
            s += 50
        if "annual" in n:
            s += 20
        if direct_url(r):
            s += 10
        return (-s, n)

    return sorted(out, key=score)


def fetch_datastore_resource(resource, limit=10000):
    rid = resource.get("id") or resource.get("resource_id")
    if not rid:
        raise RuntimeError("IDB datastore resource has no resource id.")

    rows = []
    offset = 0
    total = None

    while True:
        js = get(
            f"{BASE}/datastore_search",
            params={"resource_id": rid, "limit": limit, "offset": offset},
        ).json()

        if not js.get("success"):
            raise RuntimeError(f"IDB datastore_search failed at offset={offset}")

        result = js["result"]
        if total is None:
            total = int(result.get("total") or 0)

        recs = result.get("records") or []
        if not recs:
            break

        rows.extend(recs)
        offset += len(recs)

        if offset == len(recs) or offset % 50000 == 0:
            print(f"        rows {offset:,}/{total:,}" if total else f"        rows {offset:,}")

        if total and offset >= total:
            break

    return pd.DataFrame(rows)


def fetch_resource(resource):
    name = resource_name(resource)
    url = direct_url(resource)
    fmt = text_value(resource.get("format")).upper()

    if url:
        r = get(url, stream=True)
        content = r.content
        ctype = r.headers.get("content-type", "").lower()

        try:
            if fmt == "CSV" or "csv" in ctype or url.lower().split("?")[0].endswith(".csv"):
                return pd.read_csv(io.BytesIO(content), dtype=str, low_memory=False)
            if fmt in {"XLSX", "XLS"} or "excel" in ctype or "spreadsheet" in ctype:
                return pd.read_excel(io.BytesIO(content), dtype=str)
        except Exception as e:
            print(f"        direct file parse failed, trying datastore: {e}")

    if resource.get("datastore_active"):
        return fetch_datastore_resource(resource)

    raise RuntimeError(f"No usable direct file or datastore for resource: {name}")


def first(df, *names):
    return next((c for c in names if c in df.columns), None)


def infer_indicator_col(df):
    return first(
        df,
        "indicator", "Indicator", "INDICATOR",
        "indicator_name", "Indicator Name",
        "series", "Series", "variable", "Variable", "VARIABLE",
    )


def normalize_indicator_resource(raw, indicator_name, source_dataset):
    if raw.empty:
        raise RuntimeError("resource returned zero rows")

    icol = infer_indicator_col(raw)
    if not icol:
        raw = raw.copy()
        raw["_INDICATOR_NAME"] = indicator_name
        icol = "_INDICATOR_NAME"

    ycol = first(raw, "year", "Year", "YEAR", "time", "Time", "TIME_PERIOD", "date", "Date")
    ccol = first(
        raw,
        "country", "Country", "COUNTRY",
        "economy", "Economy", "REF_AREA",
        "iso3", "ISO3", "country_name", "Country Name",
    )
    vcol = first(raw, "value", "Value", "VALUE", "obs_value", "OBS_VALUE")

    if not vcol:
        year_cols = [c for c in raw.columns if re.fullmatch(r"(?:19|20)\d{2}", str(c).strip())]
        if year_cols:
            id_vars = [c for c in raw.columns if c not in year_cols]
            raw = raw.melt(
                id_vars=id_vars,
                value_vars=year_cols,
                var_name="_YEAR",
                value_name="_VALUE",
            )
            ycol, vcol = "_YEAR", "_VALUE"

    if not ycol or not ccol or not vcol:
        raise RuntimeError(
            f"Could not identify country/year/value columns. Columns={list(raw.columns)[:40]}"
        )

    raw = filter_years(raw, ycol, SOURCE)
    qc = validate_observations(raw, SOURCE, indicator_name, ccol, ycol, vcol)

    std = standardize(
        raw,
        "IDB_LATIN_MACRO_WATCH",
        country_col=ccol,
        year_col=ycol,
        value_col=vcol,
        indicator_col=icol,
        unit_col=first(raw, "unit", "Unit", "UNIT", "unit_name", "Unit Name"),
        currency_col=first(raw, "currency", "Currency", "CURRENCY"),
    )
    std["SOURCE_DATASET"] = source_dataset
    std["SOURCE_RESOURCE"] = indicator_name
    std["DOWNLOAD_TIMESTAMP"] = datetime.now().isoformat(timespec="seconds")
    return raw, std, qc


def resolve_latest_debt_package(query):
    pkgs = package_search(query, 100)
    if not pkgs:
        return None

    def score(p):
        txt = text_value(p.get("title")) + " " + text_value(p.get("name"))
        years = [int(x) for x in re.findall(r"(20\d{2})", txt)]
        return (max(years) if years else 0, str(p.get("metadata_modified") or ""))

    return max(pkgs, key=score)


def main():
    cfg = source_settings(SOURCE)
    base = Path(f"idb_fiscal_data_latest_{run_stamp()}")
    data_dir, meta_dir, log_dir = base/"data", base/"metadata", base/"logs"
    for p in (data_dir, meta_dir, log_dir):
        p.mkdir(parents=True, exist_ok=True)

    summary = []

    try:
        pkg = package_show(cfg["latin_macro_watch_package"])
        title = text_value(pkg.get("title"))
        resources = fiscal_indicator_resources(pkg)

        pd.DataFrame([
            {
                "name": resource_name(r),
                "format": text_value(r.get("format")),
                "datastore_active": bool(r.get("datastore_active")),
                "has_direct_url": bool(direct_url(r)),
                "resource_id": r.get("id"),
            }
            for r in resources
        ]).to_csv(meta_dir/"selected_fiscal_resources.csv", index=False, encoding="utf-8-sig")

        if not resources:
            raise RuntimeError("No indicator-level fiscal resources found in Latin Macro Watch package.")

        print(f"  IDB Latin Macro Watch: {len(resources)} fiscal/debt indicator resources selected")
        all_std = []
        success_count = 0

        for i, res in enumerate(resources, 1):
            name = resource_name(res)
            if i == 1 or i % 20 == 0 or i == len(resources):
                print(f"    progress {i}/{len(resources)} resources")

            try:
                raw = fetch_resource(res)
                raw, std, qc = normalize_indicator_resource(raw, name, title)

                safe = re.sub(r"[^0-9A-Za-z_-]+", "_", name)[:120].strip("_")
                raw.to_csv(data_dir/f"{safe}_raw.csv", index=False, encoding="utf-8-sig")
                std.to_csv(data_dir/f"{safe}_standardized.csv", index=False, encoding="utf-8-sig")
                all_std.append(std)
                success_count += 1

                summary.append({
                    "dataset": "latin_macro_watch",
                    "resource": name,
                    **qc,
                    "status": "SUCCESS",
                })

            except Exception as e:
                summary.append({
                    "dataset": "latin_macro_watch",
                    "resource": name,
                    "rows": 0,
                    "status": "FAILED",
                    "message": str(e),
                })

        if success_count == 0:
            raise RuntimeError("None of the selected Latin Macro Watch fiscal resources produced usable observations.")

        combined = pd.concat(all_std, ignore_index=True, sort=False)
        combined.to_csv(
            data_dir/"latin_macro_watch_fiscal_combined_standardized.csv",
            index=False,
            encoding="utf-8-sig",
        )
        print(f"  IDB Latin Macro Watch SUCCESS resources={success_count}, rows={len(combined):,}")

    except Exception as e:
        print(f"  IDB Latin Macro Watch FAILED: {e}")
        summary.append({
            "dataset": "latin_macro_watch",
            "resource": "",
            "rows": 0,
            "status": "FAILED",
            "message": str(e),
        })

    try:
        pkg = resolve_latest_debt_package(cfg["debt_package_query"])
        if pkg is None:
            raise RuntimeError("latest standardized public debt package not found")

        resources = pkg.get("resources") or []
        if not resources:
            summary.append({
                "dataset": "standardized_public_debt",
                "resource": "",
                "rows": 0,
                "status": "SKIPPED_NO_RESOURCES",
                "message": "Package exists but currently exposes no downloadable resources.",
            })
            print("  IDB Standardized Public Debt: SKIPPED_NO_RESOURCES")
        else:
            resources = sorted(
                resources,
                key=lambda r: 0 if text_value(r.get("format")).upper() == "CSV" else 1
            )
            raw = fetch_resource(resources[0])
            if raw.empty:
                raise RuntimeError("debt resource returned zero rows")
            raw.to_csv(
                data_dir/"standardized_public_debt_latest_raw.csv",
                index=False,
                encoding="utf-8-sig",
            )
            summary.append({
                "dataset": "standardized_public_debt",
                "resource": resource_name(resources[0]),
                "rows": len(raw),
                "status": "SUCCESS",
            })
            print(f"  IDB Standardized Public Debt SUCCESS rows={len(raw):,}")

    except Exception as e:
        print(f"  IDB Standardized Public Debt PARTIAL: {e}")
        summary.append({
            "dataset": "standardized_public_debt",
            "resource": "",
            "rows": 0,
            "status": "PARTIAL",
            "message": str(e),
        })

    s = pd.DataFrame(summary)
    s.to_csv(log_dir/"download_summary_latest.csv", index=False, encoding="utf-8-sig")
    print(f"\nIDB output root: {base.resolve()}")
    return s


if __name__ == "__main__":
    main()
