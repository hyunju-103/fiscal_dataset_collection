"""
Conversion helper.

Expected standardized columns:
country_code, year, value_original, unit_original, currency_original.

Provide:
- gdp.csv: country_code, year, gdp_lcu_mn
- fx.csv : country_code, year, currency_original, lcu_per_foreign_currency

Rules:
1. Local-currency amount -> divide/multiply according to source scale to millions.
2. % GDP -> value/100 * source-institution GDP in LCU millions.
3. Foreign currency -> value * source-institution FX (LCU per foreign currency), then scale to millions.
"""
import argparse
import pandas as pd

def convert(df, gdp=None, fx=None):
    out = df.copy()
    out["value_lcu_mn"] = pd.to_numeric(out.get("value_lcu_mn"), errors="coerce")
    val = pd.to_numeric(out["value_original"], errors="coerce")
    unit = out["unit_original"].fillna("").astype(str).str.lower()

    if gdp is not None:
        out = out.merge(gdp, on=["country_code","year"], how="left")
        mask = unit.str.contains("%") | unit.str.contains("percent") | unit.str.contains("share of gdp")
        out.loc[mask, "value_lcu_mn"] = val[mask] / 100.0 * out.loc[mask, "gdp_lcu_mn"]
        out.loc[mask, "conversion_note"] = "%GDP × source GDP (LCU mn)"

    if fx is not None:
        out = out.merge(fx, on=["country_code","year","currency_original"], how="left")
        mask = out["value_lcu_mn"].isna() & out["lcu_per_foreign_currency"].notna()
        out.loc[mask, "value_lcu_mn"] = val[mask] * out.loc[mask, "lcu_per_foreign_currency"]
        out.loc[mask, "conversion_note"] = "foreign currency × source FX"

    return out

if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--input", required=True)
    p.add_argument("--gdp")
    p.add_argument("--fx")
    p.add_argument("--output", required=True)
    a=p.parse_args()
    df=pd.read_csv(a.input)
    gdp=pd.read_csv(a.gdp) if a.gdp else None
    fx=pd.read_csv(a.fx) if a.fx else None
    convert(df,gdp,fx).to_csv(a.output,index=False)
