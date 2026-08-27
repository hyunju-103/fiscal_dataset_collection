
from __future__ import annotations
from pathlib import Path
from urllib.parse import urljoin
import re
import html
import pandas as pd
from common import get, source_settings, run_stamp

SOURCE = "CIAT"
HREF_RE = re.compile(r"href\s*=\s*[\"']([^\"']+)[\"']", re.I)
TAG_RE = re.compile(r"<[^>]+>")


def page_text_and_links(url):
    r = get(url)
    body = r.text
    text = html.unescape(TAG_RE.sub(" ", body))
    links = []
    for href in HREF_RE.findall(body):
        links.append(urljoin(url, html.unescape(href)))
    return text, sorted(set(links))


def main():
    cfg = source_settings(SOURCE)
    root = Path(f"ciat_source_exploration_{run_stamp()}")
    root.mkdir(parents=True, exist_ok=True)

    urls = cfg.get('source_pages') or []
    page_rows = []
    candidate_rows = []

    for url in urls:
        try:
            text, links = page_text_and_links(url)
            page_rows.append({
                "url": url,
                "reachable": True,
                "fiscal_terms": bool(re.search(
                    r"tax|revenue|fiscal|government finance|public finance|TOFE|debt|"
                    r"finances publiques|secteur public",
                    text,
                    re.I,
                )),
            })
            for link in links:
                if re.search(
                    r"\.(csv|xlsx?|xls|zip)(\?|$)|download|export|telecharg|data",
                    link,
                    re.I,
                ):
                    candidate_rows.append({"page":url, "href":link})

        except Exception as e:
            page_rows.append({
                "url":url,
                "reachable":False,
                "error":str(e),
            })

    pd.DataFrame(page_rows).to_csv(
        root/"portal_check.csv",
        index=False,
        encoding="utf-8-sig",
    )

    pd.DataFrame(candidate_rows).drop_duplicates().to_csv(
        root/"candidate_download_links.csv",
        index=False,
        encoding="utf-8-sig",
    )

    s = pd.DataFrame([{
        "dataset": "CIATData / joint tax-revenue databases",
        "status": "PARTIAL_NO_PUBLIC_API",
        "message": "Official tax/revenue sources explored; candidate public download links saved.",
    }])
    s.to_csv(
        root/"source_assessment.csv",
        index=False,
        encoding="utf-8-sig",
    )

    print(f"  {SOURCE} assessment: PARTIAL_NO_PUBLIC_API")
    return s


if __name__ == "__main__":
    main()
