# 布鲁斯三层行情看板

把抖音博主「布鲁斯的金融宝藏」的「交易系统公开分享」三讲（环境层 / 结构层 / 波动层）做成一个可以每天自动跑起来的行情看板。

- 页面：单文件 `index.html`，纯静态，GitHub Pages 直接托管
- 数据：GitHub Actions 每个交易日收盘后抓取，写进 `data/latest.json` 并按日归档
- 判断：环境不紧 ＋ 结构不偏空 ＋ 波动层 ≥2 票看多且无反对票、连续 2 天 → 次日开盘执行

## 目录

```
index.html                     看板（内嵌一份兜底快照，远端数据加载失败时仍可打开）
scripts/fetch_all.py           抓取脚本（只用标准库，零依赖）
data/latest.json               最新一份数据（页面默认读这个）
data/index.json                可用历史日期清单（驱动顶部的日期选择器）
data/history/YYYY-MM-DD.json   按交易日归档，同时充当 PE 历史分位的样本库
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
| USDCNH | 东财 `133.USDCNH` | 取 20 日变化 |
| IF 主连基差 | 新浪 `nf_IF0` | |
| GC007 | 新浪 `sh204007` | 代理 DR007 |
| 期权 PCR | **手填** | 交易所合约明细接口不稳定，保留人工录入 |

抓不到某一块时不会把好数据冲掉：脚本会沿用上一份 `latest.json` 的值，并在 `stale` 字段里标记，页面顶部显示“宽度/汇率 沿用前值”。

## 三个口径说明

1. **ERP（股债收益差）** = 沪深300 盈利收益率（1/PE）− 中国 10Y 国债收益率。≥5% 偏多、≤3.5% 偏空，这是经验阈值，不是原作者公布的参数。
2. **PE 历史分位** 由 `data/history/` 自己攒，满 60 个交易日才显示；样本不足时页面显示“样本 N/60 天”，不参与打分。
3. **TRIN** 用当日全 A 涨跌家数与涨跌成交额现算，与行情软件里的阿姆氏指标口径可能有差异。

## 回看历史

右上角日期选择器列出 `data/index.json` 里的全部可用交易日（默认“最新”）。选中某一天会加载 `data/history/<日期>.json`，重新计算三层判定。

- 回看时“连续 2 天”用真实的上一交易日文件判断，不依赖浏览器里攒的日志；
- 回看时“刷新行情 / 重算宽度”会禁用，避免把实时数据混进历史视图；
- 只有停留在“最新”时才会把当天结论写进本机日志。

要回看更早的日期，需要仓库里已经有对应的 `data/history/` 文件——数据是从接入那天开始攒的。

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