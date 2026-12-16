#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""XAU（Yahoo Finance）1m / 5m 採集器 —— 按月分檔，可補歷史缺口。

設計要點
--------
1. 只用標準庫（csv/json/urllib），不需要 pandas；輸出 Excel 時才要 openpyxl。
2. Yahoo 產品限制（2026-12 實測）：
   - `XAUUSD=X` 現貨代碼已 404，改抓 **GC=F（COMEX 期金）**；
   - `interval=1m` 只接受 `range=` 參數（帶 period1/period2 會回 422），且回看上限約 7 天；
   - `interval=5m` 用 `range=1mo` 實測可回 30 天（6,955 根）。
   故一律用 `range=` 取數，不做 period 分頁。
3. 落地檔按「品種_粒度_YYYY-MM.csv」分月存放，單檔不會無限膨脹。
4. 同一時間戳以「後抓到的為準」upsert，重複執行不產生重複行（冪等）。
5. 每行寫「來源」欄（Yahoo 代碼），避免與 OANDA 現貨檔混淆。

時間一律 UTC，格式 YYYY-MM-DD HH:MM:SS。
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

HOSTS = (
    "https://query1.finance.yahoo.com",
    "https://query2.finance.yahoo.com",
)
HEADERS = {
    # Yahoo 對空 UA / 非瀏覽器 UA 會回 429 或空 body
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"),
    "Accept": "application/json,text/plain,*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://finance.yahoo.com/",
}
COLS = ["時間(UTC)", "開盤", "最高", "最低", "收盤", "成交量", "來源"]

# 實測可用的 range 檔位；1m 上限 7 天、5m 上限約 1 個月
RANGE_STEPS = [
    (1, "1d"), (5, "5d"), (7, "7d"), (30, "1mo"),
    (90, "3mo"), (180, "6mo"), (365, "1y"), (730, "2y"),
]
CAP_DAYS = {"1m": 7, "5m": 30}
API_INTERVAL = {"1m": "1m", "5m": "5m"}


def _log(msg: str) -> None:
    print(msg, flush=True)


def inst_name(symbol: str) -> str:
    """GC=F / XAUUSD=X 之類代碼轉成乾淨檔名（GC / XAUUSD）。"""
    s = symbol.strip()
    for suffix in ("=X", "=F", "=x", "=f"):
        if s.endswith(suffix):
            return s[:-2]
    return s.replace("^", "")


def pick_range(interval: str, days: int) -> str:
    """把「往回幾天」映射成 Yahoo 的 range 檔位，超過該粒度上限就夾住。"""
    want = min(max(1, int(days)), CAP_DAYS.get(interval, 30))
    for limit, rng in RANGE_STEPS:
        if want <= limit:
            return rng
    return RANGE_STEPS[-1][1]


def _http_json(url: str, retries: int = 4, timeout: int = 45) -> dict:
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", "replace")
            if not body.strip():
                raise RuntimeError("empty body")
            return json.loads(body)
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            code = getattr(exc, "code", None)
            if code == 404:
                raise
            if code == 422:
                raise RuntimeError("參數被 Yahoo 拒絕（422）：%s" % url)
            wait = 3 * (attempt + 1)
            _log("  ! %s（第 %d 次），%ds 後重試" % (exc, attempt + 1, wait))
            time.sleep(wait)
    raise RuntimeError("Yahoo 請求連續失敗：%r" % (last_err,))


def fetch_chart(symbol: str, interval: str, rng: str) -> dict:
    qs = urllib.parse.urlencode({
        "interval": API_INTERVAL.get(interval, interval),
        "range": rng,
        "includePrePost": "false",
        "events": "div,splits",
        "lang": "en-US",
        "region": "US",
    })
    path = "/v8/finance/chart/%s?%s" % (urllib.parse.quote(symbol, safe=""), qs)
    err = None
    for host in HOSTS:
        try:
            return _http_json(host + path)
        except Exception as exc:  # noqa: BLE001
            err = exc
            _log("  ! %s 失敗：%s" % (host, exc))
    raise RuntimeError("兩個 host 都失敗：%r" % (err,))


def parse_chart(payload: dict, symbol: str, interval: str) -> list[dict]:
    """chart JSON → 列；丟掉 close/ohlc 為 null 的佔位 bar。"""
    chart = payload.get("chart") or {}
    if chart.get("error"):
        raise RuntimeError("Yahoo 回錯誤：%s" % chart["error"])
    result = chart.get("result") or []
    if not result:
        raise RuntimeError("Yahoo 回空結果（代碼可能不存在或無權限）")
    r0 = result[0]
    ts = r0.get("timestamp") or []
    quote = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
    opens, highs = quote.get("open") or [], quote.get("high") or []
    lows, closes = quote.get("low") or [], quote.get("close") or []
    vols = quote.get("volume") or []

    def _at(seq, i):
        return seq[i] if i < len(seq) else None

    rows = []
    for i, t in enumerate(ts):
        o, h, l, c = _at(opens, i), _at(highs, i), _at(lows, i), _at(closes, i)
        if None in (t, o, h, l, c):
            continue
        rows.append({
            "ts": int(t),
            "o": float(o), "h": float(h), "l": float(l), "c": float(c),
            "v": _at(vols, i),
            "src": symbol,
        })
    rows.sort(key=lambda r: r["ts"])
    return rows


def month_key(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m")


def ts_text(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def read_month(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    out = {}
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        for rec in csv.DictReader(fh):
            key = (rec.get("時間(UTC)") or "").strip()
            if key:
                out[key] = rec
    return out


def write_month(path: Path, rows: dict[str, dict], xlsx: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = [rows[k] for k in sorted(rows)]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=COLS)
        wr.writeheader()
        for r in ordered:
            wr.writerow({
                "時間(UTC)": r["時間(UTC)"],
                "開盤": r["開盤"], "最高": r["最高"], "最低": r["最低"],
                "收盤": r["收盤"], "成交量": r.get("成交量", ""),
                "來源": r.get("來源", ""),
            })
    if xlsx:
        try:
            from openpyxl import Workbook
        except ImportError:
            _log("  ! 未安裝 openpyxl，跳過 xlsx（pip install openpyxl）")
            return
        wb = Workbook(write_only=True)
        ws = wb.create_sheet("bars")
        ws.append(COLS)
        for r in ordered:
            ws.append([r["時間(UTC)"], float(r["開盤"]), float(r["最高"]),
                       float(r["最低"]), float(r["收盤"]),
                       r.get("成交量", ""), r.get("來源", "")])
        wb.save(str(path.with_suffix(".xlsx")))


def upsert(outdir: Path, symbol: str, interval: str, bars: list[dict], xlsx: bool) -> None:
    """依月份 upsert 到月檔。"""
    groups: dict[str, list[dict]] = {}
    for b in bars:
        groups.setdefault(month_key(b["ts"]), []).append(b)

    prefix = "%s_%s" % (inst_name(symbol), interval)
    for mk, chunk in sorted(groups.items()):
        path = outdir / ("%s_%s.csv" % (prefix, mk))
        cur = read_month(path)
        before = len(cur)
        for b in chunk:
            key = ts_text(b["ts"])
            cur[key] = {
                "時間(UTC)": key,
                "開盤": b["o"], "最高": b["h"], "最低": b["l"], "收盤": b["c"],
                "成交量": "" if b["v"] is None else int(b["v"]),
                "來源": b["src"],
            }
        write_month(path, cur, xlsx=xlsx)
        _log("  %s: %d -> %d 行（本塊 %d 根）" % (path.name, before, len(cur), len(chunk)))


def run(symbol: str, intervals: list[str], days: int, outdir: Path,
        xlsx: bool, rng_override: str | None = None) -> int:
    total = 0
    for interval in intervals:
        if interval not in API_INTERVAL:
            _log("! 不支援的粒度 %s，跳過" % interval)
            continue
        cap = CAP_DAYS[interval]
        if days > cap:
            _log("  i %s 回看上限 %d 天（Yahoo 限制），本次只取 %d 天，靠每日累積補齊"
                 % (interval, cap, cap))
        rng = rng_override or pick_range(interval, days)
        _log("[%s] %s：range=%s" % (symbol, interval, rng))
        payload = fetch_chart(symbol, interval, rng)
        bars = parse_chart(payload, symbol, interval)
        if not bars:
            _log("  ! %s 沒有資料（代碼錯誤或休市）" % interval)
            continue
        _log("  取得 %d 根 ｜ %s → %s UTC"
             % (len(bars), ts_text(bars[0]["ts"]), ts_text(bars[-1]["ts"])))
        upsert(outdir, symbol, interval, bars, xlsx)
        total += len(bars)
    return total


def print_stats(outdir: Path) -> None:
    _log("\n== 本地月檔 ==")
    files = sorted(outdir.glob("*.csv"))
    if not files:
        _log("  （尚無檔案）")
        return
    for p in files:
        rows = read_month(p)
        last = max(rows) if rows else "-"
        _log("  %-30s %8s 行   末根 %s" % (p.name, format(len(rows), ","), last))
    _log("  合計 %d 個月檔" % len(files))


def probe(symbol: str, interval: str) -> int:
    payload = fetch_chart(symbol, interval, "5d")
    result = (payload.get("chart") or {}).get("result") or []
    if not result:
        _log("探測失敗：%s" % ((payload.get("chart") or {}).get("error")))
        return 2
    meta = result[0].get("meta") or {}
    bars = parse_chart(payload, symbol, interval)
    _log("代碼 %s ｜ 幣別 %s ｜ 交易所時區 %s ｜ 粒度 %s ｜ %d 根"
         % (meta.get("symbol"), meta.get("currency"),
            meta.get("exchangeTimezoneName"), meta.get("dataGranularity"), len(bars)))
    for b in bars[-3:]:
        _log("  %s  O=%.2f H=%.2f L=%.2f C=%.2f V=%s"
             % (ts_text(b["ts"]), b["o"], b["h"], b["l"], b["c"], b["v"]))
    return 0 if bars else 3


def main() -> int:
    ap = argparse.ArgumentParser(description="XAU Yahoo 1m/5m 採集（按月分檔）")
    ap.add_argument("--symbol", default=os.environ.get("SYMBOL", "GC=F"),
                    help="Yahoo 代碼，預設 GC=F（COMEX 期金）；現貨 XAUUSD=X 已失效")
    ap.add_argument("--intervals", default=os.environ.get("INTERVALS", "1m,5m"))
    ap.add_argument("--days", type=int, default=int(os.environ.get("DAYS", "3")),
                    help="往回抓幾天（預設 3，覆蓋週末；1m 最多 7、5m 最多 30）")
    ap.add_argument("--range", dest="rng", default=os.environ.get("RANGE") or None,
                    help="直接指定 range（1d/5d/7d/1mo…），優先於 --days")
    ap.add_argument("--outdir", default=os.environ.get("OUTDIR", "data"))
    ap.add_argument("--xlsx", action="store_true", default=os.environ.get("XLSX", "") == "1",
                    help="同時輸出 .xlsx（需要 openpyxl）")
    ap.add_argument("--stats-only", action="store_true", help="只印月檔統計")
    ap.add_argument("--probe", action="store_true", help="只探測代碼/連通性，不落地")
    args = ap.parse_args()

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    if args.probe:
        return probe(args.symbol, args.intervals.split(",")[0])
    if args.stats_only:
        print_stats(outdir)
        return 0

    intervals = [s.strip() for s in args.intervals.split(",") if s.strip()]
    n = run(args.symbol, intervals, args.days, outdir, args.xlsx, args.rng)
    _log("\n本次共取得 %d 根" % n)
    print_stats(outdir)
    return 0 if n > 0 else 2


if __name__ == "__main__":
    sys.exit(main())
