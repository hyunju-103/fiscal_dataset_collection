"""
Generic institutional bulk-download adapter for sources without a stable public data API.
Suitable for CIAT, BCEAO, BEAC/CEMAC and AMF once the exact CSV/XLSX download URL is known.
"""
import argparse, io
import pandas as pd
from common import get, standardize, save_pair

def fetch(url, sheet=None):
    r = get(url)
    u = url.lower()
    ctype = r.headers.get("content-type","").lower()
    if ".xlsx" in u or ".xls" in u or "spreadsheet" in ctype or "excel" in ctype:
        return pd.read_excel(io.BytesIO(r.content), sheet_name=sheet or 0)
    if ".json" in u or "json" in ctype:
        obj = r.json()
        return pd.json_normalize(obj if isinstance(obj, list) else obj.get("data", obj))
    return pd.read_csv(io.BytesIO(r.content))

def run(source, url, country_col=None, year_col=None, value_col=None,
        indicator_col=None, unit_col=None, currency_col=None, sheet=None, out_dir="output"):
    raw = fetch(url, sheet)
    std = standardize(raw, source, country_col, year_col, value_col, indicator_col, unit_col, currency_col)
    save_pair(raw, std, source.lower().replace("/","_"), out_dir)

if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--source", required=True, choices=["CIAT","BCEAO","BEAC_CEMAC","AMF"])
    p.add_argument("--url", required=True)
    p.add_argument("--sheet")
    p.add_argument("--country-col")
    p.add_argument("--year-col")
    p.add_argument("--value-col")
    p.add_argument("--indicator-col")
    p.add_argument("--unit-col")
    p.add_argument("--currency-col")
    p.add_argument("--out-dir", default="output")
    a=p.parse_args()
    run(a.source,a.url,a.country_col,a.year_col,a.value_col,a.indicator_col,
        a.unit_col,a.currency_col,a.sheet,a.out_dir)
