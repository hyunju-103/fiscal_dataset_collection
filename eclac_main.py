
from __future__ import annotations

import json
import re
from pathlib import Path
from datetime import datetime
import pandas as pd

from common import (
    get, standardize, source_settings, filter_years,
    validate_observations, run_stamp
)

SOURCE = "ECLAC"
BASE = "https://api-cepalstat.cepal.org/cepalstat/api/v1"


def safe_name(x):
    return re.sub(r"[^0-9A-Za-z_]+", "_", str(x)).strip("_")


def extract_cepalstat_observations(payload: dict) -> pd.DataFrame:
    """Correctly unpack CEPALSTAT v1 response: body.data + body.dimensions."""
    body = payload.get("body") if isinstance(payload, dict) else None
    if not isinstance(body, dict):
        raise RuntimeError("CEPALSTAT response has no body object.")

    observations = body.get("data")
    dimensions = body.get("dimensions")
    if not isinstance(observations, list) or not observations:
        raise RuntimeError("CEPALSTAT body.data contains no observations.")
    if not isinstance(dimensions, list) or not dimensions:
        raise RuntimeError("CEPALSTAT body.dimensions is missing.")

    raw = pd.json_normalize(observations)

    # Build member-id -> label maps for every dimension.
    for dim in dimensions:
        dim_id = dim.get("id")
        dim_name = dim.get("name") or f"dimension_{dim_id}"
        source_col = f"dim_{dim_id}"
        if source_col not in raw.columns:
            continue
        members = dim.get("members") or []
        member_name = {m.get("id"): m.get("name") for m in members}
        member_order = {m.get("id"): m.get("order") for m in members}

        label_col = safe_name(dim_name)
        raw[label_col] = raw[source_col].map(member_name)
        raw[f"{label_col}__ID"] = raw[source_col]
        raw[f"{label_col}__ORDER"] = raw[source_col].map(member_order)

    # Preserve source metadata fields on every observation.
    metadata = body.get("metadata") or {}
    raw["INDICATOR_ID"] = metadata.get("indicator_id")
    raw["INDICATOR_NAME"] = metadata.get("indicator_name")
    raw["INDICATOR_UNIT"] = metadata.get("unit")
    raw["INDICATOR_LAST_UPDATE"] = metadata.get("last_update")
    return raw


def find_dim_col(df, pattern):
    rgx = re.compile(pattern, re.I)
    return next((c for c in df.columns if rgx.search(c) and not c.endswith(("__ID", "__ORDER"))), None)


def main():
    cfg = source_settings(SOURCE)
    indicators = cfg["indicators"]

    base = Path(f"eclac_data_latest_{run_stamp()}")
    data_dir, meta_dir, log_dir = base/"data", base/"metadata", base/"logs"
    for p in (data_dir, meta_dir, log_dir):
        p.mkdir(parents=True, exist_ok=True)

    summary = []
    for dataset_name, indicator_id in indicators.items():
        print(f"  ECLAC {dataset_name} ({indicator_id})")
        try:
            url = f"{BASE}/indicator/{indicator_id}/data"
            payload = get(url).json()
            (meta_dir / f"{dataset_name}_{indicator_id}_response.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )

            raw = extract_cepalstat_observations(payload)

            year_col = find_dim_col(raw, r"year|año|anos|years")
            country_col = "iso3" if "iso3" in raw.columns else find_dim_col(raw, r"country|pa[ií]s")
            value_col = "value"

            raw = filter_years(raw, year_col, SOURCE)
            qc = validate_observations(raw, SOURCE, dataset_name, country_col, year_col, value_col)

            # Indicator key includes the classification dimensions, not only the dataset name.
            classification_cols = [
                c for c in raw.columns
                if c not in {"value","source_id","notes_ids","iso3","INDICATOR_ID","INDICATOR_NAME",
                             "INDICATOR_UNIT","INDICATOR_LAST_UPDATE"}
                and not c.startswith("dim_")
                and not c.endswith(("__ID","__ORDER"))
                and c not in {year_col, country_col}
            ]
            if classification_cols:
                raw["_indicator_key"] = raw[classification_cols].astype("string").fillna("").agg(" | ".join, axis=1)
            else:
                raw["_indicator_key"] = raw["INDICATOR_NAME"]

            std = standardize(
                raw, "ECLAC_CEPALSTAT",
                country_col=country_col,
                year_col=year_col,
                value_col=value_col,
                indicator_col="_indicator_key",
                unit_col="INDICATOR_UNIT",
            )

            stamp = datetime.now().isoformat(timespec="seconds")
            for frame in (raw, std):
                frame["SOURCE_DATASET"] = dataset_name
                frame["INDICATOR_ID"] = indicator_id
                frame["DOWNLOAD_TIMESTAMP"] = stamp

            raw_file = data_dir / f"{dataset_name}_{indicator_id}_latest_raw.csv"
            std_file = data_dir / f"{dataset_name}_{indicator_id}_latest_standardized.csv"
            raw.to_csv(raw_file, index=False, encoding="utf-8-sig")
            std.to_csv(std_file, index=False, encoding="utf-8-sig")

            summary.append({
                "dataset": dataset_name, "indicator_id": indicator_id,
                **qc, "status": "SUCCESS", "data_file": str(std_file)
            })
            print(f"    SUCCESS rows={qc['rows']:,} valid={qc['valid_observations']:,} "
                  f"countries={qc['countries']} years={qc['actual_min_year']}-{qc['actual_max_year']}")
        except Exception as e:
            print(f"    FAILED: {e}")
            summary.append({"dataset": dataset_name, "indicator_id": indicator_id,
                            "rows": 0, "status": "FAILED", "message": str(e)})

    summary_df = pd.DataFrame(summary)
    summary_df.to_csv(log_dir/"download_summary_latest.csv", index=False, encoding="utf-8-sig")
    print(f"\nECLAC output root: {base.resolve()}")
    return summary_df


if __name__ == "__main__":
    main()
