# 布鲁斯三层行情看板

把抖音博主「布鲁斯的金融宝藏」的「交易系统公开分享」三讲（环境层 / 结构层 / 波动层）做成一个可以每天自动跑起来的行情看板。

- 页面：单文件 `index.html`，纯静态，GitHub Pages 直接托管
- 数据：GitHub Actions 每个交易日收盘后抓取，写进 `data/latest.json` 并按日归档
- 判断：环境不紧 ＋ 结构不偏空 ＋ 波动层 ≥2 票看多且无反对票、连续 2 天 → 次日开盘执行

## 目录

```
index.html                     看板（内嵌一份兜底快照，远端数据加载失败时仍可打开）
scripts/fetch_all.py           每日抓取脚本（只用标准库，零依赖）
scripts/backfill.py            历史回填脚本（从日线重建过去 500 个交易日）
data/latest.json               最新一份数据（页面默认读这个）
data/index.json                可用历史日期清单（驱动顶部的日期选择器）
data/history/YYYY-MM-DD.json   按交易日归档，已回填 2024-11 以来的 500 个交易日
.github/workflows/update-data.yml
```

## 数据从哪来

| 指标 | 来源 | 说明 |
|---|---|---|
| 7 大指数实时 | 腾讯 `qt.gtimg.cn` | 东财 push2 作为备用源 |
| 指数日 K / 量比 | 腾讯 `web.ifzq.gtimg.cn` | 20 日均量在序列内自比，口径一致 |
| 全 A 涨跌家数、成交额、TRIN | 东财 `push2/qt/clist`，失败自动切新浪 | 东财 56 页并发 + 缺页补抓；东财对云机房 IP 常直接断连，Actions 上通常走新浪列表（排除北交所对齐口径） |
| 沪深300 市盈率 | 腾讯字段 39 | 用于 ERP 与 PE 分位 |
| 中国 / 美国 10Y 国债 | 东财数据中心 `RPTA_WEB_TREASURYYIELD` | 一张表同时给两条，利差直接算 |
| 国债指数 | 东财 K 线，腾讯 `sh000012` 兜底 | 20 日涨跌代理利率方向 |
| USDCNH | 新浪外汇日 K `NewForexService.getDayKLine` | 带历史，东财 K 线兜底 |
| IF 主连基差 | 新浪 `nf_IF0` | |
| GC007 | 新浪 `sh204007`（实时 + 日 K） | 代理 DR007；日 K 用来画 B 组曲线、也用于历史回填 |
| 期权 PCR | 中金所每日行情 `sj/hqsj/rtj/<日期>/index.xml` | 汇总 HO/IO/MO 股指期权认沽/认购成交量比，自动抓取 |

抓不到某一块时不会把好数据冲掉：脚本会沿用上一份 `latest.json` 的值，并在 `stale` 字段里标记，页面顶部显示“宽度/汇率 沿用前值”。

## 页面参数

页面上没有手填输入框，所有数值都来自每日抓取。唯一需要人工设定的是 B 组对照用的政策利率（7 天 OMO，默认 1.40%，几个月才调一次）。要临时改，用 URL 参数，不会写进本地存储：

```
?policy=1.45            改政策利率（B 组参考线）
?pcr=0.95&pcrp=0.90     应急指定 PCR 当前值 / 昨值（接口异常时）
```

右上角「重置参数」把政策利率恢复为 1.40%，不动信号日志。

## 三个口径说明

1. **ERP（股债收益差）** = 沪深300 盈利收益率（1/PE）− 中国 10Y 国债收益率。≥5% 偏多、≤3.5% 偏空，这是经验阈值，不是原作者公布的参数。
2. **PE 历史分位** 由 `data/history/` 自己攒，满 60 个交易日才显示；样本不足时页面显示“样本 N/60 天”，不参与打分。
3. **TRIN** 用当日全 A 涨跌家数与涨跌成交额现算，与行情软件里的阿姆氏指标口径可能有差异。
4. **期权 PCR** 取中金所股指期权（HO 沪深300 / IO 中证1000 / MO 中证1000 系列）全合约的认沽÷认购成交量，市场口径与 ETF 期权 PCR 不同，主要看两日间的变化幅度，不看绝对值。

## 回看历史

右上角日期选择器列出 `data/index.json` 里的全部可用交易日（默认“最新”）。选中某一天会加载 `data/history/<日期>.json`，重新计算三层判定。

- 回看时“连续 2 天”用真实的上一交易日文件判断，不依赖浏览器里攒的日志；
- 回看时“刷新行情 / 重算宽度”会禁用，避免把实时数据混进历史视图；
- 只有停留在“最新”时才会把当天结论写进本机日志。

要回看更早的日期，需要仓库里已经有对应的 `data/history/` 文件。目前已经回填到 2024-11-21（共 500 个交易日），见下一节。

## 历史回填

`scripts/backfill.py` 把过去 N 个交易日的快照一次性重建出来，不用等每天攒。

```bash
python scripts/backfill.py --days 500              # 回填最近 500 个交易日，跳过已有文件
python scripts/backfill.py --days 500 --overwrite  # 覆盖已有文件（会冲掉真实抓取的那份，慎用）
```

**做法**：拉 5200 多只沪深个股的日 K（新浪 `getKLineData`，一次请求一只），在全市场层面逐日聚合出上涨/下跌/平盘家数、涨跌成交额、TRIN、涨跌停家数；指数与国债指数日线还原价格与量比；中美国债 10Y 从东财历史报表整段取回。500 个交易日全量跑约 3 分钟，产出约 0.75 MB。

**能回填的**：七大指数价格与涨跌幅、量比、全 A 涨跌家数分布、上涨成交额占比、TRIN、涨跌停家数、国债指数及 20 日方向、中美 10Y 与利差、期权 PCR（中金所股指期权，499/500 天）、USDCNH 与 20 日变化、GC007 与 20 日走势。

**回填不了的**（这几项没有免费历史源，历史页显示“待录”，不参与判定）：

| 指标 | 原因 |
|---|---|
| 沪深300 PE 与 PE 分位 | 东财指数估值报表已下线；腾讯只给当日值 |
| IF 主连基差 | 新浪期货只给当日，历史需付费源 |

**单独补某一块**：

```bash
python scripts/backfill.py --pcr-only   # 只补期权 PCR
python scripts/backfill.py --fx-only    # 只补 USDCNH
python scripts/backfill.py --gc-only    # 只补 GC007

```

**口径提示**：回填的成交额用「成交量 × 当日均价」估算（日 K 没有成交额字段），与真实成交额有百分之几的偏差；上涨占比、TRIN 这类比值指标受影响很小。页面顶部会标「历史 · 日期 · 回填」，鼠标悬停有说明。

## 本地跑

```bash
python scripts/fetch_all.py
python -m http.server 8000   # 然后打开 http://localhost:8000
```

注意：页面通过 `fetch('./data/latest.json')` 读数据，必须用 http 打开；直接双击 `index.html`（file://）会在浏览器里被拦，此时自动退回内嵌快照。

## 部署

1. 推到 GitHub 仓库的 `main` 分支。
2. Settings → Pages → Source 选 `Deploy from a branch`，分支 `main`、目录 `/`。
3. Settings → Actions → General，确认 Workflow permissions 是 `Read and write`（默认即可，workflow 里已声明 `contents: write`）。
4. 想立刻验证抓取：Actions → update-market-data → Run workflow。

免费账号的 Pages 需要仓库是 **public**；想放私有仓库又用 Pages，可以换 Cloudflare Pages。

## 免责

按公开内容复刻的研究工具，指标口径与原博主并不完全一致，不构成任何投资建议。