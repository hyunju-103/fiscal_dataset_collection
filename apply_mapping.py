import argparse
import pandas as pd

def apply_mapping(data, mapping):
    """
    mapping.csv minimum columns:
      source, indicator_original, wbfd_mnemonic
    Optional:
      source_unit, target_unit, multiplier, notes
    """
    keys = ["source","indicator_original"]
    out = data.merge(mapping, on=keys, how="left", suffixes=("","_map"))
    if "multiplier" in out.columns:
        m = pd.to_numeric(out["multiplier"], errors="coerce").fillna(1)
        mask = out["value_lcu_mn"].notna()
        out.loc[mask, "value_lcu_mn"] = out.loc[mask, "value_lcu_mn"] * m[mask]
    return out

if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--input", required=True)
    p.add_argument("--mapping", required=True)
    p.add_argument("--output", required=True)
    a=p.parse_args()
    apply_mapping(pd.read_csv(a.input), pd.read_csv(a.mapping)).to_csv(a.output,index=False)
