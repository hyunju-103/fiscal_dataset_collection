
from __future__ import annotations
from pathlib import Path
from datetime import datetime
import importlib
import time
import requests
import pandas as pd

try:
    import pycountry
except ImportError:
    pycountry = None

SOURCE_SETTINGS = {
    "OECD": {
        "start_year": 2007, "end_year": None, "latest_vintage": True, "enabled": True
    },
    "ECLAC": {
        "start_year": 2007, "end_year": None, "enabled": True,
        "indicators": {
            "tax_revenue_by_type_lcu": 845,
            "government_operations_lcu": 1259,
            "public_debt_usd_mn": 1239,
            "natural_resource_revenue_lcu": 3353,
            "public_spending_by_function_lcu": 4409,
            "social_expenditure_cofog_lcu": 3126,
        },
    },
    "EUROSTAT": {
        "start_year": 2007, "end_year": None, "enabled": True,
        "datasets": ["gov_10a_main","gov_10a_taxag","gov_10a_exp","gov_10dd_edpt1","gov_10q_ggdebt"],
    },
    "ADB": {
        "start_year": 2007, "end_year": None, "enabled": True,
        "preferred_flows": ["GG_GF","GG"],
        "fallback_discovery": True,
        "query_chunk_size": 15,
        "fiscal_keywords": [
            "government revenue","tax revenue","government taxes",
            "government expenditure","government expense",
            "net lending","net borrowing","fiscal balance","budget balance",
            "interest payment","social protection","social security",
            "public debt","government debt","external debt"
        ],
    },
    "AFDB": {
        "start_year": 2007, "end_year": None, "enabled": True,
        "dataset_id": "nbyenxf",
        "api_host": "https://dataportal.opendataforafrica.org",
        "fiscal_keywords": [
            "revenue","tax","grant","expenditure","expense","wage","compensation",
            "interest","fiscal balance","budget balance","deficit","surplus",
            "financing","public debt","government debt","external debt","domestic debt"
        ],
    },
    "IDB": {
        "start_year": 2007, "end_year": None, "enabled": True,
        "latest_vintage": True,
        "latin_macro_watch_package": "latin-macro-watch-dataset",
        "latin_macro_watch_resource_name": "Latin Macro Watch - Dataset",
        "debt_package_query": "Latin America Caribbean Standardized Public Debt Database",
    },
    "CIAT": {
        "start_year": 2007, "end_year": None, "enabled": True,
        "mode": "explore",
        "source_pages": [
            "https://www.ciat.org/ciatdata/?lang=en",
            "https://www.ciat.org/tax-statistics-oecd-ciat-idb-eclac/?lang=en",
            "https://www.ciat.org/base-de-datos-de-recaudacion-bid-ciat/"
        ],
    },
    "BCEAO": {
        "start_year": 2007, "end_year": None, "enabled": True,
        "mode": "explore",
        "portal": "https://www.edenpub.bceao.int/en",
        "fiscal_scope": ["TOFE","DETTE PUBLIQUE EXTERIEURE"],
    },
    "CEMAC": {
        "start_year": 2007, "end_year": None, "enabled": True,
        "mode": "explore",
        "portal": "https://www.beac.int/bdemfcemac",
        "info_page": "https://www.beac.int/economie-stats/base-de-donnees-economiques-monetaires-financieres/",
        "public_login": "public",
        "public_password": "public",
    },
    "AMF": {
        "start_year": 2007, "end_year": None, "enabled": True,
        "mode": "explore",
        "portal": "https://www.amf.org.ae/en/arabic_economic_database",
        "info_page": "https://www.amf.org.ae/en/statistics",
    },
}

REQUEST_SETTINGS = {"timeout": 300, "retries": 3, "sleep": 5}
HEADERS = {"User-Agent": "WorldBank-BetterData/3.0", "Accept": "*/*"}

RUN_MODULES = [
    ("OECD","oecd_main"),
    ("ECLAC","eclac_main"),
    ("EUROSTAT","eurostat_main"),
    ("ADB","adb_main"),
    ("AFDB","afdb_aih_main"),
    ("IDB","idb_main"),
    ("CIAT","ciat_main"),
    ("BCEAO","bceao_main"),
    ("CEMAC","cemac_main"),
    ("AMF","amf_main"),
]

def source_settings(source):
    return dict(SOURCE_SETTINGS[source.upper()])

def request_settings():
    return dict(REQUEST_SETTINGS)

def get(url, params=None, headers=None, timeout=None, retries=None, sleep=None, stream=False):
    cfg = request_settings()
    timeout = cfg["timeout"] if timeout is None else timeout
    retries = cfg["retries"] if retries is None else retries
    sleep = cfg["sleep"] if sleep is None else sleep
    h = HEADERS.copy()
    if headers: h.update(headers)
    last = None
    for i in range(retries):
        try:
            r = requests.get(url, params=params, headers=h, timeout=timeout, stream=stream)
            r.raise_for_status()
            return r
        except Exception as e:
            last = e
            if i < retries-1: time.sleep(sleep*(i+1))
    raise last

def post(url, json_data=None, data=None, headers=None, timeout=None, retries=None, sleep=None):
    cfg = request_settings()
    timeout = cfg["timeout"] if timeout is None else timeout
    retries = cfg["retries"] if retries is None else retries
    sleep = cfg["sleep"] if sleep is None else sleep
    h = HEADERS.copy()
    if headers: h.update(headers)
    last = None
    for i in range(retries):
        try:
            r = requests.post(url, json=json_data, data=data, headers=h, timeout=timeout)
            r.raise_for_status()
            return r
        except Exception as e:
            last = e
            if i < retries-1: time.sleep(sleep*(i+1))
    raise last

def wb_like_country_code(x):
    if x is None or pd.isna(x): return None
    s = str(x).strip()
    aliases = {
        "Taipei,China":"TWN","China, People's Republic of":"CHN",
        "Korea, Republic of":"KOR","Türkiye":"TUR",
        "Bolivia (Plurinational State of)":"BOL","Venezuela (Bolivarian Republic of)":"VEN"
    }
    if s in aliases: return aliases[s]
    if len(s)==3 and s.isalpha(): return s.upper()
    if pycountry is None: return None
    try:
        c = pycountry.countries.get(alpha_2=s.upper()) if len(s)==2 else pycountry.countries.lookup(s)
        return c.alpha_3 if c else None
    except Exception:
        return None

def extract_year(values):
    s = values.astype("string").str.strip()
    y = pd.to_numeric(s.str.extract(r"((?:19|20)\d{2})", expand=False), errors="coerce")
    return y.fillna(pd.to_numeric(values, errors="coerce")).astype("Float64")

def filter_years(df, year_col, source):
    if not year_col or year_col not in df.columns: return df.copy()
    cfg = source_settings(source)
    y = extract_year(df[year_col])
    mask = y.ge(cfg["start_year"])
    if cfg.get("end_year") is not None: mask &= y.le(cfg["end_year"])
    return df.loc[mask.fillna(False)].copy()

def standardize(df, source, country_col=None, year_col=None, value_col=None,
                indicator_col=None, unit_col=None, currency_col=None):
    out = pd.DataFrame(index=df.index)
    out["source"] = source
    out["country_original"] = df[country_col] if country_col and country_col in df.columns else None
    out["country_code"] = out["country_original"].map(wb_like_country_code) if country_col else None
    out["year"] = extract_year(df[year_col]).round().astype("Int64") if year_col and year_col in df.columns else pd.NA
    out["indicator_original"] = df[indicator_col] if indicator_col and indicator_col in df.columns else None
    out["unit_original"] = df[unit_col] if unit_col and unit_col in df.columns else None
    out["currency_original"] = df[currency_col] if currency_col and currency_col in df.columns else None
    out["value_original"] = pd.to_numeric(df[value_col], errors="coerce") if value_col and value_col in df.columns else pd.NA
    out["value_lcu_mn"] = pd.NA
    out["wbfd_mnemonic"] = pd.NA
    out["conversion_note"] = pd.NA
    return out

def validate_observations(df, source, dataset, country_col, year_col, value_col):
    if df is None or df.empty:
        raise RuntimeError(f"{source}/{dataset}: zero rows.")
    missing=[n for n,c in [("country",country_col),("year",year_col),("value",value_col)]
             if not c or c not in df.columns]
    if missing:
        raise RuntimeError(f"{source}/{dataset}: missing required fields: {', '.join(missing)}. Columns={list(df.columns)[:50]}")
    y=extract_year(df[year_col])
    v=pd.to_numeric(df[value_col],errors="coerce")
    c=df[country_col].astype("string").str.strip()
    valid=y.notna() & v.notna() & c.notna() & c.ne("") & c.ne("<NA>")
    if valid.sum()==0:
        raise RuntimeError(f"{source}/{dataset}: no rows with country + year + numeric value.")
    return {
        "rows":int(len(df)),"valid_observations":int(valid.sum()),
        "countries":int(c[valid].nunique()),
        "actual_min_year":int(y[valid].min()),"actual_max_year":int(y[valid].max()),
        "missing_value_rate":float(1-v.notna().mean()),
    }

def run_stamp():
    return datetime.now().strftime("%Y%m%d")

def _module_status(result):
    if isinstance(result,pd.DataFrame) and "status" in result.columns and not result.empty:
        st=set(result["status"].dropna().astype(str).str.upper())
        if st=={"SUCCESS"}: return "SUCCESS",""
        if "SUCCESS" in st or any(x.startswith("PARTIAL") for x in st): return "PARTIAL","; ".join(sorted(st))
        return "FAILED","; ".join(sorted(st))
    return "SUCCESS",""

def _check_required_modules():
    here=Path(__file__).resolve().parent
    missing=[f"{m}.py" for _,m in RUN_MODULES if not (here/f"{m}.py").exists()]
    if missing: raise FileNotFoundError("Package incomplete: "+", ".join(missing))

def run_all():
    _check_required_modules()
    rows=[]
    print("="*100)
    print("WBFD BETTER DATA - ALL 10 SOURCES")
    print("="*100)
    for source,module_name in RUN_MODULES:
        cfg=source_settings(source)
        if not cfg.get("enabled",True):
            rows.append({"source":source,"status":"SKIPPED","message":"disabled"})
            continue
        print(f"\n[{source}] start={cfg['start_year']} end={cfg.get('end_year')} mode={cfg.get('mode','collector')}")
        try:
            result=importlib.import_module(module_name).main()
            status,msg=_module_status(result)
            print(f"[{source}] {status}" + (f": {msg}" if msg else ""))
            rows.append({"source":source,"status":status,"message":msg})
        except Exception as e:
            print(f"[{source}] FAILED: {e}")
            rows.append({"source":source,"status":"FAILED","message":str(e)})
    s=pd.DataFrame(rows)
    print("\n"+"="*100)
    print(s.to_string(index=False))
    f=Path(f"wbfd_run_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv")
    s.to_csv(f,index=False,encoding="utf-8-sig")
    print(f"\nRun summary saved: {f.resolve()}")
    return s

if __name__=="__main__":
    run_all()
