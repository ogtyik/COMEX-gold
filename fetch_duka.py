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

class NotFound(Exception):
    """该小时档尚未发布（404）——不重试，直接跳过。"""


# 依次尝试：先 https 主备，再退到 http（省掉 TLS 握手，机房线路抖动时更稳）
HOSTS = (("https", "freeserv.dukascopy.com"),
         ("https", "datafeed.dukascopy.com"),
         ("http", "freeserv.dukascopy.com"),
         ("http", "datafeed.dukascopy.com"))
UA = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
    "Referer": "https://www.dukascopy.com/",
    "Accept": "*/*",
}
SCALE = {"XAUUSD": 1000.0, "USA500IDXUSD": 1000.0, "USATECHIDXUSD": 1000.0, "XAGUSD": 1000.0}
# 我方品种名 → Dukascopy 品种代码
ALIAS = {"SPX500": "USA500IDXUSD", "SPX": "USA500IDXUSD", "USA500": "USA500IDXUSD",
         "NAS100": "USATECHIDXUSD", "XAU": "XAUUSD", "GOLD": "XAUUSD", "SILVER": "XAGUSD"}
COLS = ["時間(UTC)", "開盤", "最高", "最低", "收盤", "成交量", "來源"]


def log(*a):
    print(*a, flush=True)


def hour_url(scheme, host, inst, t):
    return "%s://%s/datafeed/%s/%d/%02d/%02d/%02dh_ticks.bi5" % (
        scheme, host, inst, t.year, t.month - 1, t.day, t.hour)


def fetch_hour(inst, t, tries=6, timeout=45):
    """返回 tick 列表 [(ms, ask, bid, av, bv)]；空小时返回 []；全主机都 404 才抛 NotFound。

    注意：单个主机回 404 不代表"未发布"——CDN 边缘节点会误报。必须在 ≥2 个不同主机
    都拿到 404 才判定为未发布，否则继续换主机重试。
    """
    last = None
    hosts_404 = set()
    n404 = 0
    for attempt in range(tries):
        scheme, host = HOSTS[attempt % len(HOSTS)]
        try:
            req = urllib.request.Request(hour_url(scheme, host, inst, t), headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
            if not body:
                return []
            out = lzma.decompress(body, format=lzma.FORMAT_ALONE)
            if len(out) % 20:
                raise ValueError("bad payload len=%d" % len(out))
            return [struct.unpack(">IIIff", out[i:i + 20]) for i in range(0, len(out), 20)]
        except urllib.error.HTTPError as e:
            if e.code == 404:
                # 404 可能是"该小时未发布"，也可能是被限流时边缘节点回的假 404，
                # 所以只记录、换主机继续试；所有尝试都 404 才判定未发布。
                n404 += 1
                hosts_404.add(host)
                last = e
                if n404 >= tries:
                    raise NotFound(t.strftime("%Y-%m-%d %H"))
            else:
                last = e
        except Exception as e:
            last = e
        # 指数退避 + 抖动：2/3/5/8/13 秒
        time.sleep(min(13.0, 1.6 ** attempt) + 0.4 * (attempt % 3))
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


def preflight(inst, end):
    """开跑前先探 1~3 个小时档，确认品种代码/路径有效，避免 260 个小时全白跑。

    返回 True=有数据；False=该品种在这条线路上就是 404（代码错或未开放）；None=网络异常。
    """
    for d in (1, 2, 3):
        t = (end - dt.timedelta(days=d)).replace(hour=12, minute=0, second=0, microsecond=0)
        try:
            ticks = fetch_hour(inst, t, tries=2)
        except NotFound:
            continue
        except Exception as e:
            return None, repr(e)
        return True, "%s → %d ticks" % (t.strftime("%m-%d %H"), len(ticks))
    return False, "连续 3 个采样小时都 404"


def run(inst, start, end, grans, outdir, workers=4, ledger=None, max_hours=0, name=None,
        check_src=True):
    hours = [h for h in hour_range(start, end) if h.hour != 22]   # 22:00-22:59 UTC 全市场休市
    now = dt.datetime.utcnow().replace(minute=0, second=0, microsecond=0)
    future = [h for h in hours if h > now - dt.timedelta(hours=2)]   # 还没发布的小时，别浪费次数
    hours = [h for h in hours if h not in set(future)]
    done = load_ledger(ledger)
    todo = [h for h in hours if h.strftime("%Y%m%d%H") not in done]
    n_done, n_all = len(hours) - len(todo), len(hours)
    if max_hours and len(todo) > max_hours:
        todo = todo[:max_hours]
    log("区间 %s → %s UTC｜可选小时 %d（已跳过未发布 %d）｜已完成 %d｜本批待抓 %d｜并发 %d"
        % (start.strftime("%Y-%m-%d %H"), end.strftime("%Y-%m-%d %H"),
           n_all, len(future), n_done, len(todo), workers))

    total = {g: {} for g in grans}
    ok = empty = fail = unfound = 0
    unfound_hours = []
    t0 = time.time()
    name = name or inst
    if todo and check_src:
        ok_src, msg = preflight(inst, end)
        if ok_src is False:
            log("预检失败：%s 在该线路上 404（品种代码错误或未开放）—— %s" % (inst, msg))
            raise SystemExit(4)
        log("预检：%s %s" % ("通过" if ok_src else "网络异常（继续跑）", msg))
    if todo:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            futs = {ex.submit(fetch_hour, inst, h): h for h in todo}
            for i, fu in enumerate(as_completed(futs), 1):
                h = futs[fu]
                try:
                    ticks = fu.result()
                except NotFound:
                    unfound += 1
                    unfound_hours.append(h.strftime("%Y-%m-%d %H"))
                    continue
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
                if i % 10 == 0 or i == len(todo):
                    el = time.time() - t0
                    log("  %d/%d｜成功 %d 空 %d 失败 %d 未发布 %d｜%.0fs｜约剩 %.0fs"
                        % (i, len(todo), ok, empty, fail, unfound, el,
                           el / max(i, 1) * (len(todo) - i)))
            save_ledger(ledger, done)

    for g in grans:
        for ym, rows in sorted(total[g].items()):
            path = os.path.join(outdir, "%s_%dm_%s.csv" % (name, g, ym))
            n, added = merge_csv(path, rows)
            log("[%s %dm] %s  行数 %d（新增 %d）" % (name, g, path, n, added))
    if unfound_hours:
        log("未发布(404×2 台主机) %d 个：%s%s"
            % (len(unfound_hours), ", ".join(unfound_hours[:12]),
               " …" if len(unfound_hours) > 12 else ""))
    log("完成：成功 %d / 空 %d / 失败 %d / 未发布 %d，用时 %.0fs"
        % (ok, empty, fail, unfound, time.time() - t0))
    return fail, len(todo), ok + empty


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


def probe(a):
    """逐个主机打一遍指定小时，打印真实状态码，用来判断 404 是"没发布"还是"被墙"。"""
    for spec in a.probe.split(","):
        spec = spec.strip()
        if not spec:
            continue
        try:
            t = dt.datetime.strptime(spec.replace("T", " "), "%Y-%m-%d %H")
        except ValueError:
            log("跳过无法解析: %r" % spec)
            continue
        for scheme, host in HOSTS:
            try:
                req = urllib.request.Request(hour_url(scheme, host, a.inst, t), headers=UA)
                with urllib.request.urlopen(req, timeout=30) as r:
                    body = r.read()
                log("%s  %-5s %-28s %s  %d B" % (t.strftime("%Y-%m-%d %H"), scheme, host, r.status, len(body)))
            except urllib.error.HTTPError as e:
                log("%s  %-5s %-28s HTTP %d" % (t.strftime("%Y-%m-%d %H"), scheme, host, e.code))
            except Exception as e:
                log("%s  %-5s %-28s ERR %r" % (t.strftime("%Y-%m-%d %H"), scheme, host, e))
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inst", default="XAUUSD")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--days", type=int, default=0)
    ap.add_argument("--grans", default="1,5")
    ap.add_argument("--out", default="data")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--max-hours", type=int, default=0, help="单次最多抓多少小时（分批跑用）")
    ap.add_argument("--ledger", default=None)
    ap.add_argument("--name", default=None, help="输出文件前缀，默认同 inst（例：XAUUSD / SPX500）")
    ap.add_argument("--no-preflight", action="store_true", help="跳过开跑前的品种可用性预检")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--probe", default=None, help='诊断模式，例：--probe "2026-12-11 08,2026-12-11 12"')
    a = ap.parse_args()

    if a.selftest:
        sys.exit(selftest())
    if a.probe:
        sys.exit(probe(a))

    if a.days:
        end = dt.datetime.utcnow().replace(minute=0, second=0, microsecond=0)
        start = end - dt.timedelta(days=a.days)
    elif a.start and a.end:
        start = dt.datetime.strptime(a.start, "%Y-%m-%d")
        end = dt.datetime.strptime(a.end, "%Y-%m-%d") + dt.timedelta(hours=23)
    else:
        ap.error("需要 --selftest / --days N / --start + --end")

    ledger = a.ledger
    grans = [int(x) for x in a.grans.split(",")]
    inst = ALIAS.get(a.inst.upper(), a.inst)
    name = a.name or inst
    if not ledger:
        ledger = os.path.join(a.out, ".duka_done.txt" if name == "XAUUSD"
                              else ".duka_%s_done.txt" % name)
    log("抓取 %s（Dukascopy %s，输出前缀 %s）  %s → %s UTC  grans=%s  workers=%d  max_hours=%d"
        % (a.inst, inst, name, start, end, grans, a.workers, a.max_hours))
    n_fail, n_todo, n_prog = run(inst, start, end, grans, a.out, a.workers, ledger,
                                a.max_hours, name, not a.no_preflight)
    if n_todo == 0 or (n_prog == 0 and n_fail == 0):
        sys.exit(3)          # 该区间已无待抓小时（剩下的都是未发布或全 404）
    sys.exit(1 if n_fail else 0)


if __name__ == "__main__":
    main()
