#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""XAUUSD 现货 1m/5m —— Dukascopy tick 源（方案 A'）

数据源：https://<host>/datafeed/XAUUSD/YYYY/MM(0基)/DD/HHh_ticks.bi5
        LZMA(ALONE) 压缩，每条 20 字节：>IIIff = 毫秒偏移, ask, bid, askVol, bidVol
        ask/bid 需除以 SCALE（XAUUSD 实测 1000，已用 2024-01-05 与 OANDA 档逐点核对）

输出：data/{INST}_{gran}_{YYYY-MM}.csv
      列：時間(UTC),開盤,最高,最低,收盤,成交量,來源  （成交量 = 真实 tick 数；來源=dukascopy）
      幂等：同时间戳覆盖，可反复重跑。

用法：
  python3 fetch_duka.py --selftest                       # 自检（比对 2024-01-05 锚点）
  python3 fetch_duka.py --start 2026-12-11 --end 2026-12-22
  python3 fetch_duka.py --days 3                          # 日常增量
"""
import os, sys, csv, lzma, time, struct, argparse, datetime as dt
import urllib.request, urllib.error

HOSTS = ("datafeed.dukascopy.com", "freeserv.dukascopy.com")
UA = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
    "Referer": "https://www.dukascopy.com/",
}
SCALE = {"XAUUSD": 1000.0, "USA500IDXUSD": 1000.0, "USATECHIDXUSD": 1000.0, "XAGUSD": 1000.0}
COLS = ["時間(UTC)", "開盤", "最高", "最低", "收盤", "成交量", "來源"]


def hour_url(host, inst, t):
    return "https://%s/datafeed/%s/%d/%02d/%02d/%02dh_ticks.bi5" % (
        host, inst, t.year, t.month - 1, t.day, t.hour)


def fetch_hour(inst, t, tries=3):
    """返回 tick 列表 [(ms, ask, bid, av, bv)]，空小时返回 []；彻底失败抛异常。"""
    last = None
    for attempt in range(tries):
        host = HOSTS[attempt % len(HOSTS)]
        try:
            req = urllib.request.Request(hour_url(host, inst, t), headers=UA)
            with urllib.request.urlopen(req, timeout=45) as r:
                body = r.read()
            if not body:
                return []
            out = lzma.decompress(body, format=lzma.FORMAT_ALONE)
            if len(out) % 20:
                raise ValueError("bad payload len=%d" % len(out))
            rows = []
            for i in range(0, len(out), 20):
                rows.append(struct.unpack(">IIIff", out[i:i + 20]))
            return rows
        except Exception as e:
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError("fetch %s %s failed: %r" % (inst, t.isoformat(), last))


def build_bars(inst, t, ticks, gran):
    """把 tick 聚成 N 分钟 bar；label = 区间起点（与 OANDA 档同约定）。"""
    sc = SCALE.get(inst, 1000.0)
    base = t
    agg = {}
    for ms, ask, bid, av, bv in ticks:
        if ask <= 0 or bid <= 0:
            continue
        mid = (ask / sc + bid / sc) / 2.0
        ts = base + dt.timedelta(milliseconds=ms)
        k = ts.replace(second=0, microsecond=0)
        if gran > 1:
            k = k.replace(minute=(k.minute // gran) * gran)
        b = agg.get(k)
        if b is None:
            agg[k] = [mid, mid, mid, mid, 1]
        else:
            if mid > b[1]:
                b[1] = mid
            if mid < b[2]:
                b[2] = mid
            b[3] = mid
            b[4] += 1
    return agg


def merge_csv(path, rows):
    """rows: {datetime: [o,h,l,c,ticks]}，与已有档按时间戳 upsert。"""
    old = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                old[r[COLS[0]]] = r
    added = 0
    for k, v in rows.items():
        key = k.strftime("%Y-%m-%d %H:%M:%S")
        if key not in old:
            added += 1
        old[key] = {COLS[0]: key,
                    COLS[1]: "%.3f" % v[0], COLS[2]: "%.3f" % v[1],
                    COLS[3]: "%.3f" % v[2], COLS[4]: "%.3f" % v[3],
                    COLS[5]: str(v[4]), COLS[6]: "dukascopy"}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        for key in sorted(old):
            w.writerow(old[key])
    return len(old), added


def hour_range(start, end):
    t = start
    while t <= end:
        yield t
        t += dt.timedelta(hours=1)


def run(inst, start, end, grans, outdir, quiet=False):
    """每个小时只下载一次，同时聚合出所有粒度。"""
    total = {g: {} for g in grans}          # gran -> {"YYYY-MM": {ts: bar}}
    hours = [h for h in hour_range(start, end) if h.hour != 22]   # 22:00-22:59 UTC 全市场休市
    ok = fail = 0
    for i, h in enumerate(hours, 1):
        try:
            ticks = fetch_hour(inst, h)
            ok += 1
        except Exception as e:
            fail += 1
            print("  ! %s %s" % (h.strftime("%Y-%m-%d %H"), e))
            continue
        if not ticks:
            continue
        for gran in grans:
            bars = build_bars(inst, h, ticks, gran)
            for k, v in bars.items():
                total[gran].setdefault(k.strftime("%Y-%m"), {})[k] = v
        if not quiet and i % 24 == 0:
            print("  ... %s 已处理 %d/%d 小时（失败 %d）" % (h.strftime("%Y-%m-%d %H"), i, len(hours), fail))
    print("小时下载：成功 %d / 失败 %d / 总 %d" % (ok, fail, len(hours)))
    for gran in grans:
        for ym, rows in sorted(total[gran].items()):
            path = os.path.join(outdir, "%s_%dm_%s.csv" % (inst, gran, ym))
            n, added = merge_csv(path, rows)
            print("[%s %dm] %s  行数 %d（新增 %d）" % (inst, gran, path, n, added))


def selftest():
    """2024-01-05 14:00 与 14:59 的收盘，须等于 OANDA 档的 2042.140 / 2046.925。"""
    t = dt.datetime(2024, 1, 5, 14)
    ticks = fetch_hour("XAUUSD", t)
    bars = build_bars("XAUUSD", t, ticks, 1)
    ks = sorted(bars)
    got = (bars[ks[0]][3], bars[ks[-1]][3])
    want = (2042.140, 2046.925)
    print("ticks=%d  bars=%d  首=%s 收=%.3f  末=%s 收=%.3f"
          % (len(ticks), len(ks), ks[0].strftime("%H:%M"), got[0], ks[-1].strftime("%H:%M"), got[1]))
    ok = abs(got[0] - want[0]) < 0.002 and abs(got[1] - want[1]) < 0.002
    print("自检 %s（期望 %.3f / %.3f）" % ("通过 ✅" if ok else "不通过 ❌", want[0], want[1]))
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inst", default="XAUUSD")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--days", type=int, default=0)
    ap.add_argument("--grans", default="1,5")
    ap.add_argument("--out", default="data")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()

    if a.selftest:
        sys.exit(selftest())

    if a.days:
        end = dt.datetime.utcnow().replace(minute=0, second=0, microsecond=0)
        start = end - dt.timedelta(days=a.days)
    elif a.start and a.end:
        start = dt.datetime.strptime(a.start, "%Y-%m-%d")
        end = dt.datetime.strptime(a.end, "%Y-%m-%d") + dt.timedelta(hours=23)
    else:
        ap.error("需要 --selftest / --days N / --start + --end")

    grans = [int(x) for x in a.grans.split(",")]
    print("抓取 %s  %s → %s UTC  grans=%s" % (a.inst, start, end, grans))
    run(a.inst, start, end, grans, a.out)


if __name__ == "__main__":
    main()
