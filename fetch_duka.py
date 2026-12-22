#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""XAUUSD 现货 1m/5m —— Dukascopy tick 源（方案 A'）

数据源：https://<host>/datafeed/XAUUSD/YYYY/MM(0基)/DD/HHh_ticks.bi5
        LZMA(ALONE) 压缩，每条 20 字节：>IIIff = 毫秒偏移, ask, bid, askVol, bidVol
        ask/bid 除以 SCALE（XAUUSD=1000；已与 OANDA 档逐点核对 2042.140 / 2046.925 完全一致）

输出：data/{INST}_{gran}_{YYYY-MM}.csv，列：時間(UTC),開盤,最高,最低,收盤,成交量,來源
      幂等：同时间戳覆盖，可反复重跑。

提速与续传：
  --workers N   并发抓取的小时数（默认 8）
  --ledger      已抓小时记账文件（默认 data/.duka_done.txt），重跑只补缺失的小时

用法：
  python3 -u fetch_duka.py --selftest
  python3 -u fetch_duka.py --start 2026-12-11 --end 2026-12-22 --workers 8
  python3 -u fetch_duka.py --days 4
"""
import os, sys, csv, lzma, time, struct, argparse, datetime as dt
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

HOSTS = ("freeserv.dukascopy.com", "datafeed.dukascopy.com")
UA = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
    "Referer": "https://www.dukascopy.com/",
    "Accept": "*/*",
}
SCALE = {"XAUUSD": 1000.0, "USA500IDXUSD": 1000.0, "USATECHIDXUSD": 1000.0, "XAGUSD": 1000.0}
COLS = ["時間(UTC)", "開盤", "最高", "最低", "收盤", "成交量", "來源"]


def log(*a):
    print(*a, flush=True)


def hour_url(host, inst, t):
    return "https://%s/datafeed/%s/%d/%02d/%02d/%02dh_ticks.bi5" % (
        host, inst, t.year, t.month - 1, t.day, t.hour)


def fetch_hour(inst, t, tries=4, timeout=20):
    """返回 tick 列表 [(ms, ask, bid, av, bv)]；空小时返回 []；彻底失败抛异常。"""
    last = None
    for attempt in range(tries):
        host = HOSTS[attempt % len(HOSTS)]
        try:
            req = urllib.request.Request(hour_url(host, inst, t), headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
            if not body:
                return []
            out = lzma.decompress(body, format=lzma.FORMAT_ALONE)
            if len(out) % 20:
                raise ValueError("bad payload len=%d" % len(out))
            return [struct.unpack(">IIIff", out[i:i + 20]) for i in range(0, len(out), 20)]
        except Exception as e:
            last = e
            time.sleep(0.8 + 0.9 * attempt)
    raise RuntimeError("fetch %s %s failed: %r" % (inst, t.strftime("%Y-%m-%d %H"), last))


def build_bars(inst, t, ticks, gran):
    """tick → N 分钟 bar；label = 区间起点（与 OANDA 档同约定）。"""
    sc = SCALE.get(inst, 1000.0)
    agg = {}
    for ms, ask, bid, av, bv in ticks:
        if ask <= 0 or bid <= 0:
            continue
        mid = (ask / sc + bid / sc) / 2.0
        k = (t + dt.timedelta(milliseconds=ms)).replace(second=0, microsecond=0)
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
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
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


def load_ledger(path):
    if not path or not os.path.exists(path):
        return set()
    with open(path, "r", encoding="utf-8") as f:
        return {ln.strip() for ln in f if ln.strip()}


def save_ledger(path, done):
    if not path:
        return
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(sorted(done)) + ("\n" if done else ""))


def run(inst, start, end, grans, outdir, workers=8, ledger=None):
    hours = [h for h in hour_range(start, end) if h.hour != 22]   # 22:00-22:59 UTC 全市场休市
    done = load_ledger(ledger)
    todo = [h for h in hours if h.strftime("%Y%m%d%H") not in done]
    log("区间 %s → %s UTC｜小时 %d 个，已完成 %d，待抓 %d｜并发 %d"
        % (start.strftime("%Y-%m-%d %H"), end.strftime("%Y-%m-%d %H"),
           len(hours), len(hours) - len(todo), len(todo), workers))

    total = {g: {} for g in grans}
    ok = empty = fail = 0
    t0 = time.time()
    if todo:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            futs = {ex.submit(fetch_hour, inst, h): h for h in todo}
            for i, fu in enumerate(as_completed(futs), 1):
                h = futs[fu]
                try:
                    ticks = fu.result()
                except Exception as e:
                    fail += 1
                    log("  ! %s %s" % (h.strftime("%Y-%m-%d %H"), e))
                    continue
                if not ticks:
                    empty += 1
                    done.add(h.strftime("%Y%m%d%H"))
                    continue
                for g in grans:
                    for k, v in build_bars(inst, h, ticks, g).items():
                        total[g].setdefault(k.strftime("%Y-%m"), {})[k] = v
                ok += 1
                done.add(h.strftime("%Y%m%d%H"))
                if i % 20 == 0 or i == len(todo):
                    el = time.time() - t0
                    log("  %d/%d｜成功 %d 空 %d 失败 %d｜%.0fs｜约剩 %.0fs"
                        % (i, len(todo), ok, empty, fail, el, el / max(i, 1) * (len(todo) - i)))
            save_ledger(ledger, done)

    for g in grans:
        for ym, rows in sorted(total[g].items()):
            path = os.path.join(outdir, "%s_%dm_%s.csv" % (inst, g, ym))
            n, added = merge_csv(path, rows)
            log("[%s %dm] %s  行数 %d（新增 %d）" % (inst, g, path, n, added))
    log("完成：成功 %d / 空 %d / 失败 %d，用时 %.0fs" % (ok, empty, fail, time.time() - t0))
    return fail


def selftest():
    t = dt.datetime(2024, 1, 5, 14)
    ticks = fetch_hour("XAUUSD", t)
    bars = build_bars("XAUUSD", t, ticks, 1)
    ks = sorted(bars)
    got = (bars[ks[0]][3], bars[ks[-1]][3])
    want = (2042.140, 2046.925)
    log("ticks=%d bars=%d 首 %s 收=%.3f 末 %s 收=%.3f"
        % (len(ticks), len(ks), ks[0].strftime("%H:%M"), got[0],
           ks[-1].strftime("%H:%M"), got[1]))
    ok = abs(got[0] - want[0]) < 0.002 and abs(got[1] - want[1]) < 0.002
    log("自检 %s（期望 %.3f / %.3f）" % ("通过 OK" if ok else "不通过 FAIL", want[0], want[1]))
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inst", default="XAUUSD")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--days", type=int, default=0)
    ap.add_argument("--grans", default="1,5")
    ap.add_argument("--out", default="data")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--ledger", default=None)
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

    ledger = a.ledger or os.path.join(a.out, ".duka_done.txt")
    grans = [int(x) for x in a.grans.split(",")]
    log("抓取 %s  %s → %s UTC  grans=%s" % (a.inst, start, end, grans))
    sys.exit(1 if run(a.inst, start, end, grans, a.out, a.workers, ledger) else 0)


if __name__ == "__main__":
    main()
