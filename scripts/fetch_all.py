# -*- coding: utf-8 -*-
"""
布鲁斯三层行情看板 · 数据抓取

用法：python scripts/fetch_all.py
输出：data/latest.json + data/history/<交易日>.json

稳健性设计
1. 多源降级：指数优先腾讯（最稳），东财兜底；国债指数用腾讯 ifzq 兜底。
2. 缺项不写空：某一块抓不到时沿用上一份 latest.json 的值，并打 stale 标记，
   页面会显示“该块为 X 日数据”，不会把好数据冲掉。
3. 只有指数一个都拿不到（且没有历史可沿用）才 exit 1，让 Action 失败报警。
4. PE 历史分位靠 history 目录自己攒，样本 <60 时返回 null。
"""
import urllib.request, json, ssl, time, sys, os, glob, datetime, random
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
HIST = os.path.join(DATA, "history")
LATEST = os.path.join(DATA, "latest.json")
os.makedirs(HIST, exist_ok=True)

HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Referer": "https://quote.eastmoney.com/",
}
try:
    CTX = ssl.create_default_context()
except Exception:
    CTX = ssl._create_unverified_context()

# 上一份数据（用于缺项沿用）
PREV = {}
if os.path.exists(LATEST):
    try:
        with open(LATEST, encoding="utf-8") as f:
            PREV = json.load(f)
    except Exception:
        PREV = {}

stale = []


def jget(url, ref=None, tries=4, timeout=20):
    h = dict(HDR)
    if ref:
        h["Referer"] = ref
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
                b = r.read()
            for enc in ("utf-8", "gbk"):
                try:
                    return json.loads(b.decode(enc))
                except Exception:
                    pass
            return json.loads(b.decode("utf-8", "ignore"))
        except Exception as e:
            last = e
            time.sleep(1.2 + i * 1.8)
    raise last


def sget(url, ref="https://finance.sina.com.cn", tries=3, timeout=20):
    h = dict(HDR)
    h["Referer"] = ref
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
                b = r.read()
            for enc in ("gbk", "utf-8"):
                try:
                    return b.decode(enc)
                except Exception:
                    pass
            return b.decode("utf-8", "ignore")
        except Exception as e:
            last = e
            time.sleep(1.0 + i * 1.2)
    raise last


def safe(name, fn, default=None):
    try:
        return fn()
    except Exception as e:
        print("  ! %s: %s %s" % (name, type(e).__name__, str(e)[:90]), file=sys.stderr)
        return default


out = {}
out["ts"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

IDX = [("sh000001", "000001", "上证指数"), ("sh000300", "000300", "沪深300"),
       ("sh000852", "000852", "中证1000"), ("sz399006", "399006", "创业板指"),
       ("sh000688", "000688", "科创50"), ("sh000016", "000016", "上证50"),
       ("bj899050", "899050", "北证50")]


# ---------- 1. 指数（腾讯优先） ----------
def idx_tencent():
    q = ",".join(x[0] for x in IDX)
    t = sget("https://qt.gtimg.cn/q=" + q, "https://gu.qq.com/")
    res = []
    for line in t.split(";"):
        if '="' not in line:
            continue
        body = line.split('="')[1].strip('"\n ')
        a = body.split("~")
        if len(a) < 40:
            continue
        code = a[2]
        name = next((n for _s, c, n in IDX if c == code), None)
        if not name:
            continue
        res.append({"code": code, "name": name, "price": float(a[3]),
                    "pct": float(a[32]), "amt": round(float(a[37]) / 1e4, 1)})
    order = {c: i for i, (_s, c, _n) in enumerate(IDX)}
    res.sort(key=lambda x: order.get(x["code"], 99))
    return res or None


def idx_eastmoney():
    u = ("https://push2.eastmoney.com/api/qt/ulist.np/get?fltt=2&secids="
         + ",".join(("0." if s.startswith("sz") or s.startswith("bj") else "1.") + c
                    for s, c, _n in IDX)
         + "&fields=f2,f3,f4,f6,f12,f14")
    q = jget(u)
    m = {x["f12"]: x for x in q["data"]["diff"]}
    res = []
    for _s, code, _n in IDX:
        x = m.get(code)
        if not x or not isinstance(x.get("f2"), (int, float)):
            continue
        res.append({"code": code, "name": x["f14"], "price": x["f2"],
                    "pct": x["f3"], "amt": round(x["f6"] / 1e8, 1)})
    return res or None


def tencent_kline(symbol, lmt=60):
    u = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s,day,,,%d,"
         % (symbol, lmt))
    d = jget(u)
    node = (d.get("data") or {}).get(symbol) or {}
    arr = node.get("day") or node.get("qfqday") or []
    return [{"d": r[0], "c": float(r[2]),
             "vol": float(r[5]) if len(r) > 5 and r[5] not in ("", None) else 0.0}
            for r in arr]


def sina_kline(symbol, lmt=60):
    """新浪日 K 兜底（腾讯对机房 IP 常返回 501）"""
    u = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
         "CN_MarketData.getKLineData?symbol=%s&scale=240&ma=no&datalen=%d"
         % (symbol, lmt))
    h = dict(HDR)
    h["Referer"] = "https://finance.sina.com.cn"
    with urllib.request.urlopen(urllib.request.Request(u, headers=h),
                                timeout=20, context=CTX) as r:
        t = r.read().decode("utf-8", "ignore")
    arr = json.loads(t) if t.strip().startswith("[") else []
    return [{"d": x["day"], "c": float(x["close"]),
             "vol": float(x.get("volume") or 0)} for x in arr]


def em_kline(secid, lmt=60):
    u = (f"https://push2his.eastmoney.com/api/qt/stock/kline/get?secid={secid}"
         f"&fields1=f1,f2,f3&fields2=f51,f53,f57&klt=101&fqt=1&lmt={lmt}&end=20500101")
    d = jget(u)
    ks = d["data"]["klines"] if d.get("data") else []
    return [{"d": p[0], "c": float(p[1]), "amt": float(p[2])}
            for p in (k.split(",") for k in ks)]


indices = safe("indices/tencent", idx_tencent) or safe("indices/eastmoney", idx_eastmoney)

if not indices:
    if PREV.get("indices"):
        indices = PREV["indices"]
        stale.append("indices")
        print("  指数全部失败，沿用上一份 %s" % PREV.get("tradeDate"), file=sys.stderr)
    else:
        print("指数一个都没取到且无历史可沿用，放弃写入", file=sys.stderr)
        sys.exit(1)

# 量比：同一条 K 线序列内自比（今日 / 前 20 日均），避免实时字段与历史口径不一致
for it in indices:
    sym = next((s for s, c, _n in IDX if c == it["code"]), None)
    kl = []
    if sym:
        kl = safe("kline10/" + sym, lambda sym=sym: tencent_kline(sym, 60), []) or []
        if not kl:
            kl = safe("klinesina/" + sym, lambda sym=sym: sina_kline(sym, 60), []) or []
    if not kl:
        kl = safe("klineem/" + it["code"],
                  lambda c=it["code"]: em_kline(("0." if c in ("399006", "899050") else "1.") + c, 60),
                  []) or []
    key = "amt" if kl and "amt" in kl[0] else ("vol" if kl and "vol" in kl[0] else None)
    if len(kl) > 21 and key:
        base = [x[key] for x in kl[-21:-1] if x.get(key)]
        ma = sum(base) / len(base) if base else 0
        today = kl[-1].get(key) or 0
        it["ma20amt"] = round(ma / 1e8, 1) if key == "amt" else None
        it["liangbi"] = round(today / ma, 2) if ma and today else None
        it["hist"] = kl[-40:]
    else:
        it.setdefault("ma20amt", None)
        it.setdefault("liangbi", None)
        it["hist"] = []

out["indices"] = indices

# ---------- 2. 交易日 ----------
kl300 = safe("kline300", lambda: em_kline("1.000300", 3), []) or \
        safe("kline300t", lambda: tencent_kline("sh000300", 3), []) or \
        safe("kline300s", lambda: sina_kline("sh000300", 3), [])
out["tradeDate"] = (kl300[-1]["d"] if kl300 else
                    PREV.get("tradeDate") or datetime.date.today().isoformat())

# ---------- 3. 全市场宽度 ----------
FS = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"


def page(pn):
    u = (f"https://push2.eastmoney.com/api/qt/clist/get?pn={pn}&pz=100&po=0&np=1"
         f"&fltt=2&invt=2&fid=f3&fs={FS}&fields=f2,f3,f6,f12")
    for attempt in range(3):
        try:
            d = jget(u, tries=1, timeout=8)
            if d.get("data") and d["data"].get("diff"):
                return d["data"]
        except Exception:
            pass
        time.sleep(0.4 + 0.4 * attempt)
    return None


def calc_breadth(rows, kp, ka):
    """rows 为逐股记录，kp/ka 为涨跌幅、成交额字段名（成交额单位：元）"""
    def n(v):
        return isinstance(v, (int, float))

    def f(v):
        try:
            return float(v)
        except Exception:
            return None

    up = [r for r in rows if f(r.get(kp)) is not None and f(r.get(kp)) > 0]
    dn = [r for r in rows if f(r.get(kp)) is not None and f(r.get(kp)) < 0]
    fl = [r for r in rows if f(r.get(kp)) is not None and f(r.get(kp)) == 0]
    ua = sum(f(r.get(ka)) or 0 for r in up)
    da = sum(f(r.get(ka)) or 0 for r in dn)
    allamt = sum(f(r.get(ka)) or 0 for r in rows)
    trin = (len(up) / max(len(dn), 1)) / max(ua / max(da, 1), 1e-9)
    return {
        "total": len(rows), "up": len(up), "down": len(dn), "flat": len(fl),
        "upRatio": round(len(up) / max(len(rows), 1), 4),
        "upAmt": round(ua / 1e8, 1), "downAmt": round(da / 1e8, 1),
        "upAmtRatio": round(ua / max(allamt, 1e-9), 4),
        "amtAll": round(allamt / 1e8, 1),
        "trin": round(trin, 3),
        "zt": len([r for r in rows if (f(r.get(kp)) or 0) >= 9.8]),
        "dt": len([r for r in rows if (f(r.get(kp)) or 0) <= -9.8]),
    }


def breadth_eastmoney():
    """东财对云机房 IP 常直接断连，这里给总时长设上限，超时立刻交给新浪兜底"""
    from concurrent.futures import as_completed
    t0 = time.time()
    first = page(1)
    if not first:
        return None
    total = first["total"]
    pages = (total + 99) // 100
    rows = list(first["diff"])
    got = {1}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(page, p): p for p in range(2, pages + 1)}
        try:
            for fu in as_completed(futs, timeout=90):
                p = futs[fu]
                d = fu.result()
                if d:
                    rows.extend(d["diff"])
                    got.add(p)
        except Exception:
            print("  东财分页超时，已拿到 %d/%d 页" % (len(got), pages), file=sys.stderr)
            for fu in futs:
                fu.cancel()
    if len(got) < pages * 0.95:
        print("  东财宽度只拿到 %d/%d 页" % (len(got), pages), file=sys.stderr)
        return None
    print("  东财宽度 %d 页耗时 %.1fs" % (pages, time.time() - t0), file=sys.stderr)
    return calc_breadth(rows, "f3", "f6")


def breadth_sina():
    """备用源：新浪全A列表。东财 push2 对云机房 IP 常常直接断连，Actions 上就靠这个兜底。"""
    total = int(str(sget(
        "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
        "Market_Center.getHQNodeStockCount?node=hs_a", ref="https://finance.sina.com.cn")).strip().strip('"'))
    pages = (total + 99) // 100

    def pg(p):
        u = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
             "Market_Center.getHQNodeData?page=%d&num=100&sort=symbol&asc=1"
             "&node=hs_a&symbol=&_s_r_a=page" % p)
        for i in range(4):
            try:
                s = sget(u, ref="https://finance.sina.com.cn")
                if s.strip().startswith("["):
                    return json.loads(s)
            except Exception:
                pass
            time.sleep(0.4 + 0.6 * i)
        return None

    rows, got = [], 0
    with ThreadPoolExecutor(max_workers=5) as ex:
        for d in ex.map(pg, range(1, pages + 1)):
            if d:
                rows.extend(d)
                got += 1
    if got < pages * 0.95:
        print("  新浪宽度只拿到 %d/%d 页" % (got, pages), file=sys.stderr)
        return None
    seen, uniq = set(), []
    for r in rows:
        k = r.get("symbol") or r.get("code")
        if not k or k in seen:
            continue
        if not str(k).lower().startswith(("sh", "sz")):
            continue          # 去掉北交所，跟东财口径对齐
        seen.add(k)
        uniq.append(r)
    return calc_breadth(uniq, "changepercent", "amount")


br = safe("breadth/eastmoney", breadth_eastmoney) or safe("breadth/sina", breadth_sina)
if not br:
    br = PREV.get("breadth")
    stale.append("breadth")
    print("  宽度失败，沿用上一份（可能为空）", file=sys.stderr)
out["breadth"] = br

# ---------- 4. 股指期货 IF 主力 ----------
def fetch_if():
    import re
    t = sget("https://hq.sinajs.cn/list=nf_IF0")
    seg = t.split('"')[1].split(",")
    dtxt = ""
    for i, s in enumerate(seg):
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s.strip()):
            dtxt = s.strip() + " " + (seg[i + 1].strip() if i + 1 < len(seg) else "")
            break
    last = float(seg[3])
    hs = [i for i in out["indices"] if i["code"] == "000300"][0]
    return {"open": float(seg[0]), "high": float(seg[1]), "low": float(seg[2]),
            "last": last, "time": dtxt,
            "basis": round(last - hs["price"], 2),
            "basisPct": round((last - hs["price"]) / hs["price"] * 100, 3)}


out["if"] = safe("if", fetch_if) or PREV.get("if")
if out["if"] is PREV.get("if") and out["if"]:
    stale.append("if")

# ---------- 5. USDCNH ----------
def fetch_cnh():
    # 主源：新浪外汇日 K（带历史，最稳）
    try:
        u = ("https://vip.stock.finance.sina.com.cn/forex/api/jsonp.php/"
             "var%20_fx_susdcnh=/NewForexService.getDayKLine?symbol=fx_susdcnh")
        t = sget(u, ref="https://finance.sina.com.cn")
        body = t.split('("', 1)[1].split('")', 1)[0]
        ser = []
        for x in body.split("|"):
            p = x.split(",")
            if len(p) > 2 and p[0]:
                try:
                    ser.append({"d": p[0], "c": float(p[2])})
                except Exception:
                    pass
        if len(ser) >= 2:
            res = {"value": round(ser[-1]["c"], 4), "hist": ser[-30:]}
            if len(ser) >= 21:
                a, b = ser[-21]["c"], ser[-1]["c"]
                res["chg20"] = round((b - a) / a * 100, 2)
            return res
    except Exception:
        pass
    try:
        kl = jget("https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=133.USDCNH"
                  "&fields1=f1&fields2=f51,f53&klt=101&fqt=1&lmt=30&end=20500101")
        ks = [k.split(",") for k in kl["data"]["klines"]]
        ser = [{"d": k[0], "c": float(k[1])} for k in ks]
        res = {"value": ser[-1]["c"], "hist": ser}
        if len(ser) >= 21:
            a, b = ser[-21]["c"], ser[-1]["c"]
            res["chg20"] = round((b - a) / a * 100, 2)
        return res
    except Exception:
        pass
    # 备用：新浪外汇实时
    t = sget("https://hq.sinajs.cn/list=fx_susdcnh")
    seg = t.split('"')[1].split(",")
    return {"value": round(float(seg[8]), 4)}


out["usdcnh"] = safe("usdcnh", fetch_cnh) or PREV.get("usdcnh")
if out["usdcnh"] is PREV.get("usdcnh") and out["usdcnh"]:
    stale.append("usdcnh")


def merge_cnh_history():
    """USDCNH 20 日变化用 history 目录自建序列；接口已给足历史时直接用"""
    cur = out.get("usdcnh") or {}
    if len(cur.get("hist") or []) >= 21:
        cur["hist"] = cur["hist"][-30:]
        out["usdcnh"] = cur
        return
    vals = []
    for f in sorted(glob.glob(os.path.join(HIST, "*.json"))):
        try:
            with open(f, encoding="utf-8") as fh:
                v = (json.load(fh).get("usdcnh") or {}).get("value")
            if isinstance(v, (int, float)) and v > 0:
                vals.append(v)
        except Exception:
            pass
    cur = out.get("usdcnh") or {}
    if isinstance(cur.get("value"), (int, float)) and cur["value"] > 0:
        if not vals or vals[-1] != cur["value"]:
            vals.append(cur["value"])
    if len(vals) >= 21:
        cur["chg20"] = round((vals[-1] - vals[-21]) / vals[-21] * 100, 2)
    cur["hist"] = [{"d": "", "c": x} for x in vals[-30:]]
    out["usdcnh"] = cur


merge_cnh_history()

# ---------- 6. 国债指数 ----------
def fetch_bond():
    kl = safe("bond-em", lambda: em_kline("1.000012", 90), []) or []
    if not kl:
        kl = safe("bond-tx", lambda: tencent_kline("sh000012", 90), []) or []
    if not kl:
        kl = safe("bond-sina", lambda: sina_kline("sh000012", 90), []) or []
    if len(kl) < 21:
        raise RuntimeError("insufficient")
    ser = [{"d": x["d"], "c": x["c"]} for x in kl]
    chg20 = round((ser[-1]["c"] - ser[-21]["c"]) / ser[-21]["c"] * 100, 3)
    return {"level": ser[-1]["c"], "chg20": chg20, "hist": ser[-40:]}


out["bond"] = safe("bond", fetch_bond) or PREV.get("bond")
if out["bond"] is PREV.get("bond") and out["bond"]:
    stale.append("bond")

# ---------- 7. 沪深300 PE ----------
def fetch_pe():
    t = sget("https://qt.gtimg.cn/q=sh000300", "https://gu.qq.com/")
    seg = t.split('"')[1].split("~")
    if len(seg) > 39 and seg[39]:
        return float(seg[39])
    raise RuntimeError("no pe")


out["hs300pe"] = safe("pe", fetch_pe) or PREV.get("hs300pe")

# ---------- 8. GC007 ----------
def fetch_gc():
    t = sget("https://hq.sinajs.cn/list=sh204007")
    seg = t.split('"')[1].split(",")
    res = {"value": float(seg[1]), "time": seg[-3] + " " + seg[-2]}
    # 顺带取日 K，供 B 组曲线使用
    kl = safe("gc-kline", lambda: sina_kline("sh204007", 30), []) or []
    if kl:
        ser = [x["c"] for x in kl]
        if ser and abs(ser[-1] - res["value"]) > 1e-9:
            ser.append(res["value"])
        res["hist"] = [{"d": "", "c": x} for x in ser[-30:]]
    return res


out["gc007"] = safe("gc007", fetch_gc) or PREV.get("gc007")

# ---------- 9. 中美国债收益率（东财数据中心） ----------
def fetch_yields():
    u = ("https://datacenter-web.eastmoney.com/api/data/v1/get?columns=ALL&pageSize=8"
         "&sortColumns=SOLAR_DATE&sortTypes=-1&reportName=RPTA_WEB_TREASURYYIELD")
    rows = jget(u)["result"]["data"]
    cn = us = None
    cn_date = us_date = None
    for r in rows:                       # 中国数据当天出，美国数据常晚一天，分别取最近有效值
        if cn is None and isinstance(r.get("EMM00166466"), (int, float)):
            cn, cn_date = r["EMM00166466"], r["SOLAR_DATE"][:10]
        if us is None and isinstance(r.get("EMG00001310"), (int, float)):
            us, us_date = r["EMG00001310"], r["SOLAR_DATE"][:10]
        if cn is not None and us is not None:
            break
    res = {"date": cn_date, "cn10y": cn, "us10y": us, "usDate": us_date}
    if isinstance(cn, (int, float)) and isinstance(us, (int, float)):
        res["spreadBp"] = round((cn - us) * 100, 1)
    return res


out["yields"] = safe("yields", fetch_yields) or PREV.get("yields")
if out["yields"] is PREV.get("yields") and out["yields"]:
    stale.append("yields")

# ---------- 10. 期权 PCR（中金所股指期权，自动） ----------
def xget(url, timeout=15):
    h = dict(HDR)
    h["Referer"] = "http://www.cffex.com.cn/"
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
        return r.read().decode("utf-8", "ignore")


def fetch_pcr():
    """中金所每日行情 XML：汇总 HO/IO/MO 股指期权的认购、认沽成交量与持仓"""
    import re
    d = datetime.date.today()
    for back in range(0, 8):
        dd = d - datetime.timedelta(days=back)
        u = ("http://www.cffex.com.cn/sj/hqsj/rtj/%s/index.xml"
             % dd.strftime("%Y%m/%d"))
        try:
            t = xget(u)
        except Exception:
            continue
        if "<dailydata" not in t:
            continue
        ids = re.findall(r"<instrumentid>([^<]+)</instrumentid>", t)
        vols = re.findall(r"<volume>([^<]+)</volume>", t)
        ois = re.findall(r"<openinterest>([^<]+)</openinterest>", t)
        if not ids or len(ids) != len(vols) or len(ids) != len(ois):
            continue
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
        if cv > 0:
            return {"date": dd.isoformat(), "vol": round(pv / cv, 3),
                    "oi": round(po / co, 3) if co else None,
                    "callVol": int(cv), "putVol": int(pv)}
    return None


out["pcr"] = safe("pcr", fetch_pcr) or PREV.get("pcr")
if out.get("pcr") and isinstance(PREV.get("pcr"), dict) and PREV["pcr"].get("date") != out["pcr"].get("date"):
    out["pcrPrev"] = PREV["pcr"]
elif isinstance(PREV.get("pcrPrev"), dict) and out.get("pcr") \
        and PREV["pcrPrev"].get("vol") != out["pcr"].get("vol"):
    out["pcrPrev"] = PREV["pcrPrev"]

# 首次接入自动 PCR 时从历史文件取上一交易日的值
if not out.get("pcrPrev") and out.get("pcr"):
    try:
        prevs = sorted([f for f in glob.glob(os.path.join(HIST, "*.json"))
                        if os.path.basename(f)[:10] < out.get("tradeDate", "")])
        if prevs:
            with open(prevs[-1], encoding="utf-8") as fh:
                pr = json.load(fh).get("pcr")
            if isinstance(pr, dict) and pr.get("vol") != out["pcr"].get("vol"):
                out["pcrPrev"] = pr
    except Exception:
        pass

# ---------- 11. PE 历史分位 ----------
def pe_percentile(cur):
    if not isinstance(cur, (int, float)):
        return None, 0
    vals = []
    for f in sorted(glob.glob(os.path.join(HIST, "*.json")))[-1500:]:
        try:
            with open(f, encoding="utf-8") as fh:
                v = json.load(fh).get("hs300pe")
            if isinstance(v, (int, float)) and v > 0:
                vals.append(v)
        except Exception:
            pass
    if len(vals) < 60:
        return None, len(vals)
    return round(sum(1 for v in vals if v <= cur) / len(vals) * 100, 1), len(vals)


pct, nsample = pe_percentile(out.get("hs300pe"))
out["pePct"] = pct
out["peSamples"] = nsample

# ---------- 12. 股债收益差 ERP ----------
y = out.get("yields") or {}
if isinstance(out.get("hs300pe"), (int, float)) and out["hs300pe"] > 0 \
        and isinstance(y.get("cn10y"), (int, float)):
    out["erp"] = round(100.0 / out["hs300pe"] - y["cn10y"], 3)

# ---------- 13. 迷你走势 ----------
pspark = PREV.get("spark") or {}
out["spark"] = {
    "hs300": [x["c"] for x in (out["indices"][1].get("hist") or [])][-20:]
    if len(out["indices"]) > 1 else [],
    "bond": [x["c"] for x in ((out.get("bond") or {}).get("hist") or [])][-20:],
    "cnh": [x["c"] for x in ((out.get("usdcnh") or {}).get("hist") or [])][-20:],
    "gc": [x["c"] for x in ((out.get("gc007") or {}).get("hist") or [])][-20:],
}
for k in ("hs300", "bond", "cnh", "gc"):
    if not out["spark"][k]:
        out["spark"][k] = pspark.get(k) or []
for it in out["indices"]:
    it.pop("hist", None)
if out.get("bond"):
    out["bond"].pop("hist", None)
if out.get("usdcnh"):
    out["usdcnh"].pop("hist", None)
if out.get("gc007"):
    out["gc007"].pop("hist", None)

out["stale"] = stale

# ---------- 写盘 ----------
with open(LATEST, "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, separators=(",", ":"))

hfile = os.path.join(HIST, out["tradeDate"] + ".json")
with open(hfile, "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, separators=(",", ":"))

# 历史日期清单，供页面日期选择器使用
dates = sorted({os.path.basename(f)[:-5] for f in glob.glob(os.path.join(HIST, "*.json"))
                if len(os.path.basename(f)) == len("2000-01-01.json")}, reverse=True)
with open(os.path.join(DATA, "index.json"), "w", encoding="utf-8") as f:
    json.dump({"latest": out["tradeDate"], "dates": dates, "count": len(dates)},
              f, ensure_ascii=False, separators=(",", ":"))

print(json.dumps({k: out.get(k) for k in
                  ("tradeDate", "hs300pe", "pePct", "peSamples", "erp", "yields", "stale")},
                 ensure_ascii=False))
print("written -> %s , %s" % (LATEST, hfile), file=sys.stderr)
