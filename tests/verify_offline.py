#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""離線自檢：用假造的 Yahoo JSON 驗證解析、分月、補缺口、冪等、range 選擇。

不需要網路，可在 CI 或本地直接跑：
    python tests/verify_offline.py
"""
import datetime as dt
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fetch_xau_yahoo as fx  # noqa: E402

UTC = dt.timezone.utc
RANGE_DAYS = {"1d": 1, "5d": 5, "7d": 7, "1mo": 30, "3mo": 90, "6mo": 180}
CALLS = []


def fake_chart(symbol, interval, rng):
    """回傳涵蓋 rng 天數的假 bar（每 5 分鐘一根），週末不產生 bar。"""
    CALLS.append((symbol, interval, rng))
    days = RANGE_DAYS.get(rng, 7)
    end = dt.datetime(2026, 12, 16, 3, 0, tzinfo=UTC)
    start = end - dt.timedelta(days=days)
    ts, o, h, l, c, v = [], [], [], [], [], []
    t = int(start.timestamp())
    while t <= int(end.timestamp()):
        wd = dt.datetime.fromtimestamp(t, UTC).weekday()
        if wd < 5:
            base = 3700 + (t % 3600) / 60.0
            ts.append(t)
            o.append(base); h.append(base + 0.6)
            l.append(base - 0.5); c.append(base + 0.2)
            v.append(100 + (t % 50))
        t += 300
    # 佔位 bar（close=null）必須被丟棄
    ts.append(ts[-1] + 300)
    o.append(3800.0); h.append(3801.0); l.append(3799.0); c.append(None); v.append(0)
    return {"chart": {"result": [{
        "meta": {"symbol": symbol, "currency": "USD", "dataGranularity": interval,
                 "exchangeTimezoneName": "America/New_York"},
        "timestamp": ts,
        "indicators": {"quote": [{"open": o, "high": h, "low": l,
                                  "close": c, "volume": v}]},
    }], "error": None}}


def main():
    tmp = Path(tempfile.mkdtemp(prefix="xau_verify_"))
    fx.fetch_chart = fake_chart  # 攔截網路

    # 1) range 映射
    assert fx.pick_range("1m", 1) == "1d"
    assert fx.pick_range("1m", 3) == "5d"
    assert fx.pick_range("1m", 30) == "7d", "1m 必須夾在 7 天"
    assert fx.pick_range("5m", 3) == "5d"
    assert fx.pick_range("5m", 30) == "1mo"
    assert fx.pick_range("5m", 99) == "1mo", "5m 必須夾在 1 個月"
    print("range 映射 OK")

    # 2) 跨月 + 補缺口（用 1mo 覆蓋 11 月中到 12 月中，含 12-14、12-15 缺口日）
    fx.run("GC=F", ["1m"], days=3, outdir=tmp, xlsx=False, rng_override="1mo")
    nov = tmp / "GC_1m_2026-11.csv"
    dec = tmp / "GC_1m_2026-12.csv"
    assert nov.exists() and dec.exists(), "應同時產生 11 月與 12 月分檔"
    nov_rows, dec_rows = fx.read_month(nov), fx.read_month(dec)
    assert nov_rows and dec_rows, "月檔不可為空"
    print("11 月 %d 行、12 月 %d 行" % (len(nov_rows), len(dec_rows)))

    for day in ("2026-12-14", "2026-12-15"):
        hits = [k for k in dec_rows if k.startswith(day)]
        assert hits, "缺 %s 的資料" % day
        print("%s 有 %d 根" % (day, len(hits)))

    # 3) null bar 過濾、時間升序、無重複
    assert not any(r["收盤"] in ("", None) for r in dec_rows.values()), "null bar 沒被過濾"
    keys = sorted(dec_rows)
    assert keys == list(dict.fromkeys(keys)), "月份內有重複鍵"
    assert keys[0].startswith("2026-12-01"), "12 月檔首根不在 12 月"

    # 4) 冪等：同參數再跑一次，行數不變
    n_before = len(fx.read_month(dec))
    fx.run("GC=F", ["1m"], days=3, outdir=tmp, xlsx=False, rng_override="1mo")
    n_after = len(fx.read_month(dec))
    assert n_before == n_after, "重複執行產生了新行（%d -> %d）" % (n_before, n_after)
    print("冪等 OK（%d 行不變）" % n_after)

    # 5) 不同品種落在自己的檔名，不污染 GC
    fx.run("XAUUSD=X", ["5m"], days=3, outdir=tmp, xlsx=False, rng_override=None)
    assert any(p.name.startswith("XAUUSD_5m_") for p in tmp.glob("*.csv")), "XAUUSD 檔名不對"
    assert not any(p.name.startswith("XAUUSD_1m_") for p in tmp.glob("*.csv")), "粒度混檔"
    print("品種/粒度檔名 OK")

    # 6) 檔頭欄位與編碼
    first = dec.read_text(encoding="utf-8-sig").splitlines()[0]
    assert first == ",".join(fx.COLS), "欄位不符：%s" % first
    print("欄位 OK：", first)

    fx.print_stats(tmp)
    shutil.rmtree(tmp, ignore_errors=True)
    print("\n全部通過 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
