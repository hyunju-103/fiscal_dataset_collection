from __future__ import annotations

import re
import time
from io import StringIO
from pathlib import Path
from datetime import datetime
import xml.etree.ElementTree as ET

import pandas as pd

from common import get, source_settings, request_settings, run_stamp

SOURCE = "OECD"
AGENCY = "OECD.GOV.GIP"
REST = "https://sdmx.oecd.org/public/rest"
DATAFLOW_CATALOG_URL = f"{REST}/dataflow/all"

# No observation-year or dataset-year setting lives in this file.
# Both come from common.py / OECD catalogue discovery.
DATASET_SPECS = {
    "01_gov_public_finance": {
        "regex": r"^DSD_GOV@DF_GOV_PF_(\d{4})$",
        "key": "A......",
    },
    "02_gov_cofog": {
        "regex": r"^DSD_GOV_COFOG@DF_GOV_COFOG_(\d{4})$",
        "key": "A...PT_B1GQ+PT_OTE_S13+PT_GPROC_S13+PT_OTE_S13_FNC+PT_P5L_S13....",
    },
    "03_gov_financial_instruments": {
        "regex": r"^DSD_GOV_FIN_INSTR@DF_GOV_FIN_INSTR_(\d{4})$",
        "key": "A........",
    },
    "04_gov_transactions": {
        "regex": r"^DSD_GOV_TRANSACTION@DF_GOV_TRANSACTION_(\d{4})$",
        "key": "A...PT_B1GQ+PT_TAX_REV+PT_OTE_S13+PT_OTR_S13+PT_PCOS_S13+PT_EXP_OUT_S13....",
    },
    "05_gov_level": {
        "regex": r"^DSD_GOV_LEVEL@DF_GOV_LEVEL_(\d{4})$",
        "key": "A...PT_OTE_S13+PT_OTR_S13+PT_GPROC_S13+PT_P5L_S13...",
    },
}


def _local(tag: str) -> str:
    return tag.split("}")[-1]


def discover_catalog() -> list[dict]:
    """Download OECD's full SDMX dataflow catalogue and return GOV.GIP flows."""
    r = get(DATAFLOW_CATALOG_URL, headers={"Accept": "application/vnd.sdmx.structure+xml;version=2.0"})
    root = ET.fromstring(r.content)
    rows = []
    for el in root.iter():
        if _local(el.tag) != "Dataflow":
            continue
        agency = el.attrib.get("agencyID") or el.attrib.get("agencyId")
        flow_id = el.attrib.get("id")
        version = el.attrib.get("version") or ""
        if agency == AGENCY and flow_id:
            rows.append({"agency": agency, "flow_id": flow_id, "version": version})
    if not rows:
        raise RuntimeError("No OECD.GOV.GIP dataflows found in OECD dataflow catalogue.")
    return rows


def _version_key(version: str):
    try:
        return tuple(int(x) for x in re.findall(r"\d+", version))
    except Exception:
        return (0,)


def discover_latest_flows() -> dict[str, dict]:
    """Find the newest usable _YYYY dataflow for each fiscal dataset family."""
    cfg = source_settings(SOURCE)
    if not cfg.get("latest_vintage", True):
        raise ValueError("OECD is designed for latest_vintage=True in common.py.")

    catalog = discover_catalog()
    resolved = {}
    for dataset_name, spec in DATASET_SPECS.items():
        candidates = []
        rx = re.compile(spec["regex"])
        for row in catalog:
            m = rx.match(row["flow_id"])
            if not m:
                continue
            candidates.append({**row, "dataset_year": int(m.group(1))})
        if not candidates:
            raise RuntimeError(f"No OECD dataflow matched {spec['regex']}")

        # Newest vintage first; newest SDMX version within a vintage first.
        candidates.sort(key=lambda x: (x["dataset_year"], _version_key(x["version"])), reverse=True)

        selected = None
        for cand in candidates:
            structure_url = (
                f"{REST}/dataflow/{AGENCY}/{cand['flow_id']}/{cand['version']}?references=all"
            )
            try:
                get(structure_url)
                selected = cand
                break
            except Exception as e:
                print(f"[{dataset_name}] candidate rejected: {cand['flow_id']} {cand['version']} ({e})")
        if selected is None:
            raise RuntimeError(f"No usable OECD candidate found for {dataset_name}")

        resolved[dataset_name] = {**spec, **selected}
    return resolved


def build_urls(flow: dict) -> tuple[str, str]:
    cfg = source_settings(SOURCE)
    params = [f"startPeriod={cfg['start_year']}"]
    if cfg.get("end_year") is not None:
        params.append(f"endPeriod={cfg['end_year']}")
    params += ["dimensionAtObservation=AllDimensions", "format=csvfilewithlabels"]
    query = "&".join(params)

    data_url = (
        f"{REST}/data/{AGENCY},{flow['flow_id']},{flow['version']}/"
        f"{flow['key']}?{query}"
    )
    structure_url = (
        f"{REST}/dataflow/{AGENCY}/{flow['flow_id']}/{flow['version']}?references=all"
    )
    return data_url, structure_url


def download_data(data_url: str) -> pd.DataFrame:
    r = get(data_url, headers={"Accept": "text/csv"})
    df = pd.read_csv(StringIO(r.text))
    if df.empty:
        raise RuntimeError("OECD data response parsed successfully but contained zero rows.")
    return df


def save_structure(structure_url: str, output_file: Path) -> Path:
    r = get(structure_url)
    output_file.write_bytes(r.content)
    return output_file


def extract_structure_labels(dataset_name: str, dataset_year: int, structure_file: Path) -> pd.DataFrame:
    root = ET.parse(structure_file).getroot()
    rows = []
    for element in root.iter():
        if _local(element.tag) != "Codelist":
            continue
        codelist_id = element.attrib.get("id")
        codelist_name = None
        for child in element:
            if _local(child.tag) == "Name" and child.text:
                codelist_name = child.text.strip()
                break
        for child in element:
            if _local(child.tag) != "Code":
                continue
            code = child.attrib.get("id")
            label = None
            for code_child in child:
                if _local(code_child.tag) == "Name" and code_child.text:
                    label = code_child.text.strip()
                    break
            rows.append({
                "dataset": dataset_name,
                "dataset_year": dataset_year,
                "codelist_id": codelist_id,
                "codelist_name": codelist_name,
                "code": code,
                "label": label,
            })
    return pd.DataFrame(rows)


def main():
    req = request_settings()
    flows = discover_latest_flows()
    selected_years = sorted({x["dataset_year"] for x in flows.values()})
    folder_vintage = str(selected_years[0]) if len(selected_years) == 1 else "mixed_latest"

    base = Path(f"oecd_data_{folder_vintage}_{run_stamp()}")
    data_dir = base / "data"
    structure_dir = base / "structure"
    log_dir = base / "logs"
    for p in (data_dir, structure_dir, log_dir):
        p.mkdir(parents=True, exist_ok=True)

    summary = []
    all_labels = []

    for number, (dataset_name, flow) in enumerate(flows.items(), start=1):
        print(f"\n[{number}/{len(flows)}] OECD {dataset_name}: {flow['flow_id']} v{flow['version']}")
        data_url, structure_url = build_urls(flow)
        stamp = datetime.now().isoformat(timespec="seconds")

        try:
            structure_file = save_structure(
                structure_url,
                structure_dir / f"{dataset_name}_{flow['dataset_year']}_structure.xml",
            )
            labels = extract_structure_labels(dataset_name, flow["dataset_year"], structure_file)
            if not labels.empty:
                labels.to_csv(
                    structure_dir / f"{dataset_name}_{flow['dataset_year']}_code_labels.csv",
                    index=False, encoding="utf-8-sig"
                )
                all_labels.append(labels)

            df = download_data(data_url)
            df["SOURCE_DATASET"] = dataset_name
            df["DATAFLOW_ID"] = flow["flow_id"]
            df["DATASET_YEAR"] = flow["dataset_year"]
            df["SDMX_VERSION"] = flow["version"]
            df["DOWNLOAD_TIMESTAMP"] = stamp
            out_file = data_dir / f"{dataset_name}_{flow['dataset_year']}_ALL.csv"
            df.to_csv(out_file, index=False, encoding="utf-8-sig")

            years = pd.to_numeric(df.get("TIME_PERIOD"), errors="coerce") if "TIME_PERIOD" in df else pd.Series(dtype=float)
            countries = df["REF_AREA"].dropna().nunique() if "REF_AREA" in df else None
            summary.append({
                "dataset": dataset_name,
                "dataflow_id": flow["flow_id"],
                "dataset_year": flow["dataset_year"],
                "sdmx_version": flow["version"],
                "countries": countries,
                "requested_start_year": source_settings(SOURCE)["start_year"],
                "requested_end_year": source_settings(SOURCE).get("end_year"),
                "actual_min_year": years.min() if not years.empty else None,
                "actual_max_year": years.max() if not years.empty else None,
                "rows": len(df),
                "columns": len(df.columns),
                "status": "SUCCESS",
                "data_url": data_url,
                "structure_url": structure_url,
                "data_file": str(out_file),
            })
        except Exception as e:
            summary.append({
                "dataset": dataset_name,
                "dataflow_id": flow["flow_id"],
                "dataset_year": flow["dataset_year"],
                "sdmx_version": flow["version"],
                "status": "FAILED",
                "message": str(e),
                "data_url": data_url,
                "structure_url": structure_url,
            })

        if number < len(flows):
            time.sleep(req["sleep"])

    if all_labels:
        pd.concat(all_labels, ignore_index=True).to_csv(
            structure_dir / "all_code_labels_latest.csv", index=False, encoding="utf-8-sig"
        )

    summary_df = pd.DataFrame(summary)
    summary_df.to_csv(log_dir / "download_summary_latest.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(list(flows.values())).to_csv(
        log_dir / "resolved_dataflows_latest.csv", index=False, encoding="utf-8-sig"
    )
    print(f"\nOECD output root: {base.resolve()}")
    return summary_df


if __name__ == "__main__":
    main()
