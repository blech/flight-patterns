# /// script
# requires-python = ">=3.11"
# dependencies = ["openpyxl"]
# ///
"""Build ref/neasia-airports.csv, the airport ranking for the neasia region (Japan and South Korea).

Usage:
    uv run scripts/neasia_airports.py data/002016479.xlsx "data/공항별 통계_20261211.xlsx"

Japan: MLIT's 空港管理状況調書 ranking workbook (002016479.xlsx), calendar-year sheets 〇旅客（暦年） (passengers,
boarding + alighting) and 〇貨物（暦年） (cargo tonnes), 2025 (令和7年).
South Korea: Korea Airports Corporation's 공항별 통계 export (airportal.go.kr), one month for every airport,
passengers (arrivals + departures) and cargo tonnes. A month is annualised x12 so the two rank together; the
Korean file's airport names may be Korean or machine-translated English, and both are recognised.

The CSV: code, country, name, passengers, cargo_t, source (one row per airport, busiest first). airports.py reads it
for major_airports("neasia").
"""
from __future__ import annotations

import csv
import re
import sys
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "ref" / "neasia-airports.csv"

# MLIT names -> IATA. Heliports (…H) and fields without an IATA code (調布, 新島, 神津島, 岡南) are left out.
JAPAN = {
    "東京国際": "HND", "成田国際": "NRT", "関西国際": "KIX", "福岡": "FUK", "新千歳": "CTS", "那覇": "OKA",
    "大阪国際": "ITM", "中部国際": "NGO", "鹿児島": "KOJ", "神戸": "UKB", "仙台": "SDJ", "熊本": "KMJ",
    "宮崎": "KMI", "松山": "MYJ", "長崎": "NGS", "広島": "HIJ", "石垣": "ISG", "高松": "TAK", "宮古": "MMY",
    "函館": "HKD", "大分": "OIT", "高知": "KCZ", "小松": "KMQ", "岡山": "OKJ", "青森": "AOJ", "秋田": "AXT",
    "北九州": "KKJ", "旭川": "AKJ", "新潟": "KIJ", "出雲": "IZO", "徳島": "TKS", "名古屋": "NKM",
    "山口宇部": "UBJ", "奄美": "ASJ", "女満別": "MMB", "百里": "IBR", "釧路": "KUH", "美保": "YGJ",
    "静岡": "FSZ", "帯広": "OBO", "佐賀": "HSG", "札幌": "OKD", "岩国": "IWK", "花巻": "HNA", "下地島": "SHI",
    "鳥取": "TTJ", "富山": "TOY", "三沢": "MSJ", "庄内": "SYO", "山形": "GAJ", "福島": "FKS", "松本": "MMJ",
    "南紀白浜": "SHM", "対馬": "TSJ", "中標津": "SHB", "久米島": "UEO", "八丈島": "HAC", "屋久島": "KUM",
    "大館能代": "ONJ", "徳之島": "TKN", "稚内": "WKJ", "福江": "FUJ", "石見": "IWJ", "能登": "NTQ",
    "与那国": "OGN", "種子島": "TNE", "沖永良部": "OKE", "与論": "RNJ", "喜界": "KKX", "隠岐": "OKI",
    "紋別": "MBE", "利尻": "RIS", "多良間": "TRA", "但馬": "TJH", "南大東": "MMD", "天草": "AXJ", "壱岐": "IKI",
    "三宅島": "MYE", "大島": "OIM", "北大東": "KTD", "奥尻": "OIR", "波照間": "HTR", "粟国": "AGJ",
    "伊江島": "IEJ", "慶良間": "KJP", "福井": "FKJ",
}
# KAC names, Korean and as a browser's translation renders them (제주 "chief mourner", 청주 "rice wine", 여수
# "complement", 원주 "circumference").
KOREA = {
    "김포": "GMP", "gimpo": "GMP", "김해": "PUS", "gimhae": "PUS", "제주": "CJU", "chief mourner": "CJU", "jeju": "CJU",
    "청주": "CJJ", "rice wine": "CJJ", "cheongju": "CJJ", "대구": "TAE", "daegu": "TAE", "양양": "YNY",
    "yangyang": "YNY", "광주": "KWJ", "gwangju": "KWJ", "울산": "USN", "ulsan": "USN", "여수": "RSU",
    "complement": "RSU", "yeosu": "RSU", "포항경주": "KPO", "pohang gyeongju": "KPO", "포항": "KPO", "사천": "HIN",
    "sacheon": "HIN", "군산": "KUV", "gunsan": "KUV", "원주": "WJU", "circumference": "WJU", "wonju": "WJU",
    "인천": "ICN", "incheon": "ICN", "무안": "MWX", "muan": "MWX",
}
KOREA_NAME = {"GMP": "Gimpo", "PUS": "Gimhae", "CJU": "Jeju", "CJJ": "Cheongju", "TAE": "Daegu", "YNY": "Yangyang",
              "KWJ": "Gwangju", "USN": "Ulsan", "RSU": "Yeosu", "KPO": "Pohang Gyeongju", "HIN": "Sacheon",
              "KUV": "Gunsan", "WJU": "Wonju", "ICN": "Incheon", "MWX": "Muan"}


def num(v) -> float:
    if isinstance(v, (int, float)):
        return float(v)
    return float(str(v).replace(",", "")) if v not in (None, "") else 0.0


def japan_sheet(ws) -> dict[str, float]:
    """The first (international + domestic) ranking of an MLIT sheet: column B rank, C airport, D annual."""
    out = {}
    for row in ws.iter_rows(values_only=True):
        if len(row) > 3 and isinstance(row[1], int) and row[2]:
            out[str(row[2]).strip()] = num(row[3])
    return out


def japan(path: Path) -> list[dict]:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    pax_sheet = next(n for n in wb.sheetnames if "旅客" in n and "暦年" in n)
    cargo_sheet = next(n for n in wb.sheetnames if "貨物" in n and "暦年" in n)
    year = re.search(r"令和\s*(\S+)\s*年", str(next(wb[pax_sheet].iter_rows(values_only=True))[0]).replace("　", " "))
    pax, cargo = japan_sheet(wb[pax_sheet]), japan_sheet(wb[cargo_sheet])
    source = f"MLIT {path.name} {pax_sheet.strip('〇')} (令和{year.group(1) if year else '?'}年)"
    rows, skipped = [], []
    for name, p in pax.items():
        code = JAPAN.get(name)
        if code is None:
            skipped.append(name)
            continue
        rows.append(dict(code=code, country="JP", name=name, passengers=round(p), cargo_t=round(cargo.get(name, 0.0)),
                         source=source))
    if skipped:
        print(f"japan: no IATA code for {', '.join(skipped)}; left out", file=sys.stderr)
    return rows


def korea(path: Path) -> list[dict]:
    """KAC export: a header row starting 공항명, then airport, movements arr/dep/total, passengers arr/dep/total,
    cargo arr/dep/total. Annualised from the search period's month count."""
    ws = openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets[0]
    rows, months, started, skipped = [], 1, False, []
    for row in ws.iter_rows(values_only=True):
        first = str(row[0] or "").strip()
        if first in ("검색 기간", "Search period") and row[1]:
            # "November 2026~November 2026" or "2026년 11월~2026년 11월": count months between the ends
            ends = [re.findall(r"\d+", s) for s in str(row[1]).split("~")]
            names = re.findall(r"[A-Za-z]+", str(row[1]))
            if all(len(e) == 2 for e in ends):
                y0, m0 = int(ends[0][0]), int(ends[0][1])
                y1, m1 = int(ends[1][0]), int(ends[1][1])
                months = (y1 - y0) * 12 + m1 - m0 + 1
            elif len(names) == 2 and all(len(e) == 1 for e in ends):
                mo = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
                      "october", "november", "december"]
                m0, m1 = (mo.index(n.lower()) + 1 for n in names)
                months = (int(ends[1][0]) - int(ends[0][0])) * 12 + m1 - m0 + 1
            period = str(row[1])
        if first == "공항명":
            started = True
            continue
        if not started or not first or first.lower() in ("total", "합계", "계"):
            continue
        code = KOREA.get(first.lower()) or KOREA.get(first)
        if code is None:
            if any(row[1:4]):
                skipped.append(first)
            continue
        pax, cargo = num(row[6]), num(row[9])
        rows.append(dict(code=code, country="KR", name=KOREA_NAME[code], passengers=round(pax * 12 / months),
                         cargo_t=round(cargo * 12 / months),
                         source=f"KAC {path.name} {period} x{12 / months:g}"))
    if skipped:
        print(f"korea: unknown airports {', '.join(skipped)}; left out", file=sys.stderr)
    return rows


def main(argv=None) -> None:
    args = [Path(a) for a in (argv if argv is not None else sys.argv[1:])]
    if len(args) != 2:
        sys.exit(__doc__)
    jp, kr = args
    rows = japan(jp) + korea(kr)
    rows = [r for r in rows if r["passengers"] > 0]
    rows.sort(key=lambda r: (-r["passengers"], r["code"]))
    OUT.parent.mkdir(exist_ok=True)
    with OUT.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, ["code", "country", "name", "passengers", "cargo_t", "source"])
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} airports ({sum(r['country'] == 'JP' for r in rows)} JP, "
          f"{sum(r['country'] == 'KR' for r in rows)} KR) -> {OUT}", file=sys.stderr)


if __name__ == "__main__":
    main()
