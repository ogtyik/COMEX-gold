#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""XAU / SPX500 1m+5m —— OANDA v20 REST 源

为什么要有这个脚本：
  Dukascopy 的 USA500IDXUSD 每天 21:15–22:59 UTC（16:15–17:59 ET）不报价，SPX 因此
  每天固定缺 105 分钟；OANDA 的 SPX500_USD 一直报到最后 22:00 UTC，正好补掉这段。
  而且 2003-03 ~ 2026-12-11 的历史主档本身就是 OANDA 口径，换过来等于接回原生源，
  价格体系完全一致，不需要任何平移。

鉴权（关键）：OANDA v20 用的是 Personal Access Token，**不是账号密码**。
  1) 登录 OANDA 后在 Account → Manage API Access → Generate 生成 token
  2) 存进 GitHub 仓库 Secrets，名字 OANDA_TOKEN
  3) demo 账户对应 OANDA_HOST=api-fxpractice.oanda.com（默认），live 用 api-fxtrade.oanda.com
     （可选）想覆盖就再加一个 Secrets/vars 叫 OANDA_HOST

输出：data/{NAME}_{gran}_{YYYY-MM}.csv
      列：時間(UTC),開盤,最高,最低,收盤,成交量,來源   （與 fetch_duka.py 完全一致，來源=oanda）
      幂等：同时间戳覆盖；只重写被触及的月份文件，历史月份不动。

用法：
  python3 -u fetch_oanda.py --check                     # 只验 token 与连通性
  python3 -u fetch_oanda.py --list-instruments          # 看账户里有哪些品种
  python3 -u fetch_oanda.py --name XAU --days 4
  python3 -u fetch_oanda.py --name SPX500 --start 2026-12-20 --end 2026-12-23
"""
import os, sys, csv, json, time, argparse, datetime as dt
import urllib.request, urllib.parse, urllib.error

COLS = ["時間(UTC)", "開盤", "最高", "最低", "收盤", "成交量", "來源"]
NAME2INST = {
    "XAU": "XAU_USD", "XAUUSD": "XAU_USD", "GOLD": "XAU_USD",
    "SPX500": "SPX500_USD", "SPX": "SPX500_USD", "USA500": "SPX500_USD",
    "NAS100": "NAS100_USD", "US30": "US30_USD",
}
TOKEN = (os.environ.get("OANDA_TOKEN") or "").strip()
HOST = (os.environ.get("OANDA_HOST") or "api-fxpractice.oanda.com").strip()


def log(*a):
    print(*a, flush=True)


def api(path, params=None, timeout=40, tries=3):
    url = "https://%s%s" % (HOST, path)
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + TOKEN,
        "Accept-Datetime-Format": "UNIX",
        "Content-Type": "application/json",
        "User-Agent": "comex-gold-oanda/1.0",
    })
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            if 400 <= e.code < 500 and e.code != 429:
                # 401/403 = token 不对；404 = 品种名不对。都不必重试。
                raise SystemExit("HTTP %d %s -> %s" % (e.code, path, body))
            last = "HTTP %d %s" % (e.code, body)
        except Exception as e:
            last = repr(e)
        time.sleep(2 * (i + 1))
    raise RuntimeError("%s 连续 %d 次失败：%s" % (path, tries, last))


def account_id():
    d = api("/v3/accounts")
    accs = [a.get("id") for a in d.get("accounts", []) if a.get("id")]
    if not accs:
        raise SystemExit("该 token 下没有任何账户")
    return accs[0]


def do_check():
    if not TOKEN:
        log("!! OANDA_TOKEN 为空：未配置 token，跳过（这不是抓取失败）")
        return 2
    log("host = %s" % HOST)
    a = account_id()
    log("OK  account = %s" % a)
    d = api("/v3/accounts/%s/summary" % a)
    acct = d.get("account", {})
    log("balance = %s %s   currency = %s" % (acct.get("balance"), acct.get("currency"),
                                             acct.get("currency")))
    return 0


def do_list():
    a = account_id()
    d = api("/v3/accounts/%s/instruments" % a)
    insts = sorted(i.get("name", "") for i in d.get("instruments", []))
    log("共 %d 个品种" % len(insts))
    for key in ("XAU", "SPX", "NAS", "US30", "XAG", "EUR_USD"):
        hit = [i for i in insts if key in i]
        if hit:
            log("  [%s] %s" % (key, ", ".join(hit[:8])))
    return 0


def fetch_m1(inst, t0, t1):
    """[t0, t1] 内的完整 M1 中价 K 线，返回 [(epoch, o,h,l,c,volume)]，按时间升序。"""
    rows = {}
    cur = t0
    for _ in range(200):
        d = api("/v3/instruments/%s/candles" % inst, {
            "granularity": "M1", "price": "M", "count": 5000,
            "from": int(cur), "to": int(t1) + 60,
        })
        cs = d.get("candles") or []
        if not cs:
            break
        progressed = False
        for c in cs:
            if not c.get("complete", True):
                continue
            t = int(float(c["time"]))
            if t < t0 or t > t1:
                continue
            m = c["mid"]
            rows[t] = (t, float(m["o"]), float(m["h"]), float(m["l"]), float(m["c"]),
                       int(c.get("volume", 0)))
            progressed = True
        nxt = max(int(float(c["time"])) for c in cs) + 60
        if not progressed or nxt <= cur:
            break
        cur = nxt
        if cur > t1:
            break
    return [rows[k] for k in sorted(rows)]


def agg5(rows):
    """把 M1 聚成 M5（按 UTC 5 分钟桶）。"""
    buckets = {}
    for t, o, h, l, c, v in rows:
        b = t - t % 300
        if b not in buckets:
            buckets[b] = [b, o, h, l, c, v]
        else:
            x = buckets[b]
            x[2] = max(x[2], h)
            x[3] = min(x[3], l)
            x[4] = c
            x[5] += v
    return [tuple(buckets[b]) for b in sorted(buckets)]


def fmt(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def merge_month(path, rows, src="oanda"):
    """把 rows 按时间戳 upsert 进月度档，整月重写、按时间排序。返回 (新增, 覆盖, 总行数)。"""
    old = {}
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                k = r.get(COLS[0])
                if k:
                    old[k] = r
    added = overwritten = 0
    for t, o, h, l, c, v in rows:
        k = fmt(t)
        if k in old:
            overwritten += 1
        else:
            added += 1
        old[k] = {COLS[0]: k, COLS[1]: "%.3f" % o, COLS[2]: "%.3f" % h,
                  COLS[3]: "%.3f" % l, COLS[4]: "%.3f" % c,
                  COLS[5]: str(int(v)), COLS[6]: src}
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLS)
        for k in sorted(old):
            w.writerow([old[k][c] for c in COLS])
    os.replace(tmp, path)
    return added, overwritten, len(old)


def month_of(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="SPX500", help="XAU / SPX500（也接受 OANDA 原名）")
    ap.add_argument("--grans", default="1,5")
    ap.add_argument("--days", type=int, default=4, help="增量天数，默认抓最近 4 天")
    ap.add_argument("--start", help="UTC 日期 YYYY-MM-DD")
    ap.add_argument("--end", help="UTC 日期 YYYY-MM-DD（含当日）")
    ap.add_argument("--out", default="data")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--list-instruments", action="store_true")
    a = ap.parse_args()

    if a.check:
        sys.exit(do_check())
    if a.list_instruments:
        sys.exit(do_list())
    if not TOKEN:
        log("!! OANDA_TOKEN 为空，跳过本次抓取")
        sys.exit(2)

    name = a.name.upper()
    inst = NAME2INST.get(name, name)
    now = int(time.time())
    t1 = now - now % 60 - 60          # 只取已收完的分钟
    if a.start:
        t0 = int(dt.datetime.strptime(a.start, "%Y-%m-%d").replace(
            tzinfo=dt.timezone.utc).timestamp())
    else:
        t0 = t1 - a.days * 86400
    if a.end:
        t1 = min(t1, int(dt.datetime.strptime(a.end, "%Y-%m-%d").replace(
            tzinfo=dt.timezone.utc).timestamp()) + 86399)

    log("== %s（%s）%s → %s" % (name, inst, fmt(t0), fmt(t1)))
    m1 = fetch_m1(inst, t0, t1)
    if not m1:
        log("!! 区间内没有完整 K 线（周末/休市/品种代码不对）")
        sys.exit(3)
    log("抓到 M1 %d 根：%s → %s" % (len(m1), fmt(m1[0][0]), fmt(m1[-1][0])))

    # 缺口体检：只看工作日，扫描 1m 空档
    gaps = []
    for i in range(1, len(m1)):
        d = m1[i][0] - m1[i - 1][0]
        if d > 60:
            gaps.append((m1[i - 1][0], m1[i][0], d // 60))
    if gaps:
        log("区间内空档 %d 处（最长 %d 分钟）：" % (len(gaps), max(g[2] for g in gaps)))
        for g in sorted(gaps, key=lambda x: -x[2])[:5]:
            log("   %s → %s  缺 %d 分钟" % (fmt(g[0]), fmt(g[1]), g[2]))

    if not os.path.isdir(a.out):
        os.makedirs(a.out, exist_ok=True)
    grans = [g.strip() for g in a.grans.split(",") if g.strip()]

    by_month = {}
    if "1" in grans:
        for r in m1:
            by_month.setdefault((month_of(r[0]), "1m"), []).append(r)
    if "5" in grans:
        for r in agg5(m1):
            by_month.setdefault((month_of(r[0]), "5m"), []).append(r)

    for (mon, gran), rows in sorted(by_month.items()):
        path = os.path.join(a.out, "%s_%s_%s.csv" % (name, gran, mon))
        add, ovr, tot = merge_month(path, rows)
        log("   %-42s +%d 覆盖%d 共%d 行" % (os.path.basename(path), add, ovr, tot))
    log("完成")


if __name__ == "__main__":
    main()
