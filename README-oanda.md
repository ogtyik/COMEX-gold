# OANDA v20 源（XAU / SPX500 1m+5m）

## 这个源解决什么问题

Dukascopy 的 `USA500IDXUSD` 每天 **21:15–22:59 UTC（16:15–17:59 ET）不报价**，所以 SPX 主档每天固定缺 105 分钟。
`OANDA` 的 `SPX500_USD` 一直报到 **22:00 UTC（17:00 ET）**，正好补掉这段；而且 2003-03 ~ 2026-12-11
的历史主档本来就是 OANDA 口径，换过来是**接回原生源**，价格体系一致，不需要平移。

注意：这段缺口在**美股常规时段之外**（RTH 到 21:00 UTC / 16:00 ET 结束）。
只做 RTH 的策略其实一根都不缺，所以这个源属于「要就要、不要也能过」的增强项。

## 重要：账号密码不能用于 API

OANDA v20 REST 只认 **Personal Access Token**（Bearer），不认登录密码。
token 必须在网页后台生成，而 `oanda.com` 与 `api-fxpractice.oanda.com` 在中国大陆网络、
以及云主机/本机两条出口上都不通（实测：本机 TCP 超时，云主机被 egress 代理回 503 envoy）。
所以 token 只能由你自己在有出境线路的环境（手机流量/VPN/境外机器）里生成。

## 三步上线

1. **生成 token**：登录 OANDA → Account → *Manage API Access* → *Generate*，复制那串 40+ 位字符串。
2. **加 Secret**：仓库 Settings → Secrets and variables → Actions → New repository secret
   - Name: `OANDA_TOKEN`
   - Secret: 粘贴 token
   - （可选）再建一个 `OANDA_HOST`，demo 留空/不建即可；实盘才填 `api-fxtrade.oanda.com`
3. **推文件**：把 `fetch_oanda.py` 和 `.github/workflows/oanda_daily.yml` 提交上去。
   然后 Actions 里手动跑一次 `oanda-daily`，`mode=check` 先验 token；`mode=daily` 抓最近 4 天。

## 调度

| cron (UTC) | 香港时间 | 作用 |
|---|---|---|
| `40 20 * * *` | 04:40 | 赶在云主机 05:00 管道之前落盘 |
| `10 22 * * *` | 06:10 | 补 21:00–22:00 UTC 收尾段 |

没配 token 时：自检步骤直接跳过、不报红、不动数据，Dukascopy 那条线照旧。

## 输出

`data/{NAME}_{gran}_{YYYY-MM}.csv`，列与 `fetch_duka.py` 完全一致：

```
時間(UTC),開盤,最高,最低,收盤,成交量,來源
2026-12-22 21:15:00,7318.220,7319.100,7317.480,7318.950,44,oanda
```

- `來源` = `oanda`
- 幂等：同时间戳覆盖，只重写被触及的月份文件，历史月份不动。
- 5m 由同批 1m 聚合（UTC 5 分钟桶），与主档的聚合口径一致。

## 用法

```bash
python3 -u fetch_oanda.py --check                 # 只验 token / 连通性
python3 -u fetch_oanda.py --list-instruments      # 看账户里有哪些品种
python3 -u fetch_oanda.py --name XAU --days 4
python3 -u fetch_oanda.py --name SPX500 --start 2026-12-20 --end 2026-12-23
```

## 品种映射

| 我方名 | OANDA instrument |
|---|---|
| XAU / XAUUSD | `XAU_USD` |
| SPX500 / SPX | `SPX500_USD` |
| NAS100 | `NAS100_USD` |
| US30 | `US30_USD` |

## 退出码

| 码 | 含义 |
|---|---|
| 0 | 正常 |
| 2 | 没配 `OANDA_TOKEN`（跳过，不是失败） |
| 3 | 区间内无完整 K 线（周末/休市/品种代码不对） |
| 4xx | token 无效（401/403）或品种不存在（404），不重试 |
