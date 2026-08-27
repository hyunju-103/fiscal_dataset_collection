
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from datetime import datetime

import pandas as pd
import requests
import urllib3

from common import (
    source_settings,
    standardize,
    validate_observations,
    run_stamp,
)

SOURCE = "AFDB"

_SESSION = requests.Session()
_SESSION.headers.update({
    "User-Agent": "WorldBank-BetterData/4.0",
    "Accept": "*/*",
})
_VERIFY_SSL = True
_SSL_NOTICE = False


# ---------------------------------------------------------------------
# Request helpers
# ---------------------------------------------------------------------
def afdb_request(method, url, *, params=None, json_body=None, timeout=600):
    global _VERIFY_SSL, _SSL_NOTICE

    kwargs = {
        "params": params,
        "timeout": timeout,
        "verify": _VERIFY_SSL,
    }
    if json_body is not None:
        kwargs["json"] = json_body

    try:
        r = _SESSION.request(method, url, **kwargs)
        r.raise_for_status()
        return r

    except requests.exceptions.SSLError:
        if "dataportal.opendataforafrica.org" not in url:
            raise

        _VERIFY_SSL = False
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

        if not _SSL_NOTICE:
            print(
                "    AfDB AIH certificate chain is not trusted locally; "
                "using verify=False only for this official host for the rest of this run."
            )
            _SSL_NOTICE = True

        kwargs["verify"] = False
        r = _SESSION.request(method, url, **kwargs)
        r.raise_for_status()
        return r


def walk_dicts(x):
    if isinstance(x, dict):
        yield x
        for v in x.values():
            yield from walk_dicts(v)
    elif isinstance(x, list):
        for v in x:
            yield from walk_dicts(v)


# ---------------------------------------------------------------------
# Metadata / dimensions
# ---------------------------------------------------------------------
def dataset_metadata(host, dataset_id):
    return afdb_request(
        "GET",
        f"{host}/api/1.0/meta/dataset/{dataset_id}",
    ).json()


def dimension_items(host, dataset_id, dim_id):
    return afdb_request(
        "GET",
        f"{host}/api/1.0/meta/dataset/{dataset_id}/dimension/{dim_id}",
    ).json()


def extract_dimension_members(obj):
    rows = []

    for d in walk_dicts(obj):
        code = d.get("id") or d.get("code") or d.get("key")
        name = d.get("name") or d.get("label") or d.get("title")

        if code is not None and name:
            rows.append({
                "code": str(code),
                "name": str(name),
            })

    if not rows:
        return pd.DataFrame(columns=["code", "name"])

    return pd.DataFrame(rows).drop_duplicates()


# ---------------------------------------------------------------------
# Fiscal indicator filtering
# ---------------------------------------------------------------------
KEEP_PATTERNS = [
    r"\bgovernment\b.*\brevenue\b",
    r"\bcentral government\b.*\brevenue\b",
    r"\btax revenue\b",
    r"\bgovernment\b.*\bexpenditure\b",
    r"\bcentral government\b.*\bexpenditure\b",
    r"\bgovernment\b.*\bspending\b",
    r"\bfiscal balance\b",
    r"\boverall balance\b",
    r"\bprimary balance\b",
    r"\bnet lending\b",
    r"\bnet borrowing\b",
    r"\bpublic debt\b",
    r"\bgovernment debt\b",
    r"\bexternal debt\b",
    r"\bdomestic debt\b",
    r"\bdebt service\b",
    r"\bdebt interest\b",
    r"\binterest payments?\b",
    r"\bgrants?\b",
    r"\bgovernment financing\b",
    r"\bexternal financing\b",
    r"\bdomestic financing\b",
    r"\bpublic finance\b",
]

DROP_PATTERNS = [
    r"\bdeposit interest rate\b",
    r"\blending interest rate\b",
    r"\breal interest rate\b",
    r"\bhousehold\b",
    r"\bhousehold final consumption\b",
    r"\bprivate consumption\b",
    r"\bfinal consumption expenditure\b(?!.*government)",
    r"\bgross domestic product\b",
    r"\bgdp per capita\b",
    r"\bimports?\b",
    r"\bexports?\b",
    r"\btrade\b",
    r"\binflation\b",
    r"\bexchange rate\b",
    r"\bpopulation\b",
]


def fiscal_members(items, broad_keywords):
    """
    Start from broad source discovery, then apply a WBFD-focused filter.
    This prevents false positives such as Deposit interest rate and Household
    final consumption expenditure.
    """
    if items.empty:
        return items

    broad = "|".join(re.escape(k) for k in broad_keywords)
    temp = items[
        items["name"].str.contains(
            broad,
            case=False,
            regex=True,
            na=False,
        )
    ].copy()

    keep_re = re.compile("|".join(KEEP_PATTERNS), re.I)
    drop_re = re.compile("|".join(DROP_PATTERNS), re.I)

    temp["wbfd_keep"] = temp["name"].map(
        lambda x: bool(keep_re.search(str(x))) and not bool(drop_re.search(str(x)))
    )

    return temp[temp["wbfd_keep"]].copy()


# ---------------------------------------------------------------------
# Filtered time-series API
# ---------------------------------------------------------------------
def _member_value(x):
    s = str(x)
    return int(s) if s.isdigit() else s


def filtered_request_body(indicator_codes, start_year, end_year):
    end_year = end_year or datetime.now().year

    return {
        "DimensionRequest": [
            {
                "DimensionId": "indicator",
                "Members": [_member_value(x) for x in indicator_codes],
            }
        ],
        "Frequency": ["A"],
        "StartDate": f"{start_year}-01-01",
        "EndDate": f"{end_year}-12-31",
    }


def get_timeseries_count(host, dataset_id, indicator_codes, start_year, end_year):
    body = filtered_request_body(
        indicator_codes,
        start_year,
        end_year,
    )

    r = afdb_request(
        "POST",
        f"{host}/api/1.0/data/dataset/{dataset_id}/Count",
        json_body=body,
    )

    obj = r.json()

    if isinstance(obj, int):
        return obj

    if isinstance(obj, str) and obj.isdigit():
        return int(obj)

    if isinstance(obj, dict):
        for key in ("count", "Count", "value", "Value", "result", "Result"):
            val = obj.get(key)
            if isinstance(val, int):
                return val
            if isinstance(val, str) and val.isdigit():
                return int(val)

    raise RuntimeError(
        f"AfDB timeseries count response not recognized: {str(obj)[:500]}"
    )


def get_filtered_timeseries(host, dataset_id, indicator_codes, start_year, end_year):
    """
    Use the official filtered time-series list endpoint instead of GETting
    the first 1,000 catalogue rows.
    """
    body = filtered_request_body(
        indicator_codes,
        start_year,
        end_year,
    )

    # Knoema deployments expose filtered list as POST to dataset endpoint.
    r = afdb_request(
        "POST",
        f"{host}/api/1.0/data/dataset/{dataset_id}",
        json_body=body,
        timeout=900,
    )

    obj = r.json()

    if isinstance(obj, list):
        return obj

    if isinstance(obj, dict):
        for key in (
            "data", "Data",
            "results", "Results",
            "result", "Result",
            "timeseries", "Timeseries", "TimeSeries",
            "series", "Series",
        ):
            val = obj.get(key)
            if isinstance(val, list):
                return val

    raise RuntimeError(
        "AfDB filtered time-series response shape was not recognized."
    )


def metadata_lookup(series):
    result = {}

    for m in series.get("metadata") or []:
        if not isinstance(m, dict):
            continue

        dim = str(
            m.get("dim")
            or m.get("dimension")
            or m.get("dimensionId")
            or ""
        ).lower()

        result[dim] = {
            "key": str(m.get("key") or m.get("id") or ""),
            "name": str(m.get("name") or m.get("label") or ""),
        }

    return result


def selected_timeseries_frame(series_list, fiscal_lookup, dataset_id):
    rows = []

    for ts in series_list:
        meta = metadata_lookup(ts)

        indicator = meta.get("indicator")
        if not indicator:
            continue

        source_indicator_code = indicator["key"]

        # First match by exact source code.
        match = fiscal_lookup.get(source_indicator_code)

        if match is None:
            # Backup: match by normalized label.
            norm = re.sub(r"\s+", " ", indicator["name"].lower()).strip()
            for _, rec in fiscal_lookup.items():
                if re.sub(r"\s+", " ", rec["name"].lower()).strip() == norm:
                    match = rec
                    break

        if match is None:
            continue

        country = None
        for candidate in (
            "country",
            "economy",
            "region",
            "location",
            "ref_area",
            "geo",
        ):
            if candidate in meta:
                country = meta[candidate]
                break

        ts_key = (
            ts.get("timeseriesKey")
            or ts.get("timeSeriesKey")
            or ts.get("id")
            or ts.get("key")
        )

        if ts_key is None:
            continue

        rows.append({
            "dataset_id": dataset_id,
            "timeseries_key": str(ts_key),
            "indicator_code": match["code"],
            "indicator_name": match["name"],
            "country_original": country["name"] if country else None,
            "country_source_code": country["key"] if country else None,
            "frequency": ts.get("frequency") or ts.get("Frequency"),
            "start_date": ts.get("startDate"),
            "end_date": ts.get("endDate"),
        })

    if not rows:
        raise RuntimeError(
            "Filtered AfDB time-series list returned no WBFD-relevant series."
        )

    return pd.DataFrame(rows).drop_duplicates(
        subset=["timeseries_key"]
    )


# ---------------------------------------------------------------------
# Observation retrieval / parser
# ---------------------------------------------------------------------
def chunked(seq, size):
    seq = list(seq)
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


def get_values_for_keys(
    host,
    dataset_id,
    key_rows,
    start_year,
    end_year,
):
    end_year = end_year or datetime.now().year

    body = {
        "Timeseries": [
            {
                "TimeseriesKey": (
                    int(r["timeseries_key"])
                    if str(r["timeseries_key"]).isdigit()
                    else r["timeseries_key"]
                ),
                "DatasetId": dataset_id,
            }
            for r in key_rows
        ],
        "StartDate": f"01/01/{start_year}",
        "EndDate": f"12/31/{end_year}",
        "Frequency": "A",
        "CustomFields": True,
    }

    r = afdb_request(
        "POST",
        f"{host}/api/1.0/data/get",
        json_body=body,
        timeout=900,
    )

    return r, r.json()


def response_series_list(obj):
    if isinstance(obj, list):
        return obj

    if isinstance(obj, dict):
        for key in (
            "data", "Data",
            "results", "Results",
            "result", "Result",
            "timeseries", "Timeseries", "TimeSeries",
            "series", "Series",
        ):
            val = obj.get(key)
            if isinstance(val, list):
                return val

    return []


def _periods_from_start(start_date, n, frequency):
    if n <= 0:
        return []

    start = pd.to_datetime(
        start_date,
        errors="coerce",
    )

    if pd.isna(start):
        return [None] * n

    freq = str(frequency or "").lower()

    if freq in {"a", "annual", "annually", "yearly", "year"}:
        return [
            (start + pd.DateOffset(years=i)).strftime("%Y-%m-%d")
            for i in range(n)
        ]

    if freq in {"q", "quarterly", "quarter"}:
        return [
            (start + pd.DateOffset(months=3*i)).strftime("%Y-%m-%d")
            for i in range(n)
        ]

    if freq in {"m", "monthly", "month"}:
        return [
            (start + pd.DateOffset(months=i)).strftime("%Y-%m-%d")
            for i in range(n)
        ]

    return [
        (start + pd.DateOffset(years=i)).strftime("%Y-%m-%d")
        for i in range(n)
    ]


def _response_metadata(series, dim_names):
    meta = metadata_lookup(series)

    for dim in dim_names:
        if dim in meta:
            return meta[dim]

    return None


def parse_data_get_response(obj, requested_rows):
    series_list = response_series_list(obj)
    if not series_list:
        return pd.DataFrame()

    req_by_key = {
        str(r["timeseries_key"]): r
        for r in requested_rows
    }

    rows = []

    for idx, series in enumerate(series_list):
        if not isinstance(series, dict):
            continue

        values = series.get("data")
        if not isinstance(values, list):
            values = series.get("Data")
        if not isinstance(values, list):
            continue

        ts_key = str(
            series.get("id")
            or series.get("timeseriesKey")
            or series.get("TimeSeriesKey")
            or series.get("key")
            or ""
        )

        req = req_by_key.get(ts_key)
        if req is None and idx < len(requested_rows):
            req = requested_rows[idx]
        if req is None:
            continue

        frequency = (
            series.get("frequency")
            or series.get("Frequency")
            or req.get("frequency")
            or "annual"
        )

        periods = _periods_from_start(
            series.get("startDate") or series.get("StartDate"),
            len(values),
            frequency,
        )

        scale = series.get("scaleValue", 1)
        try:
            scale = float(scale)
        except Exception:
            scale = 1.0

        country_meta = _response_metadata(
            series,
            ("country", "economy", "region", "location", "ref_area", "geo"),
        )
        indicator_meta = _response_metadata(
            series,
            ("indicator", "subject", "series", "item"),
        )

        country = (
            country_meta["name"]
            if country_meta
            else req.get("country_original")
        )
        country_code = (
            country_meta["key"]
            if country_meta
            else req.get("country_source_code")
        )

        indicator_name = req.get("indicator_name")
        indicator_code = req.get("indicator_code")

        for period, value in zip(periods, values):
            if value is None:
                continue

            try:
                numeric_value = float(value) * scale
            except Exception:
                continue

            rows.append({
                "country_original": country,
                "country_source_code": country_code,
                "indicator_code": indicator_code,
                "indicator_name": indicator_name,
                "timeseries_key": req.get("timeseries_key"),
                "TIME_PERIOD": period,
                "OBS_VALUE": numeric_value,
                "unit_original": series.get("unit"),
                "scale_value": scale,
                "frequency_original": frequency,
            })

    return pd.DataFrame(rows)


# ---------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------
def main():
    cfg = source_settings(SOURCE)

    host = cfg["api_host"].rstrip("/")
    dataset_id = cfg["dataset_id"]
    start_year = cfg["start_year"]
    end_year = cfg.get("end_year")

    base = Path(
        f"afdb_fiscal_data_latest_"
        f"{run_stamp()}"
    )
    data_dir = base / "data"
    meta_dir = base / "metadata"
    log_dir = base / "logs"

    for p in (
        data_dir,
        meta_dir,
        log_dir,
    ):
        p.mkdir(
            parents=True,
            exist_ok=True,
        )

    summary = []

    try:
        # --------------------------------------------------------------
        # 1. Metadata + WBFD-focused fiscal indicator discovery
        # --------------------------------------------------------------
        meta = dataset_metadata(
            host,
            dataset_id,
        )

        (
            meta_dir
            / "dataset_metadata.json"
        ).write_text(
            json.dumps(
                meta,
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        indicator_obj = dimension_items(
            host,
            dataset_id,
            "indicator",
        )

        all_indicators = extract_dimension_members(
            indicator_obj
        )

        broad_candidates = all_indicators[
            all_indicators["name"].str.contains(
                "|".join(
                    re.escape(k)
                    for k in cfg["fiscal_keywords"]
                ),
                case=False,
                regex=True,
                na=False,
            )
        ].copy()

        broad_candidates.to_csv(
            meta_dir
            / "fiscal_candidates_broad.csv",
            index=False,
            encoding="utf-8-sig",
        )

        fiscal = fiscal_members(
            all_indicators,
            cfg["fiscal_keywords"],
        )

        fiscal.to_csv(
            meta_dir
            / "fiscal_indicators_wbfd_relevant.csv",
            index=False,
            encoding="utf-8-sig",
        )

        if fiscal.empty:
            raise RuntimeError(
                "AfDB metadata returned no WBFD-relevant fiscal/debt indicators."
            )

        print(
            f"  AfDB {dataset_id}: "
            f"{len(broad_candidates)} broad fiscal/debt candidates"
        )
        print(
            f"  AfDB {dataset_id}: "
            f"{len(fiscal)} WBFD-relevant indicators retained"
        )

        fiscal_lookup = {
            str(r["code"]): {
                "code": str(r["code"]),
                "name": str(r["name"]),
            }
            for _, r in fiscal.iterrows()
        }

        indicator_codes = list(
            fiscal_lookup.keys()
        )

        # --------------------------------------------------------------
        # 2. Count + filtered list
        # --------------------------------------------------------------
        print(
            "  AfDB: requesting filtered fiscal/debt time-series count..."
        )

        ts_count = get_timeseries_count(
            host,
            dataset_id,
            indicator_codes,
            start_year,
            end_year,
        )

        print(
            f"  AfDB: filtered fiscal/debt time-series count="
            f"{ts_count:,}"
        )

        print(
            "  AfDB: downloading filtered fiscal/debt time-series list..."
        )

        filtered_series = get_filtered_timeseries(
            host,
            dataset_id,
            indicator_codes,
            start_year,
            end_year,
        )

        print(
            f"  AfDB: filtered time-series returned="
            f"{len(filtered_series):,}"
        )

        (
            log_dir
            / "filtered_timeseries_sample100.json"
        ).write_text(
            json.dumps(
                filtered_series[:100],
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        selected = selected_timeseries_frame(
            filtered_series,
            fiscal_lookup,
            dataset_id,
        )

        selected.to_csv(
            meta_dir
            / "selected_fiscal_timeseries_fullcoverage.csv",
            index=False,
            encoding="utf-8-sig",
        )

        print(
            f"  AfDB: selected fiscal/debt time series="
            f"{len(selected):,}"
        )

        if ts_count > 0 and len(selected) < min(ts_count, 1000):
            print(
                "  AfDB NOTE: selected count is below filtered count; "
                "metadata matching audit saved for review."
            )

        # --------------------------------------------------------------
        # 3. Download all selected observations
        # --------------------------------------------------------------
        selected_records = selected.to_dict(
            "records"
        )

        batches = list(
            chunked(
                selected_records,
                100,
            )
        )

        all_values = []
        audit = []

        for bno, batch in enumerate(
            batches,
            1,
        ):
            if (
                bno == 1
                or bno % 10 == 0
                or bno == len(batches)
            ):
                print(
                    f"    AfDB data batch "
                    f"{bno}/{len(batches)} "
                    f"({len(batch)} series)"
                )

            try:
                r, obj = get_values_for_keys(
                    host,
                    dataset_id,
                    batch,
                    start_year,
                    end_year,
                )

                if (
                    len(r.content) > 2
                    and not (
                        log_dir
                        / "data_get_first_nonempty_response.json"
                    ).exists()
                ):
                    (
                        log_dir
                        / "data_get_first_nonempty_response.json"
                    ).write_text(
                        json.dumps(
                            obj,
                            ensure_ascii=False,
                            indent=2,
                        )[:500000],
                        encoding="utf-8",
                    )

                parsed = parse_data_get_response(
                    obj,
                    batch,
                )

                audit.append({
                    "batch": bno,
                    "requested_series": len(batch),
                    "http_status": r.status_code,
                    "response_bytes": len(r.content),
                    "parsed_observations": len(parsed),
                })

                if not parsed.empty:
                    all_values.append(
                        parsed
                    )

            except Exception as e:
                audit.append({
                    "batch": bno,
                    "requested_series": len(batch),
                    "parsed_observations": 0,
                    "error": str(e),
                })

        pd.DataFrame(audit).to_csv(
            log_dir
            / "data_get_audit.csv",
            index=False,
            encoding="utf-8-sig",
        )

        if not all_values:
            raise RuntimeError(
                "AfDB filtered time series were found, but /data/get "
                "returned no usable observations."
            )

        raw = pd.concat(
            all_values,
            ignore_index=True,
            sort=False,
        )

        # --------------------------------------------------------------
        # 4. Year/value QC
        # --------------------------------------------------------------
        raw["year"] = pd.to_numeric(
            raw["TIME_PERIOD"]
            .astype("string")
            .str.extract(
                r"((?:19|20)\d{2})",
                expand=False,
            ),
            errors="coerce",
        )

        raw = raw[
            raw["year"].ge(
                start_year
            )
            & raw["OBS_VALUE"].notna()
        ].copy()

        if end_year is not None:
            raw = raw[
                raw["year"].le(
                    end_year
                )
            ].copy()

        qc = validate_observations(
            raw,
            SOURCE,
            dataset_id,
            "country_original",
            "year",
            "OBS_VALUE",
        )

        # --------------------------------------------------------------
        # 5. Coverage / unit diagnostics
        # --------------------------------------------------------------
        coverage_indicator = (
            raw.groupby(
                [
                    "indicator_code",
                    "indicator_name",
                    "unit_original",
                ],
                dropna=False,
            )
            .agg(
                rows=("OBS_VALUE", "size"),
                countries=(
                    "country_original",
                    lambda x: x.dropna().nunique(),
                ),
                min_year=("year", "min"),
                max_year=("year", "max"),
            )
            .reset_index()
            .sort_values(
                ["countries", "rows"],
                ascending=False,
            )
        )

        coverage_indicator.to_csv(
            meta_dir
            / "coverage_by_indicator_unit.csv",
            index=False,
            encoding="utf-8-sig",
        )

        coverage_country = (
            raw.groupby(
                "country_original",
                dropna=False,
            )
            .agg(
                indicators=(
                    "indicator_code",
                    "nunique",
                ),
                rows=("OBS_VALUE", "size"),
                min_year=("year", "min"),
                max_year=("year", "max"),
            )
            .reset_index()
            .sort_values(
                "indicators",
                ascending=False,
            )
        )

        coverage_country.to_csv(
            meta_dir
            / "coverage_by_country.csv",
            index=False,
            encoding="utf-8-sig",
        )

        unit_summary = (
            raw.groupby(
                "unit_original",
                dropna=False,
            )
            .agg(
                rows=("OBS_VALUE", "size"),
                indicators=(
                    "indicator_code",
                    "nunique",
                ),
                countries=(
                    "country_original",
                    lambda x: x.dropna().nunique(),
                ),
            )
            .reset_index()
            .sort_values(
                "rows",
                ascending=False,
            )
        )

        unit_summary.to_csv(
            meta_dir
            / "unit_summary.csv",
            index=False,
            encoding="utf-8-sig",
        )

        # --------------------------------------------------------------
        # 6. Standardized output
        # --------------------------------------------------------------
        std = standardize(
            raw,
            "AFDB_AIH",
            country_col="country_original",
            year_col="year",
            value_col="OBS_VALUE",
            indicator_col="indicator_name",
            unit_col="unit_original",
            currency_col=None,
        )

        stamp = datetime.now().isoformat(
            timespec="seconds"
        )

        for df in (
            raw,
            std,
        ):
            df["SOURCE_DATASET"] = (
                dataset_id
            )
            df["DOWNLOAD_TIMESTAMP"] = (
                stamp
            )

        raw_file = (
            data_dir
            / f"{dataset_id}_fiscal_raw_fullcoverage.csv"
        )

        std_file = (
            data_dir
            / f"{dataset_id}_fiscal_standardized_fullcoverage.csv"
        )

        raw.to_csv(
            raw_file,
            index=False,
            encoding="utf-8-sig",
        )

        std.to_csv(
            std_file,
            index=False,
            encoding="utf-8-sig",
        )

        summary.append({
            "dataset": dataset_id,
            **qc,
            "broad_candidates": len(broad_candidates),
            "wbfd_indicators": len(fiscal),
            "filtered_timeseries_count": ts_count,
            "selected_timeseries": len(selected),
            "actual_indicators": raw["indicator_code"].nunique(),
            "actual_countries": raw["country_original"].nunique(),
            "status": "SUCCESS",
            "raw_file": str(raw_file),
            "standardized_file": str(std_file),
        })

        print(
            f"  AfDB SUCCESS "
            f"rows={qc['rows']:,} "
            f"countries={qc['countries']} "
            f"indicators={raw['indicator_code'].nunique()} "
            f"years={qc['actual_min_year']}-"
            f"{qc['actual_max_year']}"
        )

    except Exception as e:
        print(
            f"  AFDB FAILED: {e}"
        )

        summary.append({
            "dataset": dataset_id,
            "rows": 0,
            "status": "FAILED",
            "message": str(e),
        })

    summary_df = pd.DataFrame(
        summary
    )

    summary_df.to_csv(
        log_dir
        / "download_summary_latest.csv",
        index=False,
        encoding="utf-8-sig",
    )

    print(
        f"\nAfDB output root: "
        f"{base.resolve()}"
    )

    return summary_df


if __name__ == "__main__":
    main()
