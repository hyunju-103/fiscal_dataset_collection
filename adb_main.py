
from __future__ import annotations
import io, re, time, json
from pathlib import Path
from datetime import datetime
import pandas as pd
from common import get, source_settings, filter_years, validate_observations, standardize, run_stamp

SOURCE="ADB"
API="https://kidb.adb.org/api"
SDMX=f"{API}/v4/sdmx"

COUNTRY_CANDIDATES=[
    "ECONOMY_CODE","ECONOMY","REF_AREA","LOCATION","COUNTRY_CODE",
    "economy_code","economy","Country","COUNTRY","country"
]
YEAR_CANDIDATES=["TIME_PERIOD","TIME","year","Year","YEAR","PERIOD"]
VALUE_CANDIDATES=["OBS_VALUE","VALUE","value","Value"]
INDICATOR_CANDIDATES=["INDICATOR","indicator","INDICATOR_CODE"]
UNIT_CANDIDATES=["UNIT_MEASURE","UNIT","unit","UNIT_CODE"]

def first(df,names):
    return next((c for c in names if c in df.columns),None)

def get_indicators(flow):
    obj=get(f"{API}/dataflow/indicators/{flow}").json()
    if isinstance(obj,dict):
        for k in ("data","results","result","indicators"):
            if isinstance(obj.get(k),list): obj=obj[k]; break
    if not isinstance(obj,list): return []
    rows=[]
    for x in obj:
        code=x.get("code") or x.get("id") or x.get("value")
        label=x.get("name") or x.get("label") or x.get("description") or x.get("text") or ""
        if isinstance(label,dict): label=" ".join(str(v) for v in label.values())
        if code: rows.append({"flow":flow,"code":str(code),"label":str(label)})
    return rows

def fiscal(rows,keywords):
    out=[]
    for x in rows:
        s=x["label"].lower()
        if any(k.lower() in s for k in keywords): out.append(x)
    return out

def chunks(xs,n):
    for i in range(0,len(xs),n): yield xs[i:i+n]

def fetch(flow,codes,start,end=None):
    # Official ADB KIDB key: FREQUENCY.INDICATOR(S).ECONOMY_CODE(S)
    # Blank economy dimension => all economies.
    key="A." + "+".join(codes) + "."
    params={"startPeriod":start,"format":"sdmx-csv","grouping":"economy"}
    if end is not None: params["endPeriod"]=end
    r=get(f"{SDMX}/data/ADB,{flow}/{key}",params=params)
    return pd.read_csv(io.StringIO(r.text),dtype=str,low_memory=False)

def main():
    cfg=source_settings(SOURCE)
    root=Path(f"adb_fiscal_data_latest_{run_stamp()}")
    data,meta,logs=root/"data",root/"metadata",root/"logs"
    for p in (data,meta,logs): p.mkdir(parents=True,exist_ok=True)

    allmeta=[]
    flows=[]
    for flow in cfg["preferred_flows"]:
        try:
            inds=get_indicators(flow)
            matches=fiscal(inds,cfg["fiscal_keywords"])
            if matches:
                flows.append((flow,matches))
                allmeta.extend(matches)
        except Exception as e:
            (logs/f"{flow}_metadata_error.txt").write_text(str(e),encoding="utf-8")

    # Fallback only if preferred Government/Government Finance flows fail completely.
    if not flows and cfg.get("fallback_discovery"):
        import xml.etree.ElementTree as ET
        r=get(f"{SDMX}/structure/dataflow/all/all/+")
        rootxml=ET.fromstring(r.content)
        ids=sorted({el.attrib.get("id") for el in rootxml.iter()
                    if el.tag.split("}")[-1].lower()=="dataflow" and el.attrib.get("id")})
        for flow in ids:
            try:
                inds=get_indicators(flow)
                matches=fiscal(inds,cfg["fiscal_keywords"])
                if matches:
                    flows.append((flow,matches)); allmeta.extend(matches)
                time.sleep(3.1)
            except Exception: pass

    pd.DataFrame(allmeta).drop_duplicates().to_csv(meta/"discovered_fiscal_indicators.csv",index=False,encoding="utf-8-sig")
    if not flows:
        raise RuntimeError("No ADB fiscal indicators found in GG/GG_GF or fallback dataflows.")

    summary=[]
    for flow,matches in flows:
        labelmap={x["code"]:x["label"] for x in matches}
        codes=[x["code"] for x in matches]
        print(f"  ADB {flow}: {len(codes)} fiscal indicators")
        for part,code_chunk in enumerate(chunks(codes,int(cfg["query_chunk_size"])),1):
            name=f"{flow}_fiscal_part{part:02d}"
            try:
                raw=fetch(flow,code_chunk,cfg["start_year"],cfg.get("end_year"))
                # Always save response shape before validation.
                pd.DataFrame({"column":list(raw.columns)}).to_csv(meta/f"{name}_columns.csv",index=False,encoding="utf-8-sig")
                raw.head(20).to_csv(meta/f"{name}_sample20.csv",index=False,encoding="utf-8-sig")

                ccol=first(raw,COUNTRY_CANDIDATES); ycol=first(raw,YEAR_CANDIDATES); vcol=first(raw,VALUE_CANDIDATES)
                icol=first(raw,INDICATOR_CANDIDATES); ucol=first(raw,UNIT_CANDIDATES)
                raw=filter_years(raw,ycol,SOURCE)
                qc=validate_observations(raw,SOURCE,name,ccol,ycol,vcol)

                raw["_indicator_label"]=raw[icol].map(labelmap).fillna(raw[icol]) if icol else name
                std=standardize(raw,"ADB_KIDB",ccol,ycol,vcol,"_indicator_label",ucol,None)
                stamp=datetime.now().isoformat(timespec="seconds")
                for f in (raw,std):
                    f["SOURCE_DATAFLOW"]=flow; f["DOWNLOAD_TIMESTAMP"]=stamp
                rf=data/f"{name}_raw.csv"; sf=data/f"{name}_standardized.csv"
                raw.to_csv(rf,index=False,encoding="utf-8-sig"); std.to_csv(sf,index=False,encoding="utf-8-sig")
                summary.append({"dataset":name,"flow":flow,**qc,"status":"SUCCESS","file":str(sf)})
                print(f"    SUCCESS {name}: rows={qc['rows']:,}, countries={qc['countries']}, years={qc['actual_min_year']}-{qc['actual_max_year']}")
            except Exception as e:
                print(f"    FAILED {name}: {e}")
                summary.append({"dataset":name,"flow":flow,"rows":0,"status":"FAILED","message":str(e)})
    s=pd.DataFrame(summary)
    s.to_csv(logs/"download_summary_latest.csv",index=False,encoding="utf-8-sig")
    print(f"\nADB output root: {root.resolve()}")
    return s

if __name__=="__main__": main()
