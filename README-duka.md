# XAUUSD 现货（dukascopy 通道）

`fetch_duka.py` 直接拉 Dukascopy 的 tick 档（`.bi5`，LZMA + 20 字节/条），按分钟聚合出
1m / 5m 现货 K 线。补 `xau_yahoo.yml`（Yahoo `GC=F` 期金）覆盖不到的现货口径。

## 为什么用它

| 项目 | Yahoo `GC=F` | dukascopy `XAUUSD` |
|---|---|---|
| 品种 | COMEX 期金 | **现货** |
| 与 OANDA 现货档的价差 | +15 ~ +23 美元且随时间漂移 | **0.000（已逐点核对）** |
| 可回溯深度 | 1m 仅 7 天 | 任意小时档 |
| 成交量 | 有 | 有（真实 tick 数） |

价位核对：2024-01-05 14:00 收盘 `2042.140`、14:59 收盘 `2046.925`，与本机 OANDA 档同分钟
`2042.1400` / `2046.9250` 完全一致 → 可直接拼接，无需偏移。

## 三个跑法

在 Actions 页面手动 Run `xau-duka`，`mode` 选：

1. **selftest** — 只拉 1 个小时档做锚点比对，约 30 秒。
2. **backfill** — 填 `start` / `end`（UTC 日期），回填区间，输出 `data/XAUUSD_1m_YYYY-MM.csv`。
3. **daily** — 定时任务已设 `30 21 * * *`（05:30 HKT），每次回抓最近 4 天，自己补自己的漏。

## 输出格式

```
時間(UTC),開盤,最高,最低,收盤,成交量,來源
2026-12-11 18:08:00,3723.825,3723.900,3722.710,3722.950,431,dukascopy
```

- 时间戳 = 分钟**起点**（与 OANDA 档同约定），幂等覆盖，可反复重跑。
- `成交量` = 该分钟真实 tick 数（XAUUSD 约 350~500 tick/分钟）。
- 自动跳过 `22:00–22:59 UTC` 全市场休市时段。

## 已知问题与对策

- `datafeed.dukascopy.com` 有间歇性 `Connection reset` / TCP 超时（机房出口常见）。
  脚本已做 **主备主机切换 + 3 次退避重试**（`datafeed` → `freeserv`），个别小时失败只影响该小时，
  下次定时任务抓近 4 天时会自动补上。
- 只聚 5m 不单独拉 5m，1m/5m 出自同一批 tick，不会出现两档对不上的情况。
- 单次回填约 250 个小时档 / 23MB / 3~5 分钟；超过 1 个月建议分次跑，避免超时。


---

# SPX500（Dukascopy `USA500IDXUSD`）

上游 `bunqi/OANDA_SPX500USD_US-SPX-500` 于 2026-12-12 停更后，SPX500 1m/5m 同样改由 Dukascopy 的
**标普500 指数 CFD `USA500IDXUSD`** 抓取（价格 /1000，与 XAU 同一套 `.bi5` 解析）。

## 关键结论

| 项目 | 结果 |
|---|---|
| 品种代码 | `USA500IDXUSD`（预检实测 12-21 12 → 5,998 ticks，可用） |
| 与 OANDA 档重叠段 | 1,275 根（2026-12-11 00:00–21:14），收盘差 **mean +0.61 / sd 0.40**（约 0.009%） |
| 偏移是否可平移 | **否**，偏移随交易时段漂移（欧盘 +0.8 → 美东尾盘 −0.4），常数平移会把日内结构掰歪，故原样拼接 |
| 接缝实际跳空 | 21:14 差 −0.29 点，量级远低于任何实用阈值 |
| tick 密度 | Dukascopy 段 ≈ OANDA 段的 63%（同为真实 tick 数，`tick數` 列口径切换） |
| 每日覆盖 | **23:00 – 次日 21:14 UTC**，21:15–23:00 UTC 无档（约 105 分钟/日） |

## 跑法

`.github/workflows/spx_duka.yml`，**无内部 schedule**，由 cron-job.org 在香港时间 05:45 调 `workflow_dispatch` 触发，
`concurrency: repo-data-push`（与 xau-duka、xau-yahoo、oanda-daily 共用互斥组）。
调度表见下方「调度：外部 cron 驱动」。inputs 与 XAU 一致：`mode`(selftest/backfill/daily) / `start` / `end` /
`days` / `workers` / `batch` / `probe`。

- `fetch_duka.py --name SPX500 --kind spx` 输出 `data/SPX500_1m|5m_YYYY-MM.csv`（6 列，含 tick 数）。
- 预检：正式抓前抽 3 个小时探路，全 404 直接 `SystemExit(4)`，工作流即刻终止（防止品种代码写错白跑 1 小时）。
- 记账文件 `data/.duka_SPX500_done.txt`，与 XAU 的 `data/.duka_done.txt` 分家，互不干扰。
- 502/503/超时不写记账，下一轮自动重试；`probe: true` 只打印待抓清单不抓数据。

## 本轮回填结果（2026-12-11 → 2026-12-22 09:59 UTC）

- 8 批、263 个候选小时，成功 162 小时档 / 空 92（= 两个周末）/ 失败 3。
- 1m 9,765 根、5m 1,953 根，逐小时满 60 根（21:00 小时只有 15 根，见上每日覆盖），5m 与 1m 聚合零差异。
- 顽固 503 小时会跨批反复失败（本轮 `12-11 08/11/12/13`、`12-14 10/12/13`、`12-17 07/10`、`12-18 04/08/19`），
  但最终都被后续批次补上；仍缺 `2026-12-22 00:00 / 04:00 / 05:00`，等下一轮定时任务自动补。
- 已并入云主机主档：1m 6,619,241 → **6,627,731**（+8,490），末根 2026-12-22 09:59；
  5m 1,577,111 → **1,578,809**（+1,698），末根 09:55。备份 `backup/SPX500_*_K.csv.bak_duka_20261222`。

## 并发推送修复（2026-12-24）

**症状**：`xau-duka #7` 抓取成功（37/39 小时、12,300 行 / 新增 2,220），`git commit` 也成功，
但 `git push` 报 `! [rejected] main -> main (fetch first)`，run 步骤 `set -e` 直接退出，
commit 随 runner 销毁 → **数据全丢**，XAU 因此断更 41 小时。

**根因**：三个工作流 cron 挤在同一时段（xau-duka 21:30 / spx-duka 21:35 / xau-yahoo 21:30），
各自 `concurrency` 组互不相同，等于没锁；`actions/checkout` 默认 `fetch-depth: 1`，
抓取要跑约 11 分钟，这段时间远端已被别的 workflow 推进 → 本地提交不是快进。

**修复四件**：

1. `concurrency: repo-data-push` —— 四个数据工作流共用同一组，真正互斥。
2. 原先靠 cron 错开（21:30 / 21:50 / 22:10 / 22:40 UTC），但 GitHub 免费 runner 的 schedule 会漂移
   数小时（#7 名义 21:30 实际 01:37 UTC），错开形同虚设。**现全部内部 schedule 已删除**，
   改由 cron-job.org 外部触发（见下节）。
3. `push_retry()`：push 失败 → `fetch` + `rebase origin/main` → 重试，最多 6 次，间隔递增。
4. `.gitattributes` 给 `data/*.csv` 配 `merge=union`：rebase 撞到同一 CSV 时按行并集合并，
   两边的行都保留（实测 A/B 各加 2 行 → 合并后 4 行齐全、共同行自动去重）。
   rebase 万一真冲突，回滚并 `return 1`，**不做任何一边的覆盖猜测**。

另加两道兜底：

- 收尾「提交」步骤改为判断 `git log origin/main..HEAD` 是否为空，不再只看暂存区。
  原来「已 commit 但没推上去」会被判成「无新增数据」而静默跳过。
- 所有 duka 工作流加 `upload-artifact`（`include-hidden-files: true`，含 `.duka_done.txt`，保留 14 天）。
  push 再失败也能从 run 产物取回数据 —— #7 那次就是因为没有这一步才只能重抓。

## 调度：外部 cron 驱动（2026-12-24 起）

所有 data workflow 的 `on.schedule` 已移除，只保留 `workflow_dispatch`，由 cron-job.org 按香港时间触发。
理由：GitHub 免费 runner 的 cron 会漂移 1–4 小时，三个 workflow 曾因此挤在同一分钟抢 main。

| 顺序 | 任务 | 香港时间 | UTC | cron-job.org 目标 |
|---|---|---|---|---|
| 1 | xau-duka | 05:10 | 21:10 | `xau_duka.yml` |
| 2 | spx-duka | 05:45 | 21:45 | `spx_duka.yml` |
| 3 | xau-yahoo (GC) | 06:20 | 22:20 | `xau_yahoo.yml` |
| 4 | 云主机管道 | 06:40 | — | 豆包定时任务，`0 5` → `40 6` |

时刻依据：XAU 的日休是 21:00–22:00 UTC，21:10 抓刚好收全；美股 21:00 UTC 收盘，21:45 抓；COMEX 22:00 UTC 收盘，
22:20 等 Yahoo 出数；云主机 06:40 读，三个都落地。每周一至周六触发，周日不跑。

### cron-job.org 配置要点

- URL：`https://api.github.com/repos/ogtyik/COMEX-gold/actions/workflows/<文件名>/dispatches`
- Method：`POST`
- Headers：`Authorization: Bearer <PAT>`、`Accept: application/vnd.github+json`、`Content-Type: application/json`
- Body：
  - xau-duka / spx-duka：`{"ref":"main","inputs":{"mode":"daily","days":"4"}}`
  - xau-yahoo：`{"ref":"main"}`
- 成功返回 **204 No Content**（不是 200），别把 204 判成失败。
- PAT：fine-grained token 勾 **Actions: Read and write**（push 用 runner 内置 token，不需要 Contents 写权限）。
- **必须显式传 inputs**：xau-duka/spx-duka 的 `start`/`end` 默认值还是 2026-12-11~12-22，
  只传 `{"ref":"main"}` 会去跑旧区间（ledger 会跳过已抓的，但白跑几分钟）。现已把 `mode` 默认值改成 `daily`。
- cron-job.org 的免费版要求任务至少每 30 分钟一次；三个 job 各设每周一至周六一次即可。

### 代价

内部 schedule 全部删掉后，**cron-job.org 挂掉 = 抓取全停**，没有任何兜底。
每天早上看一眼 cron-job.org 的执行历史，或把它的失败通知邮箱打开。恢复办法：手动 Run workflow，
或临时在 GitHub 网页上点 Run workflow（`mode` 已默认 `daily`）。
