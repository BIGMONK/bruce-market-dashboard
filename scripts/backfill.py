# -*- coding: utf-8 -*-
"""
布鲁斯三层行情看板 · 历史数据回填

用法：
    python scripts/backfill.py --days 250           # 回填最近 250 个交易日
    python scripts/backfill.py --days 250 --overwrite   # 覆盖已存在的历史文件

原理：
    1. 逐股拉腾讯日线（每只一次请求，带前后收盘可算涨跌幅），在全市场层面聚合出
       每日的上涨/下跌/平盘家数、涨跌成交额、TRIN、涨跌停家数 —— 这就是结构层要用的宽度。
    2. 指数、国债指数用腾讯日线还原价格与量比。
    3. 中美国债 10Y 与利差从东财数据中心的历史报表整段取回。
    4. 输出格式与 fetch_all.py 完全一致，页面换个日期即可回看。

已知局限（页面上会标注“回填”）：
    - 成交额用「成交量 × 当日均价」估算，与真实成交额有百分之几的偏差；
    - 腾讯逐股日线没有成交额字段，所以指数层面的「成交额/20日均额」留空，
      宽度里的成交额占比与 TRIN 用的是估算值；
    - 沪深300 PE、期权 PCR、IF 基差、USDCNH 都没有可靠的历史免费源，留空，
      对应条目在历史页显示“待录”，不参与判定。
"""
import urllib.request, json, ssl, time, sys, os, glob, argparse
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
HIST = os.path.join(DATA, "history")
os.makedirs(HIST, exist_ok=True)

HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Referer": "https://gu.qq.com/",
}
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

IDX = [("sh000001", "000001", "上证指数"), ("sh000300", "000300", "沪深300"),
       ("sh000852", "000852", "中证1000"), ("sz399006", "399006", "创业板指"),
       ("sh000688", "000688", "科创50"), ("sh000016", "000016", "上证50"),
       ("bj899050", "899050", "北证50")]


def get(url, ref=None, tries=3, timeout=20, enc="utf-8"):
    h = dict(HDR)
    if ref:
        h["Referer"] = ref
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h),
                                        timeout=timeout, context=CTX) as r:
                b = r.read()
            return b.decode(enc, "ignore")
        except Exception as e:
            last = e
            time.sleep(0.4 + 0.6 * i)
    raise last


def kline_sina(sym, n):
    """新浪日 K（个股与指数都支持），volume 单位为股"""
    u = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
         "CN_MarketData.getKLineData?symbol=%s&scale=240&ma=no&datalen=%d" % (sym, n))
    t = get(u, ref="https://finance.sina.com.cn", enc="utf-8")
    arr = json.loads(t) if t.strip().startswith("[") else []
    out = []
    for x in arr:
        try:
            out.append({"d": x["day"], "o": float(x["open"]), "c": float(x["close"]),
                        "h": float(x["high"]), "l": float(x["low"]),
                        "v": float(x.get("volume") or 0)})
        except Exception:
            continue
    return out


def kline_tencent(sym, n):
    """腾讯日线：[date, open, close, high, low, volume]，volume 单位为手"""
    u = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s,day,,,%d,"
         % (sym, n))
    j = json.loads(get(u))
    node = (j.get("data") or {}).get(sym) or {}
    arr = node.get("day") or node.get("qfqday") or []
    out = []
    for r in arr:
        try:
            out.append({"d": r[0], "o": float(r[1]), "c": float(r[2]),
                        "h": float(r[3]), "l": float(r[4]),
                        "v": (float(r[5]) if len(r) > 5 and r[5] not in ("", None) else 0.0) * 100})
        except Exception:
            continue
    return out


def kline(sym, n):
    """新浪优先（腾讯在批量抓取时容易 501 限流），失败再退腾讯。volume 统一换算成股。"""
    try:
        a = kline_sina(sym, n)
        if len(a) >= 15:
            return a
    except Exception:
        pass
    try:
        return kline_tencent(sym, n)
    except Exception:
        return []


def stock_list():
    """新浪全A代码表，去掉北交所，与 fetch_all.py 的宽度口径保持一致"""
    total = int(str(get("https://vip.stock.finance.sina.com.cn/quotes_service/api/"
                        "json_v2.php/Market_Center.getHQNodeStockCount?node=hs_a",
                        ref="https://finance.sina.com.cn")).strip().strip('"'))
    pages = (total + 99) // 100

    def pg(p):
        u = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
             "Market_Center.getHQNodeData?page=%d&num=100&sort=symbol&asc=1"
             "&node=hs_a&symbol=&_s_r_a=page" % p)
        try:
            s = get(u, ref="https://finance.sina.com.cn", enc="gbk")
            if s.strip().startswith("["):
                return json.loads(s)
        except Exception:
            pass
        return []

    rows = []
    with ThreadPoolExecutor(max_workers=5) as ex:
        for d in ex.map(pg, range(1, pages + 1)):
            rows.extend(d)
    seen, out = set(), []
    for r in rows:
        k = str(r.get("symbol") or r.get("code") or "")
        if not k.lower().startswith(("sh", "sz")) or k in seen:
            continue
        seen.add(k)
        out.append(k)
    return out


def load_yields(n=600):
    """东财中美国债收益率历史：一次取 n 条，构造 date -> (cn, us)"""
    u = ("https://datacenter-web.eastmoney.com/api/data/v1/get?columns=ALL"
         "&pageSize=%d&sortColumns=SOLAR_DATE&sortTypes=-1"
         "&reportName=RPTA_WEB_TREASURYYIELD" % n)
    h = dict(HDR)
    h["Referer"] = "https://data.eastmoney.com/"
    with urllib.request.urlopen(urllib.request.Request(u, headers=h),
                                timeout=25, context=CTX) as r:
        j = json.loads(r.read().decode("utf-8", "ignore"))
    rows = ((j.get("result") or {}).get("data")) or []
    cn, us = {}, {}
    for x in rows:
        d = str(x.get("SOLAR_DATE") or "")[:10]
        if not d:
            continue
        if isinstance(x.get("EMM00166466"), (int, float)):
            cn[d] = float(x["EMM00166466"])
        if isinstance(x.get("EMG00001310"), (int, float)):
            us[d] = float(x["EMG00001310"])
    return cn, us


def xget(url, timeout=15):
    h = dict(HDR)
    h["Referer"] = "http://www.cffex.com.cn/"
    with urllib.request.urlopen(urllib.request.Request(url, headers=h),
                                timeout=timeout, context=CTX) as r:
        return r.read().decode("utf-8", "ignore")


def pcr_of(ds):
    """中金所股指期权（HO/IO/MO）认沽/认购成交量比"""
    import re
    y, m, d = ds.split("-")
    u = "http://www.cffex.com.cn/sj/hqsj/rtj/%s%s/%s/index.xml" % (y, m, d)
    try:
        t = xget(u)
    except Exception:
        return None
    if "<dailydata" not in t:
        return None
    ids = re.findall(r"<instrumentid>([^<]+)</instrumentid>", t)
    vols = re.findall(r"<volume>([^<]+)</volume>", t)
    ois = re.findall(r"<openinterest>([^<]+)</openinterest>", t)
    if not ids or len(ids) != len(vols) or len(ids) != len(ois):
        return None
    cv = pv = co = po = 0.0
    for i, v, o in zip(ids, vols, ois):
        if not i.split("-")[0].startswith(("HO", "IO", "MO")):
            continue
        try:
            v = float(v)
            o = float(o)
        except Exception:
            continue
        if "-C-" in i:
            cv += v
            co += o
        elif "-P-" in i:
            pv += v
            po += o
    if cv <= 0:
        return None
    return {"date": ds, "vol": round(pv / cv, 3),
            "oi": round(po / co, 3) if co else None,
            "callVol": int(cv), "putVol": int(pv)}


def fill_pcr():
    """只给已有历史文件补 pcr 字段，不动其它数据"""
    files = sorted(glob.glob(os.path.join(HIST, "*.json")))
    dates = [os.path.basename(f)[:-5] for f in files
             if len(os.path.basename(f)) == len("2000-01-01.json")]
    print("  待补 %d 个交易日" % len(dates))
    got = {}
    done = 0
    with ThreadPoolExecutor(max_workers=6) as ex:
        for ds, r in zip(dates, ex.map(pcr_of, dates)):
            done += 1
            if r:
                got[ds] = r
            if done % 100 == 0:
                print("    %d/%d 已取到 %d" % (done, len(dates), len(got)))
    n = 0
    for ds, r in got.items():
        f = os.path.join(HIST, ds + ".json")
        try:
            with open(f, encoding="utf-8") as fh:
                rec = json.load(fh)
        except Exception:
            continue
        rec["pcr"] = r
        with open(f, "w", encoding="utf-8") as fh:
            json.dump(rec, fh, ensure_ascii=False, separators=(",", ":"))
        n += 1
    print("  写入 PCR %d / %d" % (n, len(dates)))


def cnh_map():
    """新浪外汇日 K：date -> 收盘"""
    u = ("https://vip.stock.finance.sina.com.cn/forex/api/jsonp.php/"
         "var%20_fx_susdcnh=/NewForexService.getDayKLine?symbol=fx_susdcnh")
    t = get(u, ref="https://finance.sina.com.cn", enc="gbk")
    body = t.split('("', 1)[1].split('")', 1)[0]
    out = {}
    for x in body.split("|"):
        p = x.split(",")
        if len(p) > 2 and p[0]:
            try:
                out[p[0]] = float(p[2])
            except Exception:
                pass
    return out


def fill_fx():
    """给已有历史文件补 USDCNH 与 20 日变化"""
    import bisect
    m = cnh_map()
    keys = sorted(m)
    if not keys:
        print("  汇率历史取不到")
        return
    print("  汇率 %d 条 %s~%s" % (len(keys), keys[0], keys[-1]))
    files = sorted(glob.glob(os.path.join(HIST, "*.json")))
    dates = [os.path.basename(f)[:-5] for f in files
             if len(os.path.basename(f)) == len("2000-01-01.json")]
    n = 0
    for ds in dates:
        i = bisect.bisect_right(keys, ds) - 1
        if i < 0:
            continue
        val = round(m[keys[i]], 4)
        rec = {"value": val, "date": keys[i]}
        if i >= 20:
            prev = m[keys[i - 20]]
            rec["chg20"] = round((val - prev) / prev * 100, 2)
        f = os.path.join(HIST, ds + ".json")
        try:
            with open(f, encoding="utf-8") as fh:
                obj = json.load(fh)
        except Exception:
            continue
        obj["usdcnh"] = rec
        lo = max(0, i - 19)
        obj.setdefault("spark", {})
        obj["spark"]["cnh"] = [round(m[k], 4) for k in keys[lo:i + 1]]
        with open(f, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, separators=(",", ":"))
        n += 1
    print("  写入汇率 %d / %d" % (n, len(dates)))


def fill_gc():
    """给已有历史文件补 GC007（7 天国债逆回购）与曲线"""
    import bisect
    kl = kline_sina("sh204007", 600)
    m = {x["d"]: x["c"] for x in kl}
    keys = sorted(m)
    if not keys:
        print("  GC007 历史取不到")
        return
    print("  GC007 %d 条 %s~%s" % (len(keys), keys[0], keys[-1]))
    files = sorted(glob.glob(os.path.join(HIST, "*.json")))
    dates = [os.path.basename(f)[:-5] for f in files
             if len(os.path.basename(f)) == len("2000-01-01.json")]
    n = 0
    for ds in dates:
        i = bisect.bisect_right(keys, ds) - 1
        if i < 0:
            continue
        f = os.path.join(HIST, ds + ".json")
        try:
            with open(f, encoding="utf-8") as fh:
                obj = json.load(fh)
        except Exception:
            continue
        obj["gc007"] = {"value": m[keys[i]], "date": keys[i]}
        lo = max(0, i - 19)
        obj.setdefault("spark", {})
        obj["spark"]["gc"] = [m[k] for k in keys[lo:i + 1]]
        with open(f, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, separators=(",", ":"))
        n += 1
    print("  写入 GC007 %d / %d" % (n, len(dates)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=250)
    ap.add_argument("--overwrite", action="store_true")
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--limit", type=int, default=0, help="调试用：只抓前 N 只股票")
    ap.add_argument("--pcr-only", action="store_true",
                    help="只给已有历史文件补期权 PCR，不重跑宽度")
    ap.add_argument("--fx-only", action="store_true",
                    help="只给已有历史文件补 USDCNH，不重跑宽度")
    ap.add_argument("--gc-only", action="store_true",
                    help="只给已有历史文件补 GC007，不重跑宽度")
    args = ap.parse_args()

    if args.pcr_only:
        print("[pcr] 给已有历史文件补中金所股指期权 PCR ...")
        fill_pcr()
        return
    if args.fx_only:
        print("[fx] 给已有历史文件补 USDCNH ...")
        fill_fx()
        return
    if args.gc_only:
        print("[gc] 给已有历史文件补 GC007 ...")
        fill_gc()
        return
    need = args.days + 40          # 多拉 40 天，保证量比/20日窗口有前值

    t0 = time.time()
    print("[1/4] 指数与国债指数日线 ...")
    idx_ser = {}
    for sym, code, name in IDX:
        try:
            kl = kline(sym, need)
            idx_ser[code] = kl
            print("   %s %s %d 根 %s~%s" % (code, name, len(kl),
                  kl[0]["d"] if kl else "-", kl[-1]["d"] if kl else "-"))
        except Exception as e:
            print("   ! %s %s" % (code, e), file=sys.stderr)
    bond_ser = []
    try:
        bond_ser = kline("sh000012", need)
        print("   国债指数 %d 根" % len(bond_ser))
    except Exception as e:
        print("   ! 国债指数 %s" % e, file=sys.stderr)

    base = idx_ser.get("000300") or []
    if not base:
        print("沪深300 日线拿不到，终止", file=sys.stderr)
        sys.exit(1)
    trade_dates = [x["d"] for x in base][-args.days:]
    dset = set(trade_dates)
    print("   交易日 %s ~ %s，共 %d 个" % (trade_dates[0], trade_dates[-1], len(trade_dates)))

    print("[2/4] 中美国债收益率历史 ...")
    try:
        cn10, us10 = load_yields(max(600, args.days * 2))
        print("   中国 %d 条 / 美国 %d 条" % (len(cn10), len(us10)))
    except Exception as e:
        cn10, us10 = {}, {}
        print("   ! 收益率取回失败：%s" % e, file=sys.stderr)

    print("[3/4] 逐股日线聚合全市场宽度 ...")
    syms = stock_list()
    if args.limit:
        syms = syms[:args.limit]
    print("   沪深股票 %d 只，开始抓取（约 3-5 分钟）" % len(syms))

    stat = defaultdict(lambda: {"up": 0, "dn": 0, "fl": 0, "ua": 0.0, "da": 0.0,
                                "ta": 0.0, "zt": 0, "dt": 0, "n": 0})

    def one(sym):
        try:
            return sym, kline(sym, need)
        except Exception:
            return sym, []

    done = 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for sym, arr in ex.map(one, syms):
            done += 1
            if done % 500 == 0:
                print("   %d/%d  %.0fs" % (done, len(syms), time.time() - t0))
            if len(arr) < 2:
                continue
            for i in range(1, len(arr)):
                d = arr[i]["d"]
                if d not in dset:
                    continue
                prev, cur = arr[i - 1]["c"], arr[i]["c"]
                if prev <= 0:
                    continue
                pct = (cur - prev) / prev * 100
                vol = arr[i]["v"]
                avg = (arr[i]["o"] + arr[i]["h"] + arr[i]["l"] + arr[i]["c"]) / 4
                amt = vol * avg / 1e8               # 亿元（成交量单位已统一为股）
                s = stat[d]
                s["n"] += 1
                s["ta"] += amt
                if pct > 0.0001:
                    s["up"] += 1
                    s["ua"] += amt
                elif pct < -0.0001:
                    s["dn"] += 1
                    s["da"] += amt
                else:
                    s["fl"] += 1
                if pct >= 9.8:
                    s["zt"] += 1
                elif pct <= -9.8:
                    s["dt"] += 1
    print("   聚合完成，%.0fs，有效交易日 %d" % (time.time() - t0, len(stat)))

    print("[4/4] 写历史快照 ...")

    pcr_map = {}
    try:
        with ThreadPoolExecutor(max_workers=6) as ex:
            for ds, r in zip(trade_dates, ex.map(pcr_of, trade_dates)):
                if r:
                    pcr_map[ds] = r
        print("   期权 PCR %d/%d 天" % (len(pcr_map), len(trade_dates)))
    except Exception as e:
        print("   ! PCR 取回失败：%s" % e, file=sys.stderr)

    def pct_of(kl, i):
        if i <= 0:
            return 0.0
        prev, cur = kl[i - 1]["c"], kl[i]["c"]
        return round((cur - prev) / prev * 100, 2) if prev else 0.0

    def day_liangbi(kl, i):
        if i < 20:
            return None
        seg = [x["v"] for x in kl[i - 20:i]]
        ma = sum(seg) / len(seg)
        return round(kl[i]["v"] / ma, 2) if ma else None

    idx_pos = {}
    for code, kl in idx_ser.items():
        idx_pos[code] = {x["d"]: i for i, x in enumerate(kl)}
    bond_pos = {x["d"]: i for i, x in enumerate(bond_ser)}

    wrote = skipped = 0
    for di, d in enumerate(trade_dates):
        fpath = os.path.join(HIST, d + ".json")
        if os.path.exists(fpath) and not args.overwrite:
            skipped += 1
            continue

        indices = []
        for sym, code, name in IDX:
            kl = idx_ser.get(code) or []
            i = idx_pos.get(code, {}).get(d)
            if i is None:
                indices.append({"code": code, "name": name, "price": None, "pct": None,
                                "amt": None, "ma20amt": None, "liangbi": None})
                continue
            indices.append({"code": code, "name": name,
                            "price": round(kl[i]["c"], 2), "pct": pct_of(kl, i),
                            "amt": None, "ma20amt": None,
                            "liangbi": day_liangbi(kl, i)})

        s = stat.get(d)
        if s and s["n"] > 100:
            trin = (s["up"] / max(s["dn"], 1)) / max(s["ua"] / max(s["da"], 1e-9), 1e-9)
            breadth = {
                "total": s["n"], "up": s["up"], "down": s["dn"], "flat": s["fl"],
                "upRatio": round(s["up"] / max(s["n"], 1), 4),
                "upAmt": round(s["ua"], 1), "downAmt": round(s["da"], 1),
                "upAmtRatio": round(s["ua"] / max(s["ta"], 1e-9), 4),
                "amtAll": round(s["ta"], 1), "trin": round(trin, 3),
                "zt": s["zt"], "dt": s["dt"],
            }
        else:
            breadth = None

        bond = None
        bi = bond_pos.get(d)
        if bi is not None and bi >= 20:
            bond = {"level": round(bond_ser[bi]["c"], 2),
                    "chg20": round((bond_ser[bi]["c"] / bond_ser[bi - 20]["c"] - 1) * 100, 3)}

        ys = None
        if d in cn10:
            usd = max([x for x in us10 if x <= d], default=None)
            ys = {"date": d, "cn10y": cn10[d],
                  "us10y": us10.get(usd) if usd else None, "usDate": usd}
            if ys["us10y"] is not None:
                ys["spreadBp"] = round((ys["cn10y"] - ys["us10y"]) * 100, 1)

        hs = idx_pos.get("000300", {}).get(d)
        spark = {"hs300": [], "bond": [], "cnh": []}
        if hs is not None:
            spark["hs300"] = [round(x["c"], 2) for x in base[max(0, hs - 19):hs + 1]]
        if bi is not None:
            spark["bond"] = [round(x["c"], 2) for x in bond_ser[max(0, bi - 19):bi + 1]]

        rec = {
            "ts": d + " 15:10:00",
            "src": "backfill",
            "tradeDate": d,
            "indices": indices,
            "breadth": breadth,
            "if": None,
            "usdcnh": None,
            "bond": bond,
            "hs300pe": None,
            "pePct": None,
            "peSamples": 0,
            "erp": None,
            "gc007": None,
            "yields": ys,
            "pcr": pcr_map.get(d),
            "spark": spark,
            "stale": ["backfill"],
        }
        with open(fpath, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, separators=(",", ":"))
        wrote += 1

    print("   写入 %d 个，跳过已存在 %d 个" % (wrote, skipped))

    dates = sorted({os.path.basename(f)[:-5] for f in glob.glob(os.path.join(HIST, "*.json"))
                    if len(os.path.basename(f)) == len("2000-01-01.json")}, reverse=True)
    with open(os.path.join(DATA, "index.json"), "w", encoding="utf-8") as f:
        json.dump({"latest": dates[0] if dates else None, "dates": dates,
                   "count": len(dates)}, f, ensure_ascii=False, separators=(",", ":"))
    print("   日期清单 %d 个，最新 %s" % (len(dates), dates[0] if dates else "-"))
    print("完成，总耗时 %.0fs" % (time.time() - t0))


if __name__ == "__main__":
    main()