# Nightly scan of the "opportunity book" model (stage 2). Paper only. Never prints keys or URLs.
# Reads daily bars (Massive grouped daily, cached), macro (FRED, no key), builds the 58 training features,
# scores every liquid common stock, sends the best few to the phone in Arabic, and keeps a paper book
# measured by path and by dollars.
import os, sys, json, time, glob, base64, datetime as D, urllib.request as U, urllib.error, io
import numpy as np, pandas as pd
from zoneinfo import ZoneInfo
NY = ZoneInfo("America/New_York")
HERE = os.path.dirname(os.path.abspath(__file__)); BOOK = os.environ.get("BOOK", HERE + "/book.json")
K = os.environ.get("M", ""); N = os.environ.get("N", "")
DATA = os.environ.get("DATA", "data"); NDAYS = 330
B = "https://api.massive.com"
FRED = ("VIXCLS", "DGS10", "DGS2", "DFF", "BAA10Y", "DCOILWTICO", "DTWEXBGS")
CAP = 20000.0; SLOTS = 10; NEWMAX = 2; HOLD = 30; TP = 0.7; BRK = 2.5; COST = 0.002
last = [0.0]

def g(path):
    url = (path if path.startswith("http") else B + path)
    url += ("&" if "?" in url else "?") + "apiKey=" + K
    for a in range(6):
        w = 12.6 - (time.time() - last[0])
        if w > 0: time.sleep(w)
        last[0] = time.time()
        try:
            r = U.urlopen(U.Request(url, headers={"User-Agent": "scan"}), timeout=40)
            return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 429: time.sleep(30); continue
            return e.code, None
        except Exception:
            time.sleep(5)
    return 0, None

# ---------- data ----------
def pull():
    os.makedirs(DATA + "/daily", exist_ok=True)
    csf = DATA + "/cs.txt"
    if not os.path.exists(csf):
        cs = []; p = "/v3/reference/tickers?type=CS&market=stocks&active=true&limit=1000"
        while p:
            s, j = g(p)
            if s != 200 or not j: print("tickers list status", s); break
            cs += [x["ticker"] for x in j.get("results", [])]; p = j.get("next_url")
        if len(cs) > 2000: open(csf, "w").write("\n".join(cs))
    CS = set(open(csf).read().split()) if os.path.exists(csf) else set()
    today = D.datetime.now(NY).date(); d = today - D.timedelta(days=1); have = 0; got = 0; t0 = time.time()
    while have < NDAYS and time.time() - t0 < 9000:
        if d.weekday() < 5:
            f = "%s/daily/%s.csv" % (DATA, d)
            if not os.path.exists(f):
                s, j = g("/v2/aggs/grouped/locale/us/market/stocks/%s?adjusted=true" % d)
                if s != 200 or j is None: print("grouped daily", d, "status", s); break
                rows = [x for x in (j.get("results") or []) if (not CS or x.get("T") in CS) and x.get("c", 0) >= 4]
                if rows or (today - d).days > 4:   # an empty recent day may simply not be published yet
                    open(f, "w").write("\n".join("%s,%s,%s,%s,%s,%s" % (x["T"], x["o"], x["h"], x["l"], x["c"], x["v"]) for x in rows))
                got += 1
            if os.path.exists(f) and os.path.getsize(f) > 1000: have += 1
        d -= D.timedelta(days=1)
    print("days on disk:", have, "new pulls:", got)

def splits(first):
    out = []; p = "/v3/reference/splits?execution_date.gte=%s&limit=1000" % first
    while p:
        s, j = g(p)
        if s != 200 or not j: print("splits status", s); break
        for x in j.get("results", []):
            try: out.append((x["ticker"], x["execution_date"], float(x["split_from"]) / float(x["split_to"])))
            except Exception: pass
        p = j.get("next_url")
    return out

def load(ndays=NDAYS, upto=None):
    fs = sorted(f for f in glob.glob(DATA + "/daily/*.csv") if os.path.getsize(f) > 1000)
    if upto: fs = [f for f in fs if os.path.basename(f)[:10] <= upto]
    fs = fs[-ndays:]; parts = []
    for f in fs:
        x = pd.read_csv(f, header=None, names=["ticker", "open", "high", "low", "close", "volume"], dtype={"ticker": str})
        x["date"] = pd.Timestamp(os.path.basename(f)[:10]); parts.append(x)
    df = pd.concat(parts, ignore_index=True).dropna(subset=["ticker", "close"])
    df = df[(df.close > 0) & (df.open > 0)].drop_duplicates(["ticker", "date"])
    return df.sort_values(["ticker", "date"]).reset_index(drop=True)

def fix_splits(df, sp):
    # self-checking: only rescale when the bars really show the jump (a day file pulled before the split)
    n = 0; fixed = {}
    if not sp: return df, fixed
    idx = {t: ix for t, ix in df.groupby("ticker", sort=False).indices.items()}
    for t, ex, ratio in sp:
        if t not in idx or not (ratio > 0) or abs(np.log(ratio)) < 0.2: continue
        ix = idx[t]; dts = df.date.values[ix]; e = np.datetime64(ex)
        k = np.searchsorted(dts, e)
        if k == 0 or k >= len(ix): continue
        jump = np.log(df.close.values[ix[k]] / df.close.values[ix[k - 1]])
        if abs(jump - np.log(ratio)) < abs(jump):
            pre = ix[:k]
            for c in ("open", "high", "low", "close"): df.loc[pre, c] = df.loc[pre, c].values * ratio
            df.loc[pre, "volume"] = df.loc[pre, "volume"].values / ratio
            n += 1; fixed[t] = (ex, ratio)
    print("splits repaired:", n)
    return df, fixed

def fred(cache=None):
    out = {}
    cache = cache or DATA + "/fred"; os.makedirs(cache, exist_ok=True)
    for s in FRED:
        f = "%s/%s.csv" % (cache, s)
        if os.environ.get("OFFLINE") != "1":
            for a in range(3):
                try:
                    r = U.urlopen(U.Request("https://fred.stlouisfed.org/graph/fredgraph.csv?id=%s&cosd=%s" % (s, (D.date.today() - D.timedelta(days=900))), headers={"User-Agent": "Mozilla/5.0"}), timeout=40)
                    txt = r.read().decode()
                    if txt.count("\n") > 100: open(f, "w").write(txt); break
                except Exception: time.sleep(4)
        try:
            x = pd.read_csv(f); x.columns = ["date", "v"]; x["date"] = pd.to_datetime(x.date); x["v"] = pd.to_numeric(x.v, errors="coerce")
            out[s] = x.dropna().set_index("date").v
        except Exception:
            print("macro series missing:", s); out[s] = pd.Series(dtype=float)
    return out

# ---------- features (same definitions as the training code) ----------
def features(df, ref, fr):
    df = df.sort_values(["ticker", "date"]).reset_index(drop=True)
    g_ = df.groupby("ticker", sort=False); a = df.close
    def roll(col, n, fn, minp=None):
        return getattr(g_[col].rolling(n, min_periods=minp or n), fn)().reset_index(level=0, drop=True)
    for n in (1, 3, 5, 20, 60, 120, 250): df["r%d" % n] = g_.close.pct_change(n)
    g_ = df.groupby("ticker", sort=False)
    df["dd52"] = a / roll("close", 250, "max", 120) - 1
    df["up52"] = a / roll("close", 250, "min", 120) - 1
    df["ma200"] = a / roll("close", 200, "mean") - 1
    df["vol20"] = roll("r1", 20, "std"); df["vol60"] = roll("r1", 60, "std")
    df["volr"] = df.volume / roll("volume", 60, "mean")
    df["dv"] = np.log1p(df.close * df.volume); g_ = df.groupby("ticker", sort=False)
    df["size"] = roll("dv", 60, "median")
    df["gap"] = df.open / g_.close.shift(1) - 1
    df["clv"] = (df.close - df.low) / (df.high - df.low).replace(0, np.nan)
    df["up"] = (df.r1 > 0).astype(float); g_ = df.groupby("ticker", sort=False)
    df["up14"] = roll("up", 14, "mean")
    df["z1"] = df.r1 / df.vol60; df["z5"] = df.r5 / (df.vol60 * np.sqrt(5))
    df["maxd20"] = roll("r1", 20, "min"); df["maxu20"] = roll("r1", 20, "max")
    df["i"] = g_.cumcount()
    df["hi60"] = roll("close", 60, "max", 40); df["dd60"] = a / df.hi60 - 1
    df["vs200"] = a / roll("close", 200, "mean", 150) - 1; g_ = df.groupby("ticker", sort=False)
    df["vs200_60"] = g_["vs200"].shift(60)
    df["vs50"] = a / roll("close", 50, "mean", 40) - 1
    df["worst20"] = roll("r1", 20, "min", 10)
    df["gapmin10"] = roll("gap", 10, "min", 5); df["gapmax10"] = roll("gap", 10, "max", 5)
    df["volr5"] = roll("volr", 5, "mean", 3)
    df["lh"] = df.i.where(a >= df.hi60 * 0.9999); g_ = df.groupby("ticker", sort=False)
    df["lh"] = g_["lh"].ffill(); df["since_hi"] = df.i - df.lh
    df["off_low20"] = a / roll("low", 20, "min", 10) - 1
    # market, from the reference set (the tested universe)
    R = df.merge(ref, on="ticker"); R = R[(R.date >= R.s) & (R.date < R.e)].drop_duplicates(["ticker", "date"])
    mk = R.groupby("date").agg(m1=("r1", "mean"), disp=("r1", "std"), br200=("ma200", lambda x: (x > 0).mean()),
                               pan=("r1", lambda x: (x < -0.05).mean()), n=("r1", "size")).reset_index()
    mk = mk[mk.n > 300].copy(); mk["idx"] = (1 + mk.m1.fillna(0)).cumprod()
    for n in (5, 20, 60, 250): mk["m%d" % n] = mk.idx.pct_change(n)
    mk["mdd"] = mk.idx / mk.idx.rolling(250, min_periods=60).max() - 1
    mk = mk.set_index("date")
    for s in FRED:
        v = fr.get(s)
        mk[s] = v.reindex(mk.index, method="ffill").shift(1) if v is not None and len(v) else np.nan
    mk["vix"] = mk.VIXCLS; mk["vix5"] = mk.vix.diff(5); mk["vixr"] = mk.vix / mk.vix.rolling(60).mean()
    mk["y10c"] = mk.DGS10.diff(20); mk["curve"] = mk.DGS10 - mk.DGS2; mk["ffc"] = mk.DFF.diff(120)
    mk["cred"] = mk.BAA10Y; mk["credc"] = mk.BAA10Y.diff(20)
    mk["oilc"] = mk.DCOILWTICO.pct_change(20); mk["usdc"] = mk.DTWEXBGS.pct_change(20)
    mk = mk.drop(columns=list(FRED) + ["n", "idx"]).reset_index()
    return df, mk

def snapshot(df, mk, ref, date):
    x = df[df.date == date].merge(mk[mk.date == date], on="date", how="inner").reset_index(drop=True)
    for n in (1, 5, 20, 60): x["x%d" % n] = x["r%d" % n] - x["m%d" % n]
    rr = ref[(ref.s <= date) & (ref.e > date)]; isref = x.ticker.isin(set(rr.ticker)).values
    for col in ("r5", "r20", "r250", "vol20", "volr"):
        rv = np.sort(x.loc[isref, col].dropna().values); v = x[col].values; n = len(rv)
        lo = np.searchsorted(rv, v, "left"); hi = np.searchsorted(rv, v, "right")
        k = np.where(isref, (lo + hi + 1) / 2.0 / max(n, 1), (lo + hi) / 2.0 / max(n, 1) + 0.5 / max(n, 1))
        x["k_" + col] = np.where(np.isnan(v), np.nan, np.clip(k, 0, 1))
    x["isref"] = isref
    return x

# ---------- the model (small tree ensemble, read without any extra library) ----------
class Model:
    def __init__(self, path):
        import zlib, struct
        b = zlib.decompress(base64.b64decode(open(path).read())); nt = struct.unpack("<H", b[:2])[0]; o = 2
        self.nn = np.frombuffer(b, "u1", nt, o).astype(int); o += nt; n = int(self.nn.sum())
        self.feat = np.frombuffer(b, "u1", n, o).astype(int); o += n
        self.flag = np.frombuffer(b, "u1", n, o).astype(int); o += n
        self.left = np.frombuffer(b, "i1", n, o).astype(int); o += n
        self.right = np.frombuffer(b, "i1", n, o).astype(int); o += n
        self.thr = np.frombuffer(b, "<f4", n, o); o += 4 * n
        self.val = np.frombuffer(b, "<f2", n, o).astype(float); o += 2 * n
        self.leaf = np.frombuffer(b, "<f4", n + nt, o).astype(float)
    def predict(self, X, contrib=False):
        X = np.asarray(X, dtype=np.float32); m = len(X); out = np.zeros(m); C = np.zeros((m, X.shape[1])) if contrib else None
        no = 0; lo = 0; rows = np.arange(m)
        for k in self.nn:
            cur = np.zeros(m, dtype=int); live = np.ones(m, dtype=bool); here = np.full(m, self.val[no]) if contrib else None
            while live.any():
                ix = rows[live]; nd = no + cur[ix]; f = self.feat[nd]; x = X[ix, f]; fl = self.flag[nd]; mt = fl >> 1; dl = (fl & 1) == 1
                nan = np.isnan(x); x0 = np.where(nan & (mt != 2), np.float32(0), x)
                miss = (nan & (mt == 2)) | ((mt == 1) & (np.abs(x0) <= 1e-35))
                with np.errstate(invalid="ignore"): goleft = np.where(miss, dl, x0 <= self.thr[nd])
                nxt = np.where(goleft, self.left[nd], self.right[nd]); isleaf = nxt < 0
                if contrib:
                    newv = np.where(isleaf, self.leaf[lo + np.where(isleaf, -nxt - 1, 0)], self.val[no + np.where(isleaf, 0, nxt)])
                    np.add.at(C, (ix, f), newv - here[ix]); here[ix] = newv
                li = ix[isleaf]; out[li] += self.leaf[lo + (-nxt[isleaf] - 1)]; live[li] = False
                cur[ix[~isleaf]] = nxt[~isleaf]
            no += k; lo += k + 1
        return (out, C) if contrib else out

# ---------- words ----------
def pct(v, d=0): return ("%+." + str(d) + "f%%") % (100 * v)
def money(v): return "$%s" % (("%.2f" % v) if v < 100 else ("%.0f" % v))
def ap(v, d=0): return ("%." + str(d) + "f%%") % abs(100 * v)
def why(r, contrib, F):
    # the model's own strongest reasons for this stock, said in plain words
    order = np.argsort(-contrib[:len(F)]); out = []; used = set()
    def add(key, txt):
        if key not in used and txt: used.add(key); out.append(txt)
    for j in order[:14]:
        f = F[j]
        if contrib[j] <= 0 or len(out) >= 4: break
        if f in ("r250", "k_r250", "up52"): add("yr", ("طالع %s بسنة" if r.r250 > 0 else "نازل %s بسنة") % ap(r.r250))
        elif f in ("dd52", "dd60", "since_hi"): add("hi", "عند قمته تقريباً" if r.dd52 > -0.03 else "نازل %s عن قمة السنة" % ap(r.dd52))
        elif f in ("r120", "r60", "x60", "vs200", "vs200_60", "vs50"): add("tr", ("اتجاهه طالع من أشهر (فوق متوسط 200 يوم بـ %s)" if r.vs200 > 0 else "مضغوط تحت متوسط 200 يوم بـ %s") % ap(r.vs200))
        elif f in ("off_low20", "r5", "x5", "k_r5", "z5", "r20", "x20", "k_r20", "r3"):
            if r.r5 < -0.01 and r.off_low20 < 0.04: add("rest", "نزل %s بآخر 5 جلسات وصار عند أوطى سعر بـ 20 جلسة" % ap(r.r5))
            elif r.r20 < 0: add("rest", "نزل %s بآخر 20 جلسة" % ap(r.r20))
            else: add("rest", "طلع %s بآخر 20 جلسة وعم يرتاح" % ap(r.r20))
        elif f in ("vol20", "vol60", "k_vol20", "maxd20", "maxu20", "worst20"): add("vol", ("حركته هادية (حوالي %s باليوم)" if r.k_vol20 < 0.5 else "حركته واسعة (حوالي %s باليوم)") % ap(r.vol20, 1))
        elif f in ("volr", "volr5", "k_volr"): add("vv", "الكميات هادية" if r.volr5 < 0.9 else "الكميات أعلى من العادة")
        elif f in ("gapmin10", "gapmax10", "gap", "r1", "x1", "z1", "clv"): add("gap", "بلا فجوات جديدة" if (r.gapmax10 < 0.03 and r.gapmin10 > -0.03) else "في فجوة سعر بآخر 10 جلسات")
        elif f in ("m1", "m5", "m20", "m60", "m250", "mdd", "br200", "pan", "disp", "vix", "vix5", "vixr", "y10c", "curve", "ffc", "cred", "credc", "oilc", "usdc"): add("mkt", "وضع السوق هلق بيعطي فرصة ارتداد" if r.m20 < -0.02 else "وضع السوق العام بيساعد")
        elif f == "size": add("sz", "سيولته عالية")
    return "، ".join(out) if out else "قراءة مجمّعة من حركته وحركة السوق"

def push(title, body, pri="3"):
    print("ALERT:", title, "|", body.replace("\n", " | "))
    if not N: return
    h = {"Title": "=?UTF-8?B?" + base64.b64encode(title.encode()).decode() + "?=", "Priority": pri}
    b = body.encode()
    while len(b) > 3900: body = body[:-200]; b = body.encode()
    try: U.urlopen(U.Request("https://ntfy.sh/" + N, data=b, headers=h), timeout=20)
    except Exception: print("ntfy failed")

# ---------- paper book ----------
def book_load():
    try: return json.load(open(BOOK))
    except Exception: return {"start": CAP, "equity": CAP, "last": None, "open": [], "pending": [], "closed": [], "sent": None}
def book_save(bk): json.dump(bk, open(BOOK, "w"), ensure_ascii=False, indent=1)

def book_step(bk, day, d, fixed):
    """advance the paper book by one trading day `d` using that day's bars `day` (ticker -> o,h,l,c)."""
    ev = []
    for p in bk["open"]:
        if p["t"] in fixed and fixed[p["t"]][0] == d:
            r = fixed[p["t"]][1]
            for k in ("entry", "tgt", "brk", "hi", "lo"): p[k] *= r
    stay = []
    for p in bk["pending"]:
        b = day.get(p["t"])
        if b is None:
            p["miss"] = p.get("miss", 0) + 1
            if p["miss"] < 3: stay.append(p)
            continue
        e = b[0]; amt = bk["equity"] / SLOTS
        bk["open"].append({"t": p["t"], "pick": p["pick"], "in": d, "entry": e, "amt": round(amt, 2), "n": 0,
                           "tgt": e * (1 + TP * p["sm"]), "brk": e * (1 - BRK * p["sw"]), "hi": e, "lo": e, "score": p["score"], "why": p.get("why", ""), "ref": p.get("ref", True), "new": True})
        ev.append("دخول ورق: %s على %s" % (p["t"], money(e)))
    bk["pending"] = stay; keep = []
    for p in bk["open"]:
        b = day.get(p["t"])
        if b is None: keep.append(p); continue
        o, h, l, c = b; p["n"] += 1; first = p.pop("new", False); out = None; how = ""
        if p["n"] <= 20: p["hi"] = max(p["hi"], h); p["lo"] = min(p["lo"], l)
        if (not first) and h >= p["tgt"]: out = max(p["tgt"], o); how = "وصل منطقة الربح"
        elif c <= p["brk"]: out = c; how = "الفكرة انكسرت"
        elif p["n"] >= HOLD: out = c; how = "خلص وقتها"
        p["last"] = c
        if out is None: keep.append(p); continue
        ret = out / p["entry"] - 1 - COST; usd = p["amt"] * ret; bk["equity"] = round(bk["equity"] + usd, 2)
        bk["closed"].append({"t": p["t"], "in": p["in"], "out": d, "entry": p["entry"], "exit": out, "ret": round(ret, 4), "usd": round(usd, 2), "n": p["n"],
                             "mfe": round(p["hi"] / p["entry"] - 1, 4), "mae": round(p["lo"] / p["entry"] - 1, 4), "how": how, "ref": p.get("ref", True)})
        ev.append("خروج ورق: %s %s، %s (%s$) بعد %d جلسة" % (p["t"], how, pct(ret, 1), ("%+.0f" % usd), p["n"]))
    bk["open"] = keep; bk["last"] = d
    return ev

def path_line(rows):
    if not rows: return ""
    m = np.array([r["mfe"] for r in rows])
    return "بالمسار (أول 20 جلسة): %d من %d وصلوا +7%%، %d وصلوا +10%%، %d وصلوا +15%%" % ((m >= 0.07).sum(), len(m), (m >= 0.10).sum(), (m >= 0.15).sum())

# ---------- main ----------
def score(upto=None):
    meta = json.load(open(HERE + "/meta.json")); F = meta["F"]; thr = meta["thr"]
    ref = pd.read_csv(HERE + "/ref.txt", header=None, names=["ticker", "s", "e"], dtype=str)
    ref["s"] = pd.to_datetime(ref.s); ref["e"] = pd.to_datetime(ref.e.fillna("2100-01-01"))
    df = load(upto=upto); fr = fred()
    return df, fr, ref, F, thr, Model(HERE + "/model.b64")

def strength(p, thr):
    if p >= thr["0.01"]: return "قوية جداً"
    if p >= thr["0.02"]: return "قوية"
    if p >= thr["0.05"]: return "منيحة"
    if p >= thr["0.1"]: return "مقبولة"
    return "للمراقبة"

def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "run"
    if mode != "offline": pull()
    df, fr, ref, F, thr, model = score(upto=os.environ.get("UPTO"))
    sp = splits(str(df.date.min().date())) if (mode != "offline" and K) else []
    df, fixed = fix_splits(df, sp); fixed = {t: (str(e), r) for t, (e, r) in fixed.items()}
    dates = sorted(df.date.unique()); L = pd.Timestamp(dates[-1]); Ls = str(L.date())
    print("bars through", Ls, "tickers", df.ticker.nunique(), "days", len(dates))
    bk = book_load(); events = []
    # 1) advance the paper book over every new day
    for d in dates:
        ds = str(pd.Timestamp(d).date())
        if bk["last"] is None or ds <= bk["last"]: continue
        x = df[df.date == d]; day = {t: (o, h, l, c) for t, o, h, l, c in zip(x.ticker, x.open, x.high, x.low, x.close)}
        events += book_step(bk, day, ds, fixed)
    if bk["last"] is None: bk["last"] = Ls
    # 2) features and scores on the latest close
    fdf, mk = features(df, ref, fr); snap = snapshot(fdf, mk, ref, L)
    if not len(snap): print("no market row for", Ls); book_save(bk); return
    snap["pred"] = model.predict(snap[F].values)
    liq = snap.loc[snap.isref, "size"].quantile(0.05)
    ok = snap[(snap.isref | (snap["size"] >= liq)) & snap.vs200_60.notna() & snap.vol20.gt(0)].sort_values("pred", ascending=False).reset_index(drop=True)
    con = model.predict(ok[F].head(40).values, contrib=True)[1]
    m = mk[mk.date == L].iloc[0]
    mline = "السوق: %s بآخر 20 جلسة، %d%% من الأسهم الكبيرة فوق متوسط 200 يوم، مؤشر الخوف %.0f" % (pct(m.m20, 1), round(100 * m.br200), m.vix)
    try: comp = json.load(open(HERE + "/out/company.json")).get("c", {})
    except Exception: comp = {}
    def cline(t):
        c = comp.get(t)
        if not c: return "", None
        q = c["cq"]; lab = "رخيص" if q >= 2 / 3 else ("وسط" if q > 1 / 3 else "غالي")   # a reading, not a gate
        return "\nسعرها نسبة لشغلها: %s%s%s" % (lab, ("؛ " + c["w"]) if c.get("w") else "", "\n(بالامتحان، صفقات الأسابيع بالأسهم الغالية هيك ربحت أقل)" if q <= 1 / 3 else ""), q
    held = {p["t"] for p in bk["open"]} | {p["t"] for p in bk["pending"]}
    free = SLOTS - len(held); new = []; cards = []; watch = []; first_send = bk.get("sent") != Ls
    for i, r in enumerate(ok.head(40).itertuples()):
        ctxt, cq = cline(r.ticker)
        if len(watch) >= 12: break
        sw = r.vol20 * np.sqrt(5); sm = r.vol20 * np.sqrt(20); w = why(r, con[i], F); st = strength(r.pred, thr)
        rec = {"t": r.ticker, "score": round(float(r.pred), 5), "strength": st, "why": w, "close": round(float(r.close), 2), "tgt_pct": round(TP * sm, 4), "brk_pct": round(BRK * sw, 4), "ref": bool(r.isref), "held": r.ticker in held, "company": cq}
        take = (r.ticker not in held) and free > 0 and len(new) < NEWMAX and first_send   # the best of today, no fixed bar
        if take:
            bk["pending"].append({"t": r.ticker, "pick": Ls, "sw": sw, "sm": sm, "score": rec["score"], "why": w, "ref": bool(r.isref)}); free -= 1
        if take: new.append(rec)
        if len(cards) < 5 and r.ticker not in held and (take or len(cards) < 3):
            cards.append("%s — إشارة %s%s\nليش: %s.%s\nشرا قرب: %s (آخر إغلاق، والدخول عند الفتح)\nمنطقة الربح: حوالي %s (%s)\nالفكرة بتنكسر: إغلاق تحت حوالي %s (%s)\nالمدى: أيام لحد 6 أسابيع%s" % (
                r.ticker, st, "" if r.isref else " (برا عيّنة الامتحان)", w, ctxt, money(r.close), money(r.close * (1 + TP * sm)), pct(TP * sm, 1),
                money(r.close * (1 - BRK * sw)), pct(-BRK * sw, 1), ("\nدخل دفتر الورق بـ %s" % money(bk["equity"] / SLOTS)) if take else ""))
        watch.append(rec)
    # 3) phone
    if not first_send: print("already sent for", Ls); book_save(bk); return
    head = "قراءة إغلاق %s — على الورق\n%s\n" % (Ls, mline)
    if first_send:
        if cards: push("مسح الخلية: %d أسهم" % len(cards), head + "\n" + "\n\n".join(cards), "4" if new else "3")
        else: push("مسح الخلية", head + "ما طلع شي واضح اليوم.", "2")
    op = bk["open"]
    if first_send and (events or op):
        lines = list(events)
        for p in op:
            c = p.get("last", p["entry"]); lines.append("%s: %s من الدخول (%s$)، جلسة %d" % (p["t"], pct(c / p["entry"] - 1, 1), "%+.0f" % (p["amt"] * (c / p["entry"] - 1)), p["n"]))
        lines.append("رصيد الورق: %s (بدأ %s)" % (money(bk["equity"]), money(bk["start"])))
        push("دفتر الورق", "\n".join(lines), "3" if events else "2")
    # 4) weekly account, on the first run after a Friday close
    if first_send and L.dayofweek == 4:
        wk0 = str((L - pd.Timedelta(days=6)).date()); cl = [c for c in bk["closed"] if c["out"] >= wk0]; al = bk["closed"]
        t = ["حساب الأسبوع (على الورق)", "صفقات سكّرت هالأسبوع: %d، الحصيلة %s$" % (len(cl), "%+.0f" % sum(c["usd"] for c in cl))]
        if al:
            w_ = [c for c in al if c["usd"] > 0]
            t.append("من البداية: %d صفقة، ربحانة %d، الحصيلة %s$" % (len(al), len(w_), "%+.0f" % sum(c["usd"] for c in al))); t.append(path_line(al))
        t.append("مفتوح هلق: %d، رصيد الورق %s" % (len(op), money(bk["equity"])))
        push("حساب الجمعة", "\n".join(x for x in t if x), "3")
    bk["sent"] = Ls; book_save(bk)
    os.makedirs(HERE + "/out", exist_ok=True)
    json.dump({"asof": Ls, "made": D.datetime.now(D.timezone.utc).isoformat()[:19] + "Z", "paper": True, "market": {"m20": round(float(m.m20), 4), "br200": round(float(m.br200), 3), "vix": float(m.vix), "mdd": round(float(m.mdd), 4)},
               "new": new, "top": watch, "scored": int(len(ok)), "open": bk["open"], "pending": bk["pending"], "equity": bk["equity"], "closed_n": len(bk["closed"]),
               "policy": {"entry": "next open", "take_profit": "0.7 x monthly swing", "idea_breaks": "close under 2.5 x weekly swing", "max_sessions": HOLD, "slots": SLOTS}},
              open(HERE + "/out/latest.json", "w"), ensure_ascii=False, indent=1)
    print("done:", Ls, "scored", len(ok), "new", [n_["t"] for n_ in new])

if __name__ == "__main__":
    main()
