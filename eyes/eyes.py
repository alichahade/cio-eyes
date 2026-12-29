"""عيون المكتب (eyes-1.0, 7 Nov 2026): a plain calculator that watches the market during the session and rings the owner's
phone when a MEASURED setup appears. No AI, no portfolio, paper only. Standard library only (runs on GitHub Actions).

Modes:
  intraday   one check: market shock, big movers on the watch list (with the headlines that explain them),
             on a shock day a sweep of the S&P 500 for panic-rebound candidates (buy near the close), sell reminder next day.
  session    eyes-2.0 (11 Nov 2026): GitHub's own schedule proved unreliable (2 of about 80 planned checks ran in two days), so a
             chain of jobs stays awake from Monday morning to Friday evening: in the session one check every 5 minutes, after the
             close the nightly work, and every 5.5 hours the job starts the next one itself and stops. Needs free minutes
             (a public repository); a private repository keeps the single checks.
  nightly    after the close: daily bars of the whole market (Massive grouped, 1 call), quiet deep drop candidates for the
             next open, fear spike (VIX first close >= 30 in 20 sessions), a day file for the desk.
  test       sends one test ring so the owner knows the phone is set up.
  selftest   offline checks of the rules (no network, no keys).

Keys come from the environment (GitHub secrets): FINNHUB_API_KEY, MASSIVE_API_KEY, NTFY_TOPIC. They are never printed.
Measured numbers come from eyes/measured.json (built from the desk brain, cpu brain.panic_rebound + brain.playbook).
"""
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import base64
import urllib.parse
import urllib.request

try:
    from zoneinfo import ZoneInfo
    NY = ZoneInfo("America/New_York")
    AMS = ZoneInfo("Europe/Amsterdam")   # eyes-2.5: every time on the phone is Amsterdam time (the owner's rule)
except Exception:  # pragma: no cover
    NY = None
    AMS = None

VERSION = "eyes-2.8"
HERE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.environ.get("EYES_STATE", os.path.join(HERE, "state"))
OUT_DIR = os.path.join(HERE, "out")
FINNHUB = "https://finnhub.io/api/v1"
MASSIVE = "https://api.massive.com"
NTFY = os.environ.get("NTFY_SERVER", "https://ntfy.sh")
UA = "cio-desk-eyes/1.0"

# live rules (from the desk brain; the measured stats are read from measured.json)
SHOCK = {"SPY": -2.5, "QQQ": -3.0, "SOXX": -5.0}          # shock_live_en
EARLY = {"SPY": -1.8, "QQQ": -2.2, "SOXX": -3.5}          # early warning (no idea, just eyes open)
PANIC_DROP = -10.0                                         # candidate: down >= 10% on the day
WAVE_MULT = 1.5                                            # fell no more than 1.5 x beta x SPY
CHIPS_MULT = 1.6                                           # or on a chips day no more than 1.6 x SOXX
DEFAULT_BETA = 1.5
SWEEP_FROM = (14, 30)                                      # NY time: sweep the S&P 500 on a shock day from 2:30 PM
SELL_REMIND_AT = (15, 30)                                  # NY time: next-day sell reminder
MOVER_PCT = 8.0                                            # watch list: ring (quietly) on a +-8% move with the headlines
QUIET = {"A": 15.0, "B": 12.0}                             # quiet deep drop tiers (5-session fall, no big-volume day)
OWN_NEWS_RX = re.compile(r"(?i)\b(earnings|results|quarter|guidance|outlook|forecast|downgrad|cut to|price target|offering|"
                         r"lawsuit|probe|investigat|sec |fda|trial|recall|ceo|resign|merger|acqui|deal|buyout|bankrupt|"
                         r"delist|restat|miss(es|ed)?|beat|warn)")

PACE = 1.05   # Finnhub free plan: 60 calls a minute

# eyes-2.6 (24 Dec 2026, owner: «ممنوع يروح الشغل اشتغلناه ما ينرفع»): one file that carries BOTH lines of work. Three versions built on
# 14-17 Nov 2026 were never uploaded, and the versions of 20-22 Dec were built on the older uploaded file, so their work was missing.
# It is back here, said in Arabic and in Amsterdam time like every other alert:
#   (a) owner note 84, 14 Nov 2026 («أي خبر بيأثّر عالسوق، أي شي بيصير بشكل مفاجئ، لازم يوصلني بسرعة»): market-wide breaking news at every
#       check, in the session and outside it (market_news_watch: the general news wire, a headline of the last 25 minutes; a crisis
#       word rings loud and is the only market headline that wakes the Claude tasks through eyes/wake.json; an ordinary market
#       headline rings at most 6 times a day so the phone is not flooded, a crisis always rings);
#   (b) owner, 17 Nov 2026: a bare «CEO» or «oust» in a headline is not news («Hive CEO says...»): only a departure rings (CRIT_RX);
#   (c) 17 Nov 2026: the source's own short summary under a critical headline («الشرح»), translated like the headline or left out;
#   (d) owner, 17 Nov 2026 («ما بدي إنكليزي، فقط عربي»): carried by eyes-2.5 below (translate_ar, ar_head, arabic_only).
# eyes-2.5 (22 Dec 2026, owner: «ممنوع الانجليزيه»): nothing English reaches the phone except tickers. A headline is translated to
# Arabic by a free service with no key (the public headline is the only text sent: Google's free endpoint, then MyMemory); when
# both fail, an Arabic line says what kind of news it is. Source names are said in Arabic. ring() checks every alert last: an
# English word that is not a ticker is translated with its neighbours, or dropped. Every time on the phone is Amsterdam time (the
# owner's rule), «بالليل» at night; the market logic still runs on New York time.
# eyes-2.4 (20 Dec 2026, owner: «المهام تشتغل عالحدث مش عالساعة»): when something happens the eyes also write a small PUBLIC file,
# eyes/wake.json, so the gate task wakes the right Claude task only on an event. The file holds the KIND and the time of each event
# and nothing else: never a ticker, a headline, a price or anything about the owner's holdings (wake_kind, wake_payload).
# eyes-2.3 also keeps a free book of the radar's own ideas (ledger.json in the private memory): each panic idea and quiet-drop idea
# is written the day it is sent and measured after the close by its path and by 1000$ (ledger_settle), with a running tally.
# eyes-2.3 (20 Dec 2026): the dated results of the owner's holdings ring the session before and on the morning (holdings_events),
# from the free earnings calendar, once a day at the first check outside the session. No account data is read or written.
# eyes-2.2 (20 Dec 2026, owner: «الأرقام بتوصف وما بتمنع»): the entry and exit lines no longer say a default «لا» or «ممنوع». They give the
# measured number with what it means, say that the cause decides, allow a planned second tranche on a strong name that fell with the
# market, and call the next-close exit the measured one (holding longer is allowed while the cause stands). Same brain wording: cpu-1.10.
# eyes-2.1 (owner note 67, 12 Nov 2026: «عاجل بتوصلني بوقتها، مش بعد ساعتين»; NVDA's chief executive resigned at 8:48 AM New York
# time and the owner heard from the desk 1.5 hours later, after the stock had touched 148). The owner's HOLDINGS (secret HOLDINGS,
# else holdings.txt) are watched every 5 minutes from 7:00 AM to 8:00 PM New York time: a critical headline rings at once (loud),
# and in the session every new step of the day's move rings (5, 8, 12, 15, 20%).
# eyes-2.6 (from the file of 17 Nov 2026 that was never uploaded): a bare «CEO» or «oust» in a headline is not news («Hive CEO says...»,
# an opinion piece on ousting): only a departure rings. 24 Dec 2026: «stepped down», a retirement, an exit, a transition or a named
# successor of the chief executive ring too (the 17 Nov pattern did not see them once the bare word was gone).
CRIT_RX = re.compile(r"(?i)\b(resigns?|resignation|step(s|ped|ping)? (down|aside)|ousted|ouster|is fired|was fired|fires (its )?(ceo|chief)|terminated|"
                     r"succession plan|interim (ceo|chief)|"
                     r"(ceo|chief executive)( \S+){0,3} (departs?|to depart|is departing|retires?|to retire|is retiring|is replaced|replaced|out as|is out|exits)\b|"
                     r"(ceo|chief executive) (departure|retirement|exit|transition|succession)|(departure|retirement|exit|firing) of (its |the )?(ceo|chief executive)|"
                     r"(names?|appoints?|hires?) (a )?new (ceo|chief executive)|new (ceo|chief executive) (named|appointed)|"
                     r"investigat|probe|fbi|doj|subpoena|sec charges|indict|fraud|guidance cut|cuts? (its )?(guidance|outlook|forecast)|"
                     r"lowers? (guidance|outlook|forecast)|withdraws? guidance|offering|dilut|convertible|bankrupt|chapter 11|delist|halt|"
                     r"recall|downgrade|short seller|short report|restat|export (ban|curb|restriction)|sanction)")
MOVE_STEPS = (5.0, 8.0, 12.0, 15.0, 20.0)
EXT_FROM, EXT_TO = (7, 0), (20, 0)   # New York time: holdings news outside the session too


# ----------------------------------------------------------------------------------------------------------------- utils
def now_ny():
    return dt.datetime.now(NY) if NY else dt.datetime.utcnow() - dt.timedelta(hours=5)


def t12(d):
    """12-hour Levantine time: 2:45 بعد الضهر"""
    h, m = d.hour, d.minute
    part = "بالليل" if (h < 5 or h >= 22) else ("الصبح" if h < 12 else ("الضهر" if h < 14 else ("بعد الضهر" if h < 18 else "المسا")))
    h12 = h % 12 or 12
    return "%d:%02d %s" % (h12, m, part)


def t12a(d):
    """eyes-2.5: the same moment said in Amsterdam time (the owner's rule). A time with no zone is read as New York time."""
    if AMS is None:
        return t12(d)
    if d.tzinfo is None:
        d = d.replace(tzinfo=NY)
    return t12(d.astimezone(AMS))


# eyes-2.7 (24 Dec 2026, owner: «كل شغلة بتنكتب، خاصة الأخبار والتغييرات، بدّو يكون حدّها تاريخ»): every alert says its day and its time.
AR_MONTHS = ["كانون التاني", "شباط", "آذار", "نيسان", "أيار", "حزيران", "تموز", "آب", "أيلول", "تشرين الأول", "تشرين التاني", "كانون الأول"]


def stamp_ar(d=None):
    """eyes-2.7: the day and the time in Amsterdam, for the time line of an alert: 24 كانون الأول 2:15 بعد الضهر"""
    d = d or now_ny()
    if d.tzinfo is None and NY is not None:
        d = d.replace(tzinfo=NY)
    if AMS is not None and d.tzinfo is not None:
        d = d.astimezone(AMS)
    return "%d %s %s" % (d.day, AR_MONTHS[d.month - 1], t12(d))


def with_time(message, d=None):
    """eyes-2.7: an alert that has no time line gets one (the moment it is sent); one that has its own keeps it"""
    message = str(message or "")
    return message if "الوقت: " in message else (message.rstrip() + "\nالوقت: " + stamp_ar(d))


def ny_at_ams(h, m):
    """a New York clock time of today said in Amsterdam time (6 hours later, 5 in the weeks when the clocks change apart)"""
    return t12a(now_ny().replace(hour=h, minute=m, second=0, microsecond=0))


def secret(name):
    v = os.environ.get(name, "").strip()
    return v or None


def clean_err(e):
    """an error text with any token removed"""
    s = str(e)
    for k in ("FINNHUB_API_KEY", "MASSIVE_API_KEY", "NTFY_TOPIC"):
        v = secret(k)
        if v:
            s = s.replace(v, "***")
    return re.sub(r"(token|apiKey)=[^&\s]+", r"\1=***", s)


WAKE_PATH = "eyes/wake.json"


def wake_kind(k):
    """the public kind of a ring key; None = this ring wakes nobody. Nothing after the first colon of a key ever leaves this function."""
    head = k.split(":", 1)[0]
    if head in ("hstep", "hnews", "hcal"):
        return "holdings"
    if head in ("shock", "panic_ideas", "panic_none"):
        return "shock"
    if head in ("early", "vix30", "mover", "mkth"):   # eyes-2.6: a crisis headline («mkth») wakes; an ordinary market headline («mkt») does not
        return "market"
    return None


def wake_note(st, k, n):
    """remember one public event for the wake file: one per kind and hour"""
    kind = wake_kind(k)
    if not kind:
        return
    at = n.astimezone(dt.timezone.utc)
    slot = "%s:%s" % (kind, at.strftime("%Y-%m-%dT%H"))
    ev = st.setdefault("wake", [])
    if not any(x.get("slot") == slot for x in ev):
        ev.append({"kind": kind, "at": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "slot": slot})
        st["wake_dirty"] = True


def wake_payload(st):
    return {"v": 1, "by": VERSION, "day": st.get("day"),
            "events": [{"kind": x["kind"], "at": x["at"]} for x in (st.get("wake") or [])[-40:]]}


def wake_flush(st, dry=False):
    """write eyes/wake.json to the repository with the job's own token, only when a new event was noted"""
    if not st.get("wake_dirty"):
        return False
    tok, repo = secret("GH_TOKEN"), os.environ.get("GITHUB_REPOSITORY", "")
    if dry or not tok or not repo:
        print("wake: %d events (not on GitHub or dry: not published)" % len(st.get("wake") or []))
        return False
    url = "https://api.github.com/repos/%s/contents/%s" % (repo, WAKE_PATH)
    hd = {"User-Agent": UA, "Authorization": "Bearer " + tok, "Accept": "application/vnd.github+json", "Content-Type": "application/json"}
    try:
        sha = None
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=hd), timeout=20) as r:
                sha = json.loads(r.read().decode("utf-8")).get("sha")
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
        body = {"message": "eyes: wake", "content": base64.b64encode(json.dumps(wake_payload(st), ensure_ascii=False).encode("utf-8")).decode("ascii"),
                "branch": os.environ.get("GITHUB_REF_NAME", "main")}
        if sha:
            body["sha"] = sha
        with urllib.request.urlopen(urllib.request.Request(url, data=json.dumps(body).encode(), headers=hd, method="PUT"), timeout=20) as r:
            print("wake: published", r.status)
        st["wake_dirty"] = False
        return True
    except Exception as e:   # the wake file must never stop the watch; it is tried again at the next check
        print("wake failed:", str(e).replace(tok, "***"))
        return False


def http_get(url, timeout=20, raw=False):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        b = r.read()
    return b.decode("utf-8", "replace") if raw else json.loads(b.decode("utf-8"))


def load(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)
    os.replace(tmp, path)


def lines(name):
    try:
        with open(os.path.join(HERE, name), encoding="utf-8") as fh:
            return [x.strip().upper() for x in fh if x.strip() and not x.startswith("#")]
    except Exception:
        return []


MEASURED = load(os.path.join(HERE, "measured.json"), {})
BETAS = load(os.path.join(HERE, "betas.json"), {})


PUBLIC_LOG = os.environ.get("EYES_PUBLIC") == "1"


# ----------------------------------------------------------------------------------------------------------------- ring
# ----------------------------------------------------------------------------------------------------------- Arabic only
TR_OFF = False   # the selftest works offline
TR_URLS = (("google", "https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=ar&dt=t&q="),
           ("mymemory", "https://api.mymemory.translated.net/get?langpair=en%7Car&q="))
TR_CACHE = {}
LATIN_RX = re.compile(r"[A-Za-z][A-Za-z'\-]*")
RUN_RX = re.compile(r"[A-Za-z][A-Za-z0-9.,:;'&%$/()\- \t]*[A-Za-z0-9)%]|[A-Za-z]")
AR_RX = re.compile(r"[\u0600-\u06FF]")
IDX_SYMS = {"SPY", "QQQ", "SOXX", "VIX", "IWM", "DIA"}


def allowed_syms():
    """the tickers that may stay in Latin letters: the owner's holdings, the watch list, the S&P 500 list and the index funds"""
    wl = {x.strip().upper() for x in re.split(r"[,\s]+", os.environ.get("WATCHLIST", "")) if x.strip()}
    return IDX_SYMS | set(holdings_list()) | set(lines("sp500.txt")) | set(lines("watch.txt")) | wl


def latin_left(s, allowed=None):
    """the English words of a text that are not tickers (a ticker is written in capitals and is on the lists)"""
    al = allowed_syms() if allowed is None else allowed
    return [w for w in LATIN_RX.findall(s or "") if not (w.isupper() and w.strip(".-") in al)]


def translate_ar(text):
    """Arabic for one short English text, or None. Free services with no key; nothing but the text itself is sent,
    and nothing of it is printed (the run log of a public repository is public)."""
    text = (text or "").strip()
    if not text:
        return None
    if text in TR_CACHE:
        return TR_CACHE[text]
    if TR_OFF:
        return None
    out = None
    for name, base in TR_URLS:
        try:
            r = http_get(base + urllib.parse.quote(text[:450]), timeout=12)
            if name == "google":
                cand = "".join(seg[0] for seg in (r[0] or []) if isinstance(seg, list) and seg and isinstance(seg[0], str))
            else:
                ok200 = str((r or {}).get("responseStatus")) == "200"
                cand = (((r or {}).get("responseData") or {}).get("translatedText") or "") if ok200 else ""
            cand = (cand or "").strip()
            if cand and AR_RX.search(cand) and "MYMEMORY" not in cand.upper():
                out = cand
                break
        except Exception as e:
            print("translate (%s) failed: %s" % (name, type(e).__name__))
    TR_CACHE[text] = out
    return out


KIND_AR = (
    (r"downgrad|cut to (sell|underperform|neutral|hold)", "محلل خفّض تقييم السهم"),
    (r"upgrad|raised to (buy|outperform|overweight)", "محلل رفع تقييم السهم"),
    (r"price target", "محلل غيّر السعر المستهدف للسهم"),
    (r"export (ban|curb|control|restriction)|sanction|tariff", "قيود تصدير أو عقوبات أو رسوم بتطال الشركة"),
    (r"\bceo\b|chief executive|resign|steps? down|stepping down|succession|interim|fired|ousted", "تغيير بإدارة الشركة"),
    (r"investigat|probe|subpoena|lawsuit|\bsues?\b|\bsued\b|fraud|indict|\bdoj\b|\bfbi\b|sec charges", "تحقيق أو دعوى على الشركة"),
    (r"guidance|outlook|forecast", "خبر عن توقعات الشركة"),
    (r"earnings|results|quarter|revenue|\bbeats?\b|\bmiss(es|ed)?\b", "خبر عن نتايج الشركة"),
    (r"offering|dilut|convertible", "الشركة عم تطرح أسهم أو سندات جديدة"),
    (r"acqui|merger|buyout|takeover|\bdeal\b", "صفقة أو استحواذ"),
    (r"\bfda\b|clinical|trial|approv", "خبر دوا أو موافقة أو تجربة سريرية"),
    (r"recall", "سحب منتج من السوق"),
    (r"bankrupt|chapter 11|delist", "إفلاس أو شطب من البورصة"),
    (r"\bhalt", "إيقاف تداول السهم"),
    (r"short seller|short report", "تقرير من بايع على المكشوف"),
)


def kind_ar(text):
    """the kind of one headline, said in Arabic (used when no translation came back)"""
    for rx, ar in KIND_AR:
        if re.search("(?i)" + rx, text or ""):
            return ar
    return "خبر جديد عن الشركة"


def ar_head(text):
    """one headline for the phone, in Arabic: translated; else its kind in Arabic, saying the title was not translated"""
    tr = translate_ar(text)
    if tr:
        tr = arabic_only(tr)
        if tr and AR_RX.search(tr) and not latin_left(tr):
            return tr
    return kind_ar(text) + " (العنوان ما انترجم)"


SRC_AR = {"yahoo": "ياهو", "yahoofinance": "ياهو", "reuters": "رويترز", "bloomberg": "بلومبرغ", "cnbc": "سي إن بي سي",
          "marketwatch": "ماركت ووتش", "seekingalpha": "سيكينغ ألفا", "benzinga": "بنزينغا", "barrons": "بارونز",
          "wsj": "وول ستريت جورنال", "wallstreetjournal": "وول ستريت جورنال", "financialtimes": "فايننشال تايمز",
          "ft": "فايننشال تايمز", "investing": "إنفستنغ", "fool": "موتلي فول", "motleyfool": "موتلي فول", "zacks": "زاكس",
          "thefly": "ذا فلاي", "tipranks": "تيب رانكس", "investorplace": "إنفستور بليس", "businessinsider": "بيزنس إنسايدر",
          "forbes": "فوربس", "ap": "أسوشيتد برس", "associatedpress": "أسوشيتد برس", "cnn": "سي إن إن",
          "foxbusiness": "فوكس بيزنس", "globenewswire": "غلوب نيوزواير", "businesswire": "بيزنس واير",
          "prnewswire": "بي آر نيوزواير", "sec": "هيئة الأوراق المالية الأمريكية", "finnhub": "فينهب", "fintel": "فينتل",
          "gurufocus": "غورو فوكس", "thestreet": "ذا ستريت", "nasdaq": "ناسداك", "morningstar": "مورنينغ ستار",
          "simplywallst": "سيمبلي وول ستريت", "dowjones": "داو جونز", "mtnewswires": "إم تي نيوزوايرز", "proactive": "بروأكتيف",
          "investopedia": "إنفستوبيديا", "techcrunch": "تك كرانش", "theinformation": "ذا إنفورميشن", "axios": "أكسيوس",
          "nytimes": "نيويورك تايمز", "newyorktimes": "نيويورك تايمز", "washingtonpost": "واشنطن بوست", "theverge": "ذا فيرج",
          "electrek": "إلكتريك", "insidermonkey": "إنسايدر مونكي", "247wallst": "24/7 وول ستريت", "chartmill": "تشارت ميل",
          "stocktwits": "ستوك تويتس", "kiplinger": "كيبلينغر", "investors": "إنفستورز بزنس ديلي", "ibd": "إنفستورز بزنس ديلي",
          "accesswire": "أكسس واير", "zerohedge": "زيرو هيدج", "investorsobserver": "إنفستورز أوبزرفر", "quiverquant": "كويفر كوانت"}


def src_ar(src):
    """a news source said in Arabic, or "" when it has no Arabic name"""
    key = re.sub(r"[^a-z0-9]", "", (src or "").lower().replace(".com", ""))
    if not key:
        return ""
    if key in SRC_AR:
        return SRC_AR[key]
    for k, v in SRC_AR.items():
        if len(k) > 4 and k in key:
            return v
    tr = translate_ar(src)
    return tr if tr and AR_RX.search(tr) and not latin_left(tr, set()) else ""


def src_line(src):
    s = src_ar(src)
    return ("\nالمصدر: " + s) if s else ""


def grade_ar(g):
    return {"A": "أ", "B": "ب"}.get(str(g), str(g))


def sum_ar(summary, headline=""):
    """eyes-2.6: the source's own short summary in Arabic, or "" (no translation, no line: never English)"""
    sm = " ".join(str(summary or "").split())[:260]
    if not sm or sm == " ".join(str(headline or "").split()):
        return ""
    tr = translate_ar(sm)
    if not tr:
        return ""
    tr = arabic_only(tr)
    return tr if tr and AR_RX.search(tr) and not latin_left(tr) else ""


MKT_KIND_AR = (
    (r"\bwar\b|invad|invasion|missile|airstrike|attack|explosion|nuclear|martial law|\bcoup\b", "حدث أمني أو عسكري كبير"),
    (r"bank (failure|collapse|run)|\bdefault\b|collapse", "أزمة مالية أو مصرفية"),
    (r"circuit breaker|halt|flash crash|suspended", "توقيف تداول أو هبوط مفاجئ بالسوق"),
    (r"pandemic|lockdown|earthquake|tsunami", "كارثة أو وباء"),
    (r"\bfed\b|federal reserve|powell|fomc|rate (hike|cut|decision)|hikes? rates|cuts? rates|\becb\b|bank of japan|\bboj\b", "خبر عن البنوك المركزية والفايدة"),
    (r"tariff|sanction|export (ban|curb|control)|chip (ban|export)", "رسوم جمركية أو عقوبات أو قيود تصدير"),
    (r"\bcpi\b|inflation", "خبر عن التضخم"),
    (r"jobs report|payrolls|unemployment", "خبر عن الوظايف والبطالة"),
    (r"\bgdp\b|recession", "خبر عن النمو أو الركود"),
    (r"shutdown|debt ceiling|downgrade", "خبر عن الحكومة الأمريكية أو ديونها"),
    (r"treasury yield", "حركة قوية بعوائد السندات"),
    (r"\bopec\b|\boil\b", "حركة قوية بالنفط"),
    (r"plunge|tumble|sink|crash", "السوق عم ينزل بقوة"),
    (r"soar|surge", "السوق عم يطلع بقوة"),
)


def mkt_head(text):
    """eyes-2.6: one market headline for the phone, in Arabic: translated; else its kind in Arabic, saying the title was not translated"""
    tr = translate_ar(text)
    if tr:
        tr = arabic_only(tr)
        if tr and AR_RX.search(tr) and not latin_left(tr):
            return tr
    for rx, ar in MKT_KIND_AR:
        if re.search("(?i)" + rx, text or ""):
            return ar + " (العنوان ما انترجم)"
    return "خبر بيحرّك السوق (العنوان ما انترجم)"


def arabic_only(s, allowed=None):
    """the last check before the phone: each run of English words that is not tickers is translated, or its English words are
    dropped (tickers and numbers stay)"""
    if not s or not latin_left(s, allowed):
        return s
    al = allowed_syms() if allowed is None else allowed

    def keep_word(w):
        return w.isupper() and w.strip(".-") in al

    def fix(m):
        run = m.group(0)
        if all(keep_word(w) for w in LATIN_RX.findall(run)):
            return run
        tr = translate_ar(run)
        if tr and AR_RX.search(tr) and not latin_left(tr, al):
            return tr
        return LATIN_RX.sub(lambda w: w.group(0) if keep_word(w.group(0)) else "", run)
    out = RUN_RX.sub(fix, s)
    return "\n".join(re.sub(r"[ \t]{2,}", " ", ln).strip() for ln in out.split("\n"))


def ring(title, message, priority=3, tags=None, dry=False):
    """send one notification to the owner's phone (ntfy). priority 5 = urgent (loud, through do-not-disturb)."""
    title, message = arabic_only(title), arabic_only(message)   # eyes-2.5: the last check, nothing English but tickers
    message = with_time(message)   # eyes-2.7: no alert without its day and time
    topic = secret("NTFY_TOPIC")
    body = {"topic": topic or "", "title": title, "message": message, "priority": int(priority), "tags": tags or []}
    if PUBLIC_LOG:   # a public repository shows its run log to everyone: no names, no text
        print("RING p%d (text kept out of the public log)" % priority)
    else:
        print("RING p%d | %s | %s" % (priority, title, message.replace("\n", " / ")[:300]))
    if dry or not topic:
        if not topic:
            print("  (no NTFY_TOPIC: not sent)")
        return False
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(NTFY.rstrip("/") + "/", data=data, headers={"User-Agent": UA, "Content-Type": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return 200 <= r.status < 300
        except Exception as e:
            print("  ring failed:", clean_err(e))
            time.sleep(3)
    return False


# ----------------------------------------------------------------------------------------------------------------- data
class Finnhub:
    def __init__(self, key):
        self.key = key
        self.calls = 0
        self.last = 0.0

    def get(self, path, **q):
        wait = PACE - (time.time() - self.last)
        if wait > 0:
            time.sleep(wait)
        q["token"] = self.key
        url = FINNHUB + path + "?" + urllib.parse.urlencode(q)
        self.last = time.time()
        self.calls += 1
        try:
            return http_get(url)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(20)
                self.last = time.time()
                try:
                    return http_get(url)
                except Exception as e2:
                    print("finnhub", path, "" if PUBLIC_LOG else q.get("symbol"), clean_err(e2))
                    return None
            print("finnhub", path, "" if PUBLIC_LOG else q.get("symbol"), clean_err(e))
            return None
        except Exception as e:
            print("finnhub", path, "" if PUBLIC_LOG else q.get("symbol"), clean_err(e))
            return None

    def quote(self, sym):
        r = self.get("/quote", symbol=sym)
        if not r or not r.get("c") or not r.get("pc"):
            return None
        return {"sym": sym, "last": r["c"], "prev": r["pc"], "pct": (r["c"] / r["pc"] - 1) * 100, "high": r.get("h"),
                "low": r.get("l"), "t": r.get("t")}

    def earnings(self, sym, fr, to):
        """dated results of one symbol between two dates (Finnhub earnings calendar): [{"date", "hour"}]"""
        r = self.get("/calendar/earnings", symbol=sym, **{"from": fr.isoformat(), "to": to.isoformat()})
        rows = (r or {}).get("earningsCalendar") if isinstance(r, dict) else None
        return [{"date": str(x.get("date") or ""), "hour": str(x.get("hour") or "")} for x in (rows or []) if x.get("date")]

    def news(self, sym, days=2):
        to = now_ny().date()
        fr = to - dt.timedelta(days=days + 2)
        r = self.get("/company-news", symbol=sym, **{"from": fr.isoformat(), "to": to.isoformat()})
        if not isinstance(r, list):
            return []
        r.sort(key=lambda x: -(x.get("datetime") or 0))
        cut = time.time() - (days + 1) * 86400
        return [{"h": x.get("headline", "")[:160], "sum": " ".join(str(x.get("summary") or "").split())[:260], "src": x.get("source", ""), "at": x.get("datetime")} for x in r
                if (x.get("datetime") or 0) >= cut][:6]


def vix_live():
    """VIX now (Cboe delayed quote, free) or None"""
    try:
        r = http_get("https://cdn.cboe.com/api/global/delayed_quotes/quotes/_VIX.json")
        d = r.get("data") or {}
        return {"last": float(d["current_price"]), "prev": float(d["prev_day_close"])}
    except Exception as e:
        print("vix live:", clean_err(e))
        return None


def vix_history():
    """[(date, close)] from Cboe, else FRED VIXCLS (both free, no key)"""
    rows = []
    try:
        txt = http_get("https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv", raw=True)
        for ln in txt.splitlines()[1:]:
            p = ln.split(",")
            if len(p) >= 5:
                m, d_, y = p[0].split("/")
                rows.append(("%s-%s-%s" % (y, m.zfill(2), d_.zfill(2)), float(p[4])))
    except Exception as e:
        print("vix cboe:", clean_err(e))
    if not rows:
        try:
            txt = http_get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=VIXCLS", raw=True)
            for ln in txt.splitlines()[1:]:
                p = ln.split(",")
                if len(p) == 2 and p[1] not in (".", ""):
                    rows.append((p[0], float(p[1])))
        except Exception as e:
            print("vix fred:", clean_err(e))
    return rows[-400:]


# ----------------------------------------------------------------------------------------------------------------- rules
def is_wave(pct, sym, spy_pct, soxx_pct):
    """the stock fell WITH the market (not on its own story): no more than 1.5 x beta x SPY's fall, or on a chips day
    (SOXX <= -5%) a chips name no more than 1.6 x SOXX's fall"""
    beta = (BETAS.get("beta") or {}).get(sym, DEFAULT_BETA)
    by_beta = spy_pct < 0 and beta > 0 and pct >= WAVE_MULT * beta * spy_pct
    chips = sym in (BETAS.get("chips") or []) and soxx_pct is not None and soxx_pct <= SHOCK["SOXX"] and pct >= CHIPS_MULT * soxx_pct
    return by_beta or chips, beta


def panic_grade(vix, wave_by_beta=True):
    gs = {g["id"]: g for g in (MEASURED.get("panic_rebound") or {}).get("grades", [])}
    if vix is not None and vix >= 30 and wave_by_beta:
        return gs.get("A") or {"id": "A", "win": 0.746, "avg": 4.62, "p10": -7.17}
    return gs.get("B") or {"id": "B", "win": 0.691, "avg": 3.54, "p10": -7.42}


def own_news(heads):
    """headlines that say the stock has its own story (then it is not a wave idea)"""
    return [h for h in heads if OWN_NEWS_RX.search(h.get("h", ""))]


def quiet_scan(hist, members, spy="SPY"):
    """quiet deep drop on the last day of hist: fell >= 12% in 5 sessions, no day in the last 5 with volume >= 2x the
    50-day average, close above its 200-day average. hist = {"dates": [...], "c": {t: [...]}, "v": {t: [...]}}"""
    out = []
    ds = hist.get("dates") or []
    if len(ds) < 206:
        return out
    C, V = hist.get("c") or {}, hist.get("v") or {}
    for t in members:
        c, v = C.get(t), V.get(t)
        if not c or not v or len(c) != len(ds) or c[-1] is None or c[-6] is None:
            continue
        last = c[-1]
        if last < 5:
            continue
        r5 = (last / c[-6] - 1) * 100
        if r5 > -QUIET["B"]:
            continue
        w200 = [x for x in c[-200:] if x]
        if len(w200) < 190 or last <= sum(w200) / len(w200):
            continue
        v50 = [x for x in v[-56:-5] if x]
        vmax5 = max([x for x in v[-5:] if x] or [0])
        if len(v50) < 40 or vmax5 >= 2 * (sum(v50) / len(v50)):
            continue
        # a split or a bad print makes a fake drop: skip any day-to-day jump bigger than 40%
        seg = [x for x in c[-7:] if x]
        if any(abs(seg[i] / seg[i - 1] - 1) > 0.4 for i in range(1, len(seg))):
            continue
        tier = "A" if r5 <= -QUIET["A"] else "B"
        low5 = min(x for x in c[-5:] if x)
        out.append({"t": t, "r5": round(r5, 1), "last": last, "tier": tier, "low5": low5})
    out.sort(key=lambda x: x["r5"])
    return out


def fear_spike(rows):
    """VIX closed >= 30 today for the first time in 20 sessions"""
    if len(rows) < 22:
        return None
    today = rows[-1][1]
    prior = [x[1] for x in rows[-21:-1]]
    if today >= 30 and max(prior) < 30:
        return {"date": rows[-1][0], "vix": today, "level": 40 if today >= 40 else 30}
    return None


def stats_line(win, avg, p10=None):
    s = "من كل 100 مرة ربحت %d، ومعدّل الربح %+.1f%%" % (round(win * 100), avg)
    if p10 is not None:
        s += "، وبأسوأ 10 مرات من كل 100: %+.1f%% أو أسوأ" % p10
    return s


# ----------------------------------------------------------------------------------------------------------------- intraday
def plan_line(q, heads, held, spy_pct=None, soxx_pct=None):
    """owner note 68 (12 Nov 2026: «ما عطاني دخول وخروج»): every move alert ends with an entry line and an exit line. A plan with
    numbers is given only where a measured edge exists (a big fall with the market wave); elsewhere the honest line is «no entry»
    with the exit rule. Numbers: S&P 500 members 2000-2026 (desk lab: panic_rebound, situation_rates)."""
    pct, last = q["pct"], q["last"]
    own = bool(own_news(heads)) or any(CRIT_RX.search(h.get("h", "")) for h in heads)
    if pct < 0:
        wave = (not own) and spy_pct is not None and is_wave(pct, q["sym"], spy_pct, soxx_pct if soxx_pct is not None else 0)[0]
        low = q.get("low")
        if own:
            # owner note 69, lab/own_drop_stop.py (3,571 own-news falls of 10%+ on S&P 500 members, 2000-2026): a stop under the day's
            # low is hit 69 times in 100 within 20 sessions and turns the average from +0.5% to -0.2% (60 sessions: +2.7% to -0.4%);
            # it halves the worst 1 in 10 (-18% to -8%). The size cap protects as well without the cost, so the rule is the size.
            return ("دخول: السبب بيقرر. الوقعة على خبر الشركة نفسها، وبالقياس بيطلع تاني يوم 47 مرة من 100 (معدّل ‎-0.4%‎)، يعني الرقم لحاله ما بيعطي أفضلية: اقرا الخبر، وإذا ما بيضرب شغل الشركة فدفعة أولى صغيرة.\n"
                    "خروج: " + ("إذا السهم عدّى خط التركيز بمحفظتك، احسب قديش دولار بالخطر وقرّر؛ وبلا وقف قريب: الوقف تحت أوطى اليوم بينضرب 69 مرة من 100 خلال شهر، وبيقلب المعدّل لخسارة." if held else "الفكرة بتنكسر إذا الخبر طلع بيضرب شغل الشركة."))
        if wave and pct <= PANIC_DROP:
            g = panic_grade(None)
            if held:
                return ("دخول: عندك منه. دفعة تانية مخططة قبل مسموحة إذا الشركة قوية والنزلة من موجة السوق؛ الزيادة العشوائية غلط.\n"
                        "خروج: خلّي. الوقعة مع موجة السوق بلا خبر خاص، وبالتاريخ بيطلع تاني يوم %d مرة من 100 (معدّل +%.1f%%)." % (round(g["win"] * 100), g["avg"]))
            return ("دخول: قرب السكرة (%s) حوالي %.2f، حجم صغير.\n"
                    "خروج: الطلعة المقاسة سكرة بكرا (بالتاريخ طلع %d مرة من 100، معدّل +%.1f%%)؛ المسك أكتر مسموح إذا السبب بعده قائم. ما في وقف قريب لأنو بينضرب أغلب الأوقات، والحماية من الحجم." % (ny_at_ams(15, 50), last, round(g["win"] * 100), g["avg"]))
        return ("دخول: ما في أفضلية مقاسة لنزلة بهالحجم مع السوق. إذا الشركة قوية فهي فرصة بدفعات، والسبب بيقرر.\n"
                "خروج: " + ("خلّي؛ وإذا عدّى خط التركيز بمحفظتك احسب قديش دولار بالخطر." if held else "الفكرة بتنكسر إذا طلع للنزلة سبب خاص بالشركة."))
    return ("دخول: الطلعة الكبيرة بيوم ما إلها أفضلية مقاسة بعدها (بيسبق السوق 53 مرة من 100 على 40 جلسة). الملاحقة بتكبّر الخطر: استنّى رجعة أو صغّر الحجم.\n"
            "خروج: " + ("إذا صار فوق خط التركيز بمحفظتك، فكّر تاخد ربح الزيادة؛ غير هيك خلّي." if held else "الفكرة بتنكسر إذا رجع تحت سعر افتتاح اليوم."))


def holdings_list():
    return [x.strip().upper() for x in re.split(r"[,\s]+", os.environ.get("HOLDINGS", "")) if x.strip()] or lines("holdings.txt")


# eyes-2.6 (first written 14 Nov 2026 and never uploaded; owner note 84: «أي خبر بيأثّر عالسوق، أي شي بيصير بشكل مفاجئ، لازم يوصلني بسرعة»):
# market-wide breaking news at every check. An ordinary market headline rings at most MKT_DAY_CAP times a day (the owner's note on
# notifications, 21 Oct 2026: a daily cap so they do not pile up); a crisis headline always rings.
MKT_DAY_CAP = 6
MKT_HOT = re.compile(r"(?i)\b(war|invad|invasion|missile|airstrike|attack|explosion|nuclear|martial law|coup|default|bank (failure|collapse|run)|"
                     r"collapse|emergency (rate|meeting|cut)|circuit breaker|trading (halt|halted|suspended)|market halt|flash crash|"
                     r"pandemic|lockdown|earthquake|tsunami)\b")
MKT_RX = re.compile(r"(?i)\b(fed|federal reserve|powell|fomc|rate (hike|cut|decision)|hikes? rates|cuts? rates|ecb|bank of japan|boj|"
                    r"tariff|sanction|export (ban|curb|control)|cpi|inflation|jobs report|payrolls|unemployment rate|gdp|recession|"
                    r"government shutdown|debt ceiling|treasury yields? (surge|jump|spike|soar)|opec|oil (surge|spike|soar|plunge|jumps?)|"
                    r"downgrade[sd]? (the )?(u\.?s\.?|united states)|chip (ban|export)|stocks? (plunge|tumble|sink|crash|soar|surge)|"
                    r"dow (plunges|tumbles|sinks|soars)|nasdaq (plunges|tumbles|sinks|soars)|s&p 500 (plunges|tumbles|sinks|soars))\b")


def market_news_watch(fh, st, n, once, max_rings=3):
    """the general news wire: a headline of the last 25 minutes that moves the whole market rings at once (a crisis word: priority 5).
    Nothing of the wire is printed (the run log of a public repository is public)."""
    try:
        r = fh.get("/news", category="general")
    except Exception as e:
        print("market news failed:", clean_err(e))
        return 0
    if not isinstance(r, list):
        return 0
    seen = st.setdefault("seen_mkt", [])
    cut, rung = time.time() - 25 * 60, 0
    for x in sorted(r, key=lambda y: -(y.get("datetime") or 0)):
        h, at = str(x.get("headline") or "")[:200], x.get("datetime") or 0
        k = str(x.get("id") or h[:80])
        if at < cut or k in seen or not h:
            continue
        hot = bool(MKT_HOT.search(h))
        if not (hot or MKT_RX.search(h)):
            continue
        seen.append(k)
        if rung >= max_rings or (not hot and st.get("mkt_n", 0) >= MKT_DAY_CAP):
            continue
        if not hot:
            st["mkt_n"] = st.get("mkt_n", 0) + 1
        when = stamp_ar(dt.datetime.fromtimestamp(at, NY)) if (at and NY) else ""   # eyes-2.7: the news's own day and time
        sm = sum_ar(x.get("summary"), h)
        msg = mkt_head(h) + (("\nالشرح: " + sm) if sm else "") + src_line(x.get("source") or "") + (("\nالوقت: " + when) if when else "")
        if once(("mkth:" if hot else "mkt:") + k, ("عاجل: " if hot else "") + "خبر بيحرّك السوق", msg, priority=5 if hot else 4,
                tags=["rotating_light" if hot else "newspaper"]):
            rung += 1
    del seen[:-400]
    return rung


def holdings_watch(fh, st, n, once, in_session=True, quotes=None):
    """the owner's holdings: a new critical headline rings at once (priority 5); in the session each new step of the day's move rings."""
    hold = [t for t in holdings_list() if re.fullmatch(r"[A-Z][A-Z.\-]{0,5}", t)][:25]
    seen = st.setdefault("seen_heads", [])
    quotes = quotes if quotes is not None else {}
    mk = {}
    if in_session and hold:
        for s_ in ("SPY", "SOXX"):
            qq = fh.quote(s_)
            mk[s_] = qq["pct"] if qq else None
    newsc, stepped = {}, set()
    for t in hold:
        q = quotes.get(t) or (fh.quote(t) if in_session else None)
        if q:
            quotes[t] = q
            step = max([x for x in MOVE_STEPS if abs(q["pct"]) >= x] or [0])
            if step:
                newsc[t] = fh.news(t, 1)
                if ("hstep:%s:%s:%d" % (t, "d" if q["pct"] < 0 else "u", step)) not in st.get("sent", {}):
                    stepped.add(t)
                word = "نازل" if q["pct"] < 0 else "طالع"
                low = q.get("low") if q["pct"] < 0 else q.get("high")
                once("hstep:%s:%s:%d" % (t, "d" if q["pct"] < 0 else "u", step),
                     "%s %s %+.1f%% (%s)" % (t, word, q["pct"], t12a(n)),
                     "سهم بمحفظتك.\nالسعر %.2f%s.\nعدّى %d%% اليوم.%s\n%s" % (q["last"], (" · أوطى اليوم %.2f" % low) if (low and q["pct"] < 0) else ((" · أعلى اليوم %.2f" % low) if low else ""), int(step),
                      ("\nليش: " + ar_head(newsc[t][0]["h"])) if newsc.get(t) else "", plan_line(q, newsc.get(t) or [], True, mk.get("SPY"), mk.get("SOXX"))),
                     priority=5 if step >= 8 else 4, tags=["rotating_light" if q["pct"] < 0 else "chart_with_upwards_trend"])
        heads = newsc.get(t) if t in newsc else fh.news(t, 1)
        for h in heads[:6]:
            k = "%s|%s" % (t, re.sub(r"\W+", " ", h.get("h", "").lower()).strip()[:90])
            if k in seen:
                continue
            seen.append(k)
            if t in stepped and newsc.get(t) and h is newsc[t][0]:
                continue   # the step alert of this check already carries this headline: one ring, not two
            if CRIT_RX.search(h.get("h", "")) and (time.time() - (h.get("at") or 0)) < 6 * 3600:
                px = ("\nالسعر %.2f (%+.1f%%)" % (q["last"], q["pct"])) if q else ""
                pl = plan_line(q, [h], True, mk.get("SPY"), mk.get("SOXX")) if q else ("دخول: استنّى يفتح السوق ويبيّن ردّ الفعل، والسبب بيقرر.\n"
                     "خروج: إذا السهم فوق خط التركيز بمحفظتك، احسب قديش دولار بالخطر قبل الافتتاح.")
                sm = sum_ar(h.get("sum"), h.get("h"))
                once("hnews:" + k, "عاجل: خبر على %s (%s)" % (t, t12a(n)),
                     "سهم بمحفظتك." + px + "\nالخبر:\n" + ar_head(h.get("h", "")) + (("\nالشرح: " + sm) if sm else "") + src_line(h.get("src", "")) + "\n" + pl,   # eyes-2.6: the source's own short summary under the headline
                     priority=5, tags=["rotating_light"])
    del seen[:-600]
    return quotes


def next_session(d):
    """the next weekday after d (exchange holidays are not known here: a holiday shifts the reminder one day early, never late)"""
    x = d + dt.timedelta(days=1)
    while x.weekday() >= 5:
        x += dt.timedelta(days=1)
    return x


HOUR_AR = {"bmo": "قبل الافتتاح", "amc": "بعد الإغلاق", "dmh": "خلال الجلسة"}


def holdings_events(fh, st, n, once):
    """eyes-2.3 (20 Dec 2026, owner: «كل شي بنقدر نحطه على GitHub حطه»): the dated results of the owner's holdings, free, once a day.
    One ring the session before the report and one on its morning. The report is a coin toss: said, and carried in the size."""
    today = n.date()
    if st.get("cal_day") == today.isoformat():
        return 0
    st["cal_day"] = today.isoformat()
    nxt, rung = next_session(today), 0
    for t in [x for x in holdings_list() if re.fullmatch(r"[A-Z][A-Z.\-]{0,5}", x)][:25]:
        try:
            rows = fh.earnings(t, today, nxt)
        except Exception as e:
            print("calendar", "" if PUBLIC_LOG else t, clean_err(e))
            continue
        for ev in rows[:2]:
            when = HOUR_AR.get(ev["hour"], "")
            if ev["date"] == today.isoformat():
                title, lead = "اليوم نتايج %s%s" % (t, (" (" + when + ")") if when else ""), "النتايج اليوم"
            elif ev["date"] == nxt.isoformat():
                title, lead = "الجلسة الجاية نتايج %s%s" % (t, (" (" + when + ")") if when else ""), "النتايج بـ %s" % ev["date"]
            else:
                continue
            if once("hcal:%s:%s" % (t, ev["date"]) + (":d" if ev["date"] == today.isoformat() else ":p"), title,
                    "سهم بمحفظتك.\n" + lead + ((" " + when) if when else "") + ".\n"
                    "دخول: النتايج رمية. إذا بدّك تدخل قبلها فبحجم أصغر، والأهدى بعدها.\n"
                    "خروج: إذا السهم فوق خط التركيز بمحفظتك، احسب قديش دولار بالخطر قبل النتايج وقرّر.",
                    priority=4, tags=["calendar"]):
                rung += 1
    return rung


def extended(dry=False):
    """outside the session (7:00 AM to 9:33 AM and 4:05 PM to 8:00 PM New York time): the holdings' critical news only."""
    key = secret("FINNHUB_API_KEY")
    if not key:
        return 1
    fh, n = Finnhub(key), now_ny()
    stp = os.path.join(STATE_DIR, "state.json")
    st = load(stp, {})
    today = n.date().isoformat()
    if st.get("day") != today:
        prev = {"day": st.get("day"), "panic_ideas": st.get("panic_ideas") or []}
        st = {"day": today, "sent": {}, "prev": prev if prev["panic_ideas"] else st.get("prev"), "log": [], "seen_heads": st.get("seen_heads", []), "seen_mkt": st.get("seen_mkt", [])}

    def once(k, *a, **kw):
        if k in st["sent"]:
            return False
        ok = ring(*a, dry=dry, **kw)
        st["sent"][k] = n.isoformat()
        st["log"].append({"k": k, "at": n.isoformat(), "title": a[0], "msg": a[1], "p": kw.get("priority", 3)})
        wake_note(st, k, n)
        return ok
    holdings_watch(fh, st, n, once, in_session=False)
    try:
        market_news_watch(fh, st, n, once)   # eyes-2.6: market-wide breaking news outside the session too
    except Exception as e:
        print("market news check failed:", clean_err(e))
    try:
        holdings_events(fh, st, n, once)
    except Exception as e:   # the calendar must never stop the news watch
        print("calendar failed:", clean_err(e))
    wake_flush(st, dry)
    save(stp, st)
    return 0


def intraday(dry=False):
    key = secret("FINNHUB_API_KEY")
    if not key:
        print("no FINNHUB_API_KEY: stop")
        return 1
    fh = Finnhub(key)
    n = now_ny()
    today = n.date().isoformat()
    if n.weekday() >= 5:
        print("weekend: nothing")
        return 0
    if (n.hour, n.minute) < (9, 33) or (n.hour, n.minute) > (16, 5):
        print("outside the session (%s): nothing" % t12a(n))
        return 0
    stp = os.path.join(STATE_DIR, "state.json")
    st = load(stp, {})
    if st.get("day") != today:
        prev = {"day": st.get("day"), "panic_ideas": st.get("panic_ideas") or []}
        st = {"day": today, "sent": {}, "prev": prev if prev["panic_ideas"] else st.get("prev"), "log": [], "seen_heads": st.get("seen_heads", []), "seen_mkt": st.get("seen_mkt", [])}

    def once(k, *a, **kw):
        if k in st["sent"]:
            return False
        ok = ring(*a, dry=dry, **kw)
        st["sent"][k] = n.isoformat()
        st["log"].append({"k": k, "at": n.isoformat(), "title": a[0], "msg": a[1], "p": kw.get("priority", 3)})
        wake_note(st, k, n)
        return ok

    # 0) eyes-2.1: the owner's holdings first (critical news at once, each new step of the move)
    hq = {}
    try:
        hq = holdings_watch(fh, st, n, once, in_session=True)
    except Exception as e:
        print("holdings check failed:", clean_err(e))
    wake_flush(st, dry)
    save(stp, st)

    # 0b) eyes-2.6: market-wide breaking news
    try:
        market_news_watch(fh, st, n, once)
    except Exception as e:
        print("market news check failed:", clean_err(e))
    wake_flush(st, dry)
    save(stp, st)

    # 1) the market
    idx = {s: fh.quote(s) for s in ("SPY", "QQQ", "SOXX")}
    spy = idx.get("SPY")
    if not spy:
        print("no SPY quote: stop")
        wake_flush(st, dry)
        save(stp, st)
        return 1
    # market closed today (holiday): the quote time is not today
    if spy.get("t") and dt.datetime.fromtimestamp(spy["t"], NY).date().isoformat() != today:
        print("SPY quote is not from today: market closed")
        wake_flush(st, dry)
        save(stp, st)
        return 0
    vx = vix_live()
    pct = {s: (q["pct"] if q else None) for s, q in idx.items()}
    st["market"] = {"at": n.isoformat(), "pct": {k: (round(v, 2) if v is not None else None) for k, v in pct.items()},
                    "vix": vx["last"] if vx else None}
    mk = "SPY %+.1f%%، QQQ %+.1f%%، الرقائق %+.1f%%" % (pct["SPY"], pct["QQQ"] or 0, pct["SOXX"] or 0)
    if vx:
        mk += "، الخوف (VIX) %.1f" % vx["last"]
    shock = any(pct.get(s) is not None and pct[s] <= SHOCK[s] for s in SHOCK)
    early = any(pct.get(s) is not None and pct[s] <= EARLY[s] for s in EARLY)
    if shock:
        st["shock"] = True
        g = panic_grade(vx["last"] if vx else None)
        once("shock", "ذعر بالسوق هلّق (%s)" % t12a(n),
             mk + "\nهيدا يوم ذعر حسب القاعدة. ما تبيع بالذعر. من الساعة " + ny_at_ams(14, 30) + " بفتّش أسهم إس آند بي 500 يلي نزلت 10% أو أكتر مع الموجة، "
             "وببعتلك الأفكار لتشتري قبل السكرة وتبيع بكرا عالسكرة.\nالمقاس من 2000: " + stats_line(g["win"], g["avg"], g.get("p10")) + ".",
             priority=5, tags=["rotating_light"])
    elif early:
        once("early", "السوق عم ينزل بقوة (%s)" % t12a(n), mk + "\nلسا مش ذعر. من 2000، 8 من كل 10 مرات متل هيك السوق بيرجع وبيسكّر أحسن من -2%. إذا كمّل برنّ عليك.", priority=3,
             tags=["warning"])
    if vx and vx["last"] >= 30 and vx.get("prev", 0) < 30:
        fs = MEASURED.get("fear_spike_index") or {}
        lv = (fs.get("by_level") or {}).get("vix40" if vx["last"] >= 40 else "vix30") or {}
        once("vix30", "الخوف فوق 30 (%s)" % t12a(n),
             "VIX هلّق %.1f. إذا سكّر فوق 30 وكانت أول مرة بـ20 جلسة، هيدي إشارة الخوف الكبير على المؤشر: QQQ بعد 60 جلسة %+.1f%% (ربح %d من 100). "
             "شرا بالتقسيط: نص عالسكرة ونص إذا نزل كمان 5%%." % (vx["last"], lv.get("qqq_60d", 4.56), round(lv.get("win", 0.69) * 100)),
             priority=4, tags=["chart_with_downwards_trend"])

    # 2) the watch list: big movers and why
    wl = [x.strip().upper() for x in re.split(r"[,\s]+", os.environ.get("WATCHLIST", "")) if x.strip()] or lines("watch.txt")
    watch = [t for t in wl if t not in idx and t not in hq][:30]
    quotes = {}
    for t in watch:
        q = fh.quote(t)
        if q:
            quotes[t] = q
    for t, q in sorted(quotes.items(), key=lambda kv: kv[1]["pct"]):
        if abs(q["pct"]) >= MOVER_PCT:
            heads = fh.news(t, 1)
            why = "\n".join("• " + ar_head(h["h"]) for h in heads[:2]) or "ما لقيت خبر للشركة: الحركة غالباً من السوق أو القطاع."
            if q["pct"] <= -20 and not shock:
                why += "\nوقعة كبيرة على خبر خاص: ما بتنلحق كصفقة سريعة. يلي بيحسمها نوع الشركة وسبب الوقعة: اطلب دراسة من المستشار."
            word = "نازل" if q["pct"] < 0 else "طالع"
            once("mover:" + t, "%s %s %+.1f%% (%s)" % (t, word, q["pct"], t12a(n)), "السعر %.2f.\nليش:\n%s\n%s" % (q["last"], why,
                 plan_line(q, heads, False, (idx.get("SPY") or {}).get("pct"), (idx.get("SOXX") or {}).get("pct"))),
                 priority=3, tags=["mag"])

    # 3) shock day: sweep the S&P 500 for panic-rebound candidates, once, from 2:30 PM
    still = any(pct.get(s) is not None and pct[s] <= SHOCK[s] for s in SHOCK)   # the panic must still be on at sweep time
    if st.get("shock") and still and (n.hour, n.minute) >= SWEEP_FROM and not st.get("swept"):
        st["swept"] = n.isoformat()
        wake_flush(st, dry)
        save(stp, st)
        ideas = sweep(fh, pct, vx, quotes)
        st["panic_ideas"] = ideas
        if ideas:
            g = panic_grade(vx["last"] if vx else None)
            body = []
            for i, x in enumerate(ideas[:5], 1):
                body.append("%d) %s %+.1f%% على %.2f، وقف %.2f" % (i, x["t"], x["pct"], x["last"], x["last"] * 0.92))
            once("panic_ideas", "أفكار يوم الذعر، المقاس: شرا قبل السكرة (%s)" % t12a(n),
                 "\n".join(body) + "\nالمقاس: شرا قبل سكرة اليوم وطلعة بكرا عالسكرة. المسك ليوم تاني نتيجته بالمقاس أضعف. هاي قراءة مقاسة مش أمر، والقرار إلك.\n"
                 "المقاس من 2000 (درجة %s): %s.\nسلة أعمق 5 أسهم: ربح 60 من 100 يوم، معدّل +2.5%%." % (grade_ar(g["id"]), stats_line(g["win"], g["avg"], g.get("p10"))),
                 priority=5, tags=["moneybag"])
        else:
            once("panic_none", "يوم ذعر بلا فكرة نظيفة (%s)" % t12a(n),
                 "فتّشت أسهم إس آند بي 500: ما في سهم نزل 10% مع الموجة بلا خبر خاص فيه. ما في صفقة اليوم.", priority=3)

    # 4) the day after: sell reminder
    prev = st.get("prev") or {}
    if prev.get("panic_ideas") and (n.hour, n.minute) >= SELL_REMIND_AT:
        names = "، ".join(x["t"] for x in prev["panic_ideas"][:5])
        once("sell_reminder", "موعد الطلعة المقاسة لأفكار امبارح (%s)" % t12a(n),
             "%s: موعد الطلعة المقاسة اليوم قبل السكرة. المسك ليوم تاني نتيجته بالمقاس أضعف (ربح 52 من 100 بدل 60). تذكير مش أمر: إذا السبب لسا قايم القرار إلك." % names, priority=5, tags=["bell"])

    if not st["sent"].get("hello"):
        st["sent"]["hello"] = n.isoformat()
        ring("العيون شغّالة (%s)" % t12a(n), mk, priority=1, dry=dry)
    st["calls"] = fh.calls
    wake_flush(st, dry)
    save(stp, st)
    write_day(st)
    print("calls", fh.calls)
    return 0


def sweep(fh, pct, vx, have):
    """S&P 500 members down >= 10% today that fell with the wave and have no story of their own"""
    spy_pct, soxx_pct = pct.get("SPY"), pct.get("SOXX")
    found = []
    for t in lines("sp500.txt"):
        q = have.get(t) or fh.quote(t)
        if not q or q["pct"] > PANIC_DROP:
            continue
        wave, beta = is_wave(q["pct"], t, spy_pct, soxx_pct)
        found.append({"t": t, "pct": round(q["pct"], 2), "last": q["last"], "beta": beta, "wave": wave})
    found.sort(key=lambda x: x["pct"])
    ideas = []
    for x in found:
        if not x["wave"]:
            continue
        heads = fh.news(x["t"], 1)
        own = own_news(heads)
        x["news"] = [h["h"] for h in heads[:3]]
        if own:
            x["own"] = own[0]["h"]
            continue
        ideas.append(x)
        if len(ideas) >= 5:
            break
    print("sweep: %d down >= 10%%, %d ideas" % (len(found), len(ideas)))
    return ideas


# ----------------------------------------------------------------------------------------------------------------- nightly
def grouped(key, day):
    url = MASSIVE + "/v2/aggs/grouped/locale/us/market/stocks/%s?adjusted=true&apiKey=%s" % (day, key)
    try:
        r = http_get(url, timeout=60)
    except Exception as e:
        print("grouped", day, clean_err(e))
        return None
    if r.get("resultsCount", 0) == 0:
        return {}
    return {x["T"]: (x.get("c"), x.get("v")) for x in r.get("results", [])}


def update_hist(key, keep):
    hp = os.path.join(STATE_DIR, "hist.json")
    h = load(hp, {"dates": [], "c": {}, "v": {}})
    have = set(h["dates"])
    n = now_ny()
    end = n.date() if (n.hour, n.minute) >= (16, 30) else n.date() - dt.timedelta(days=1)
    start = end - dt.timedelta(days=380) if len(h["dates"]) < 210 else end - dt.timedelta(days=10)
    days = []
    d = start
    while d <= end:
        if d.weekday() < 5 and d.isoformat() not in have:
            days.append(d.isoformat())
        d += dt.timedelta(days=1)
    print("history: %d days held, %d to fetch" % (len(h["dates"]), len(days)))
    new = {}
    for i, day in enumerate(days):
        g = grouped(key, day)
        if g is None:
            time.sleep(13)
            continue
        if g:
            new[day] = g
        if i < len(days) - 1:
            time.sleep(12.6)   # free plan: 5 calls a minute
    if new:
        dates = sorted(set(h["dates"]) | set(new))[-260:]
        C, V = {}, {}
        for t in keep:
            oc, ov = dict(zip(h["dates"], h["c"].get(t, []))), dict(zip(h["dates"], h["v"].get(t, [])))
            for day, g in new.items():
                if t in g:
                    oc[day], ov[day] = g[t]
            C[t] = [oc.get(x) for x in dates]
            V[t] = [ov.get(x) for x in dates]
        h = {"dates": dates, "c": C, "v": V}
        save(hp, h)
    return h


LEDGER_HORIZON = {"panic": 1, "quiet": 5}
LEDGER_AR = {"panic": "ارتداد بعد الذعر", "quiet": "نزلة هادية"}


def ledger_add(led, kind, day, t, entry):
    """one line per idea the radar sent: written the day it was sent, before the outcome is known"""
    k = "%s:%s:%s" % (kind, day, t)
    if entry and not any(x["k"] == k for x in led["open"] + led["closed"]):
        led["open"].append({"k": k, "kind": kind, "day": day, "t": t, "entry": float(entry)})


def ledger_settle(led, h):
    """eyes-2.3: measure every idea by its path on daily closes (highest and lowest close on the way) and by its last close
    at the measured horizon (1 session for a panic idea, 5 for a quiet drop). Returns the ideas settled in this call."""
    dates, done, still = h.get("dates") or [], [], []
    for x in led["open"]:
        after = [(d, c) for d, c in zip(dates, (h.get("c") or {}).get(x["t"]) or []) if d > x["day"] and c]
        hz = LEDGER_HORIZON.get(x["kind"], 5)
        if len(after) < hz:
            still.append(x)
            continue
        path = [c / x["entry"] - 1 for _, c in after[:hz]]
        x.update({"exit_day": after[hz - 1][0], "ret": round(path[-1] * 100, 2),
                  "max_gain": round(max(path) * 100, 2), "max_fall": round(min(path) * 100, 2)})
        done.append(x)
    led["open"], led["closed"] = still, (led["closed"] + done)[-400:]
    return done


def ledger_tally(led, kind):
    rows = [x for x in led["closed"] if x["kind"] == kind]
    if not rows:
        return None
    return {"n": len(rows), "wins": sum(1 for x in rows if x["ret"] > 0), "avg": sum(x["ret"] for x in rows) / len(rows)}


def ledger_text(done, led):
    body = []
    for x in done[:8]:
        body.append("%s (%s، %s): %+.1f%% يعني %+.0f$ لكل 1000$. عالطريق أعلى سكرة %+.1f%% وأدنى سكرة %+.1f%%." % (
            x["t"], LEDGER_AR.get(x["kind"], x["kind"]), x["day"], x["ret"], x["ret"] * 10, x["max_gain"], x["max_fall"]))
    for kind in ("panic", "quiet"):
        ta = ledger_tally(led, kind)
        if ta:
            body.append("سجل %s لهلّق: %d فكرة، ربح منها %d، المعدّل %+.1f%%%s." % (
                LEDGER_AR[kind], ta["n"], ta["wins"], ta["avg"], " (عيّنة صغيرة)" if ta["n"] < 20 else ""))
    return "\n".join(body)


def nightly(dry=False):
    n = now_ny()
    today = n.date().isoformat()
    key = secret("MASSIVE_API_KEY")
    fkey = secret("FINNHUB_API_KEY")
    members = lines("sp500.txt")
    keep = sorted(set(members) | {"SPY", "QQQ", "SOXX"})
    night = {"day": today, "at": n.isoformat(), "version": VERSION, "quiet": [], "fear": None}
    if key:
        h = update_hist(key, keep)
        if h.get("dates") and h["dates"][-1] == today:
            fh = Finnhub(fkey) if fkey else None
            q = quiet_scan(h, members)
            tiers = {t["id"]: t for t in (MEASURED.get("quiet_drop_bounce") or {}).get("tiers", [])}
            picks = []
            for x in q:
                if fh:
                    heads = fh.news(x["t"], 5)
                    x["news"] = [hh["h"] for hh in heads[:3]]
                    own = own_news(heads)
                    if own:
                        x["own"] = own[0]["h"]
                        continue
                picks.append(x)
                if len(picks) >= 5:
                    break
            night["quiet"] = picks
            lp = os.path.join(STATE_DIR, "ledger.json")
            led = load(lp, {"open": [], "closed": []})
            try:
                done = ledger_settle(led, h)
                stn = load(os.path.join(STATE_DIR, "state.json"), {})
                for x in (stn.get("panic_ideas") or []) if stn.get("day") == today else []:
                    ledger_add(led, "panic", today, x["t"], x.get("last"))
                for x in picks:
                    ledger_add(led, "quiet", today, x["t"], x.get("last"))
                save(lp, led)
                night["ledger"] = {"settled": done, "open": len(led["open"]), "closed": len(led["closed"])}
                if done:
                    ring("نتيجة أفكار الرادار (%d)" % len(done), ledger_text(done, led), priority=3, tags=["bar_chart"], dry=dry)
            except Exception as e:   # the book-keeping must never stop the nightly work
                print("ledger failed:", clean_err(e))
            if picks:
                body = []
                for i, x in enumerate(picks, 1):
                    tr = tiers.get(x["tier"], {})
                    body.append("%d) %s نزل %.1f%% بـ5 جلسات بلا حجم، آخر سعر %.2f، وقف تحت %.2f (درجة %s: ربح %d من 100، معدّل %+.1f%%)" % (
                        i, x["t"], -x["r5"], x["last"], x["low5"] * 0.98, grade_ar(x["tier"]), round(tr.get("win", 0.6) * 100), tr.get("avg", 2.0)))
                ring("نزلة هادية عميقة: فكرة لبكرا عالفتحة",
                     "\n".join(body) + "\nالمقاس: شرا عالفتحة وطلعة بعد 5 جلسات عالسكرة. إذا طلع خبر سيء ورا النزلة، الفكرة بتسقط. قراءة مقاسة مش أمر، والقرار إلك.",
                     priority=4, tags=["chart_with_upwards_trend"], dry=dry)
        else:
            print("no bars for today yet (holiday or late data)")
    else:
        print("no MASSIVE_API_KEY: quiet scan skipped")
    rows = vix_history()
    fs = fear_spike(rows)
    if fs and rows and rows[-1][0] == today:
        lv = ((MEASURED.get("fear_spike_index") or {}).get("by_level") or {}).get("vix40" if fs["level"] == 40 else "vix30") or {}
        night["fear"] = fs
        ring("الخوف سكّر فوق %d لأول مرة بـ20 جلسة" % fs["level"],
             "VIX سكّر %.1f. المقاس من 2000: QQQ بعد 60 جلسة %+.1f%% (ربح %d من 100، أسوأ مرة %+.1f%%). "
             "المقاس كان على شرا QQQ بالتقسيط: نص بكرا ونص إذا نزل كمان 5%%، وطلعة بعد 60 جلسة أو إذا رجع الخوف تحت 20. قراءة مقاسة مش أمر." % (
                 fs["vix"], lv.get("qqq_60d", 4.56), round(lv.get("win", 0.69) * 100), lv.get("worst_60d", -28.6)),
             priority=5, tags=["rotating_light"], dry=dry)
    st = load(os.path.join(STATE_DIR, "state.json"), {})
    night["session"] = {"market": st.get("market"), "rings": st.get("log") if st.get("day") == today else [],
                        "panic_ideas": st.get("panic_ideas") if st.get("day") == today else []}
    os.makedirs(OUT_DIR, exist_ok=True)
    save(os.path.join(OUT_DIR, "day_%s.json" % today), night)
    save(os.path.join(OUT_DIR, "latest.json"), night)
    print("nightly done: quiet %d, fear %s" % (len(night["quiet"]), bool(night["fear"])))
    return 0


# eyes-2.8 (29 Dec 2026): GitHub's own schedule runs hours late, so the chain starts the daily-trade module (day/day.py) itself: New York time
DAY_SLOTS = [((6, 45), "pre"), ((7, 35), "quotes"), ((10, 5), "first"), ((10, 28), "quotes"), ((16, 7), "close")]


def day_due(hm, done):
    """the slots that are due now: at most 25 minutes late, once a day each"""
    m = hm[0] * 60 + hm[1]
    return [("%d:%02d" % at, mode) for at, mode in DAY_SLOTS if 0 <= m - (at[0] * 60 + at[1]) <= 25 and "%d:%02d" % at not in done]


def day_call(n, start=None):
    p = os.path.join(STATE_DIR, "day_calls.json")
    st = load(p, {})
    if st.get("day") != n.date().isoformat():
        st = {"day": n.date().isoformat(), "done": []}
    for at, mode in day_due((n.hour, n.minute), st["done"]):
        st["done"].append(at)
        save(p, st)
        (start or handoff)("day.yml", mode)


def handoff(flow="eyes.yml", mode="session"):
    """start the next job of the chain (GitHub allows a workflow to dispatch itself with its own token)"""
    tok, repo = secret("GH_TOKEN"), os.environ.get("GITHUB_REPOSITORY", "")
    if not tok or not repo:
        print("handoff: no token or repository (not on GitHub): skipped")
        return False
    req = urllib.request.Request("https://api.github.com/repos/%s/actions/workflows/%s/dispatches" % (repo, flow),
                                 data=json.dumps({"ref": os.environ.get("GITHUB_REF_NAME", "main"), "inputs": {"mode": mode}}).encode(),
                                 headers={"User-Agent": UA, "Authorization": "Bearer " + tok, "Accept": "application/vnd.github+json",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            print("handoff: %s %s started" % (flow, mode), r.status)
            return True
    except Exception as e:
        print("handoff failed:", str(e).replace(tok, "***"))
        return False


def session(dry=False, every=300, max_minutes=330, sleep=time.sleep):
    """the chain (public repository): stay awake from Monday morning to Friday evening. In the session one check every 5 minutes;
    after the close the nightly work once; otherwise wait. Before GitHub's 6-hour limit the job starts the next one and stops,
    so the eyes never depend on GitHub's schedule (it fired 2 of about 80 planned checks in two days)."""
    t0 = now_ny()
    cp = os.path.join(STATE_DIR, "chain.json")
    passes = 0
    while True:
        n = now_ny()
        hm = (n.hour, n.minute)
        if n.weekday() >= 5 or (n.weekday() == 4 and hm > (19, 30)):
            print("weekend (%s): the chain stops, Monday's schedule starts it again" % t12a(n))
            return 0
        try:
            day_call(n)
        except Exception as e:
            print("day module not started:", clean_err(e))
        if (9, 33) <= hm <= (16, 5):
            try:
                intraday(dry)
            except Exception as e:   # one bad check must not kill the day
                print("check failed:", clean_err(e))
            passes += 1
            wait = every
        elif (EXT_FROM <= hm < (9, 33) or (16, 5) < hm <= EXT_TO) and not (hm >= (18, 15) and load(cp, {}).get("nightly_day") != n.date().isoformat()):
            try:
                extended(dry)
            except Exception as e:
                print("extended check failed:", clean_err(e))
            wait = every
        elif hm >= (18, 15) and load(cp, {}).get("nightly_day") != n.date().isoformat():
            save(cp, {"nightly_day": n.date().isoformat()})
            try:
                nightly(dry)
            except Exception as e:
                print("nightly failed:", clean_err(e))
            wait = 60
        else:
            wait = every if (9, 0) <= hm < (9, 33) else 2 * every
        if (now_ny() - t0).total_seconds() / 60 >= max_minutes:
            print("handing over after %d checks" % passes)
            handoff()
            return 0
        sleep(wait)


def write_day(st):
    save(os.path.join(OUT_DIR, "today.json"), {"day": st.get("day"), "market": st.get("market"), "rings": st.get("log"),
                                               "panic_ideas": st.get("panic_ideas"), "version": VERSION})


# ----------------------------------------------------------------------------------------------------------------- checks
def selftest():
    ok = True

    def check(name, cond):
        nonlocal ok
        print(("ok   " if cond else "FAIL ") + name)
        ok = ok and cond

    check("measured loaded", bool((MEASURED.get("panic_rebound") or {}).get("grades")))
    check("betas loaded", len((BETAS.get("beta") or {})) > 50)
    check("sp500 list", len(lines("sp500.txt")) > 480)
    check("watch list", isinstance(lines("watch.txt"), list))   # a public repository keeps the list in the WATCHLIST secret
    # wave: SPY -4%, beta 1.5 -> limit -9%: -12% is not wave; beta 2.5 -> -15% limit: -12% is wave
    BETAS.setdefault("beta", {})["ZZZ"] = 2.5
    check("wave by beta", is_wave(-12, "ZZZ", -4, -3)[0])
    check("not wave", not is_wave(-12, "YYY", -4, -3)[0])
    check("chips wave", is_wave(-12, "NVDA", -1, -8)[0] or "NVDA" not in (BETAS.get("chips") or []))
    check("grade A at VIX 35", panic_grade(35)["id"] == "A")
    check("grade B at VIX 25", panic_grade(25)["id"] == "B")
    check("own news", bool(own_news([{"h": "Acme cuts guidance after weak quarter"}])) and not own_news([{"h": "Stocks slide as yields jump"}]))
    # quiet scan on a made-up history: 210 days up slowly, then -16% in 5 quiet days
    ds = ["d%03d" % i for i in range(212)]
    c = [90.0] * 206 + [118, 112, 108, 104, 100.5, 99.0]
    v = [1000.0] * 212
    hq = {"dates": ds, "c": {"QQQ1": c}, "v": {"QQQ1": v}}
    got = quiet_scan(hq, ["QQQ1"])
    check("quiet found", bool(got) and got[0]["tier"] in ("A", "B"))
    hq["v"]["QQQ1"] = [1000.0] * 209 + [5000.0, 1000.0, 1000.0]
    check("loud drop skipped", not quiet_scan(hq, ["QQQ1"]))
    rows = [("x%d" % i, 18.0) for i in range(30)] + [("today", 31.0)]
    check("fear spike", (fear_spike(rows) or {}).get("level") == 30)
    rows2 = rows[:-5] + [("y", 32.0)] + rows[-4:]
    check("not first time", fear_spike(rows2) is None)
    check("12h time", t12(dt.datetime(2026, 11, 5, 14, 45)) == "2:45 بعد الضهر" and t12(dt.datetime(2026, 11, 5, 9, 5)) == "9:05 الصبح")
    check("token hidden", "SECRET123" not in clean_err("http://x?token=SECRET123&a=1"))
    # the chain: 3 checks before the close (one fails and the day goes on), the nightly work once, then the hand-over
    check("critical headline", bool(CRIT_RX.search("Nvidia CEO Jensen Huang resigns, CFO named interim chief")) and bool(CRIT_RX.search("Acme cuts guidance")) and not CRIT_RX.search("Nvidia stock rises with chip rally"))
    # holdings watch with a fake data source: -13% rings the 12% step once, a critical headline rings once
    class FakeFH:
        calls = 0
        def quote(self, t):
            return {"sym": t, "last": 151.0, "prev": 173.7, "pct": -13.1, "high": 160.0, "low": 148.0}
        def news(self, t, d=1):
            return [{"h": "Nvidia CEO Jensen Huang resigns effective immediately", "src": "Reuters", "at": time.time() - 600},
                    {"h": "Nvidia shares in focus", "src": "X", "at": time.time() - 600}]
    os.environ["HOLDINGS"] = "NVDA"
    rings, stt = [], {"sent": {}}
    def fonce(k, *a, **kw):
        if k in stt["sent"]:
            return False
        stt["sent"][k] = 1; rings.append((k, kw.get("priority"))); return True
    nn = dt.datetime(2026, 11, 12, 10, 0)
    holdings_watch(FakeFH(), stt, nn, fonce, in_session=True)
    holdings_watch(FakeFH(), stt, nn, fonce, in_session=True)
    os.environ.pop("HOLDINGS", None)
    check("holdings: step 12 once, loud", [r for r in rings if r[0].startswith("hstep:NVDA:d:12")] == [("hstep:NVDA:d:12", 5)])
    class FCal:
        def earnings(self, t, fr, to):
            return [{"date": next_session(fr).isoformat(), "hour": "amc"}] if t == "NVDA" else []
    os.environ["HOLDINGS"] = "NVDA MU"
    stc, calr = {"sent": {}}, []
    def conce(k, *a, **kw):
        if k in stc["sent"]:
            return False
        stc["sent"][k] = 1
        calr.append((k, a[0], a[1], kw.get("priority")))
        return True
    nfix = dt.datetime(2026, 12, 18, 7, 5, tzinfo=NY)
    holdings_events(FCal(), stc, nfix, conce)
    holdings_events(FCal(), stc, nfix, conce)   # the same day: nothing more is asked or rung
    check("calendar: one ring for the next session's report, after a Friday it is Monday", len(calr) == 1 and "NVDA" in calr[0][1] and "2026-12-21" in calr[0][2] and "بعد الإغلاق" in calr[0][1] and "ممنوع" not in calr[0][2])
    os.environ.pop("HOLDINGS", None)
    stw = {"day": "2026-12-18"}
    for kk in ("hnews:NVDA:abc", "hstep:NVDA:d:5", "mover:MU", "shock", "sell_reminder", "hcal:AMD:2026-12-21:p"):
        wake_note(stw, kk, nfix)
    wp = json.dumps(wake_payload(stw), ensure_ascii=False)
    check("wake: the public file carries kinds and times only, never a ticker",
          all(x not in wp for x in ("NVDA", "MU", "AMD", "abc")) and [x["kind"] for x in wake_payload(stw)["events"]] == ["holdings", "market", "shock"]
          and stw.get("wake_dirty") is True and wake_flush(stw, dry=True) is False)
    led = {"open": [], "closed": []}
    ledger_add(led, "panic", "2026-12-14", "AAA", 100.0)
    ledger_add(led, "panic", "2026-12-14", "AAA", 100.0)      # the same idea is written once
    ledger_add(led, "quiet", "2026-12-14", "BBB", 50.0)
    hfix = {"dates": ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17"],
            "c": {"AAA": [100.0, 104.0, 99.0, 98.0], "BBB": [50.0, 48.0, 52.0, 53.0]}}
    dn = ledger_settle(led, hfix)
    check("ledger: a panic idea settles on the next close, a quiet idea waits for 5 sessions",
          len(dn) == 1 and dn[0]["t"] == "AAA" and dn[0]["ret"] == 4.0 and len(led["open"]) == 1 and led["open"][0]["t"] == "BBB")
    hfix["dates"] += ["2026-12-18", "2026-12-21"]
    hfix["c"]["BBB"] += [51.0, 55.0]
    dn2 = ledger_settle(led, hfix)
    check("ledger: the path keeps the highest and the lowest close on the way",
          len(dn2) == 1 and dn2[0]["ret"] == 10.0 and dn2[0]["max_fall"] == -4.0 and dn2[0]["max_gain"] == 10.0 and dn2[0]["exit_day"] == "2026-12-21")
    lt = ledger_text(dn2, led)
    check("ledger: the result is said in percent and per 1000$, with the tally", "+100$" in lt and "عيّنة صغيرة" in lt and "BBB" in lt)
    pl_own = plan_line({"sym": "NVDA", "pct": -13.1, "last": 151.0, "low": 148.0}, [{"h": "Nvidia CEO resigns"}], True, -0.3, -2.0)
    pl_wave = plan_line({"sym": "ZZZ", "pct": -12.0, "last": 50.0, "low": 49.0}, [{"h": "Stocks slide as yields jump"}], False, -4.0, -3.0)
    pl_up = plan_line({"sym": "CRWV", "pct": 24.7, "last": 60.0}, [], True, 1.0, 6.0)
    check("plan: own news = the cause decides, no near stop, no ban", pl_own.startswith("دخول: السبب بيقرر") and "خط التركيز" in pl_own and "بلا وقف قريب" in pl_own and "ممنوع" not in pl_own)
    check("plan: wave fall = entry near the close, measured exit tomorrow, holding allowed", "دخول: قرب السكرة" in pl_wave and "50.00" in pl_wave and "سكرة بكرا" in pl_wave and "مهما صار" not in pl_wave)
    check("plan: big rise = chasing adds risk, no default no", pl_up.startswith("دخول: الطلعة الكبيرة") and "خط التركيز" in pl_up and "لا تلحق" not in pl_up)
    check("holdings: one ring for the story (the step carries the headline)", len(rings) == 1 and not [r for r in rings if r[0].startswith("hnews:")])
    rings2, st2 = [], {"sent": {}}
    def fonce2(k, *a, **kw):
        if k in st2["sent"]:
            return False
        st2["sent"][k] = 1; rings2.append((k, kw.get("priority"))); return True
    os.environ["HOLDINGS"] = "NVDA"
    holdings_watch(FakeFH(), st2, nn, fonce2, in_session=False)   # before the open: no price, the headline rings alone
    os.environ.pop("HOLDINGS", None)
    check("holdings: critical news before the open rings loud", [p for k, p in rings2 if k.startswith("hnews:")] == [5])
    # eyes-2.5: Arabic only on the phone and Amsterdam time (offline: no translation service is called)
    global TR_OFF
    TR_OFF = True
    a1 = ar_head("Congress passes sweeping AI chip and tool export curbs, sending bill to Trump")
    a2 = ar_head("Cantor Fitzgerald downgrades four AI infrastructure stocks: what to monitor")
    check("arabic: with no translation a headline becomes its kind in Arabic",
          a1.startswith("قيود تصدير") and a2.startswith("محلل خفّض") and not latin_left(a1 + " " + a2, set()))
    check("arabic: sources in Arabic", src_ar("Yahoo") == "ياهو" and src_ar("SeekingAlpha") == "سيكينغ ألفا" and src_ar("Reuters") == "رويترز"
          and src_line("") == "" and src_line("Yahoo") == "\nالمصدر: ياهو")
    check("arabic: the last check keeps tickers and numbers, drops English", arabic_only("NVDA نازل hello world 5%", {"NVDA"}) == "NVDA نازل 5%"
          and arabic_only("SPY +0.6%، QQQ -0.3%، الخوف (VIX) 17.0", {"SPY", "QQQ", "VIX"}) == "SPY +0.6%، QQQ -0.3%، الخوف (VIX) 17.0")
    check("time: Amsterdam on the phone, at night «بالليل»", t12a(dt.datetime(2026, 12, 21, 19, 29, tzinfo=NY)) == "1:29 بالليل"
          and t12a(dt.datetime(2026, 12, 21, 17, 23)) == "11:23 بالليل" and t12(dt.datetime(2026, 11, 5, 21, 50)) == "9:50 المسا")
    os.environ["HOLDINGS"] = "NVDA"
    st3, msgs = {"sent": {}}, []
    def fonce3(k, *a, **kw):
        if k in st3["sent"]:
            return False
        st3["sent"][k] = 1; msgs.append(a); return True
    holdings_watch(FakeFH(), st3, nn, fonce3, in_session=False)
    os.environ.pop("HOLDINGS", None)
    allm = " ".join(a[0] + " " + a[1] for a in msgs)
    check("arabic: the holdings news alert has no English but the ticker, its source in Arabic, Amsterdam time",
          bool(msgs) and not latin_left(allm, {"NVDA"}) and "(4:00 بعد الضهر)" in msgs[0][0] and "المصدر: رويترز" in msgs[0][1])
    pw = plan_line({"sym": "ZZZ", "pct": -12.0, "last": 50.0, "low": 49.0}, [{"h": "Stocks slide as yields jump"}], False, -4.0, -3.0)
    check("plan: the close is said in Amsterdam time", "بنيويورك" not in pw and not latin_left(pw, {"ZZZ"}))
    global intraday, now_ny, nightly, STATE_DIR, extended
    import tempfile
    keep = (intraday, now_ny, nightly, STATE_DIR, extended)
    clock, calls, nights = [dt.datetime(2026, 11, 10, 15, 52)], [], []
    def fake_intraday(dry=False):
        calls.append(clock[0])
        if len(calls) == 2:
            raise RuntimeError("boom")
        return 0
    exts = []
    intraday, now_ny, nightly, STATE_DIR = fake_intraday, (lambda: clock[0]), (lambda dry=False: nights.append(clock[0]) or 0), tempfile.mkdtemp()
    extended = lambda dry=False: exts.append(clock[0]) or 0
    try:
        rc = session(dry=True, sleep=lambda sec: clock.__setitem__(0, clock[0] + dt.timedelta(seconds=sec)))
        clock[0] = dt.datetime(2026, 11, 14, 11, 0)   # a Saturday
        rc2 = session(dry=True, sleep=lambda sec: None)
    finally:
        intraday, now_ny, nightly, STATE_DIR, extended = keep
    check("chain: session checks", rc == 0 and len(calls) == 3)
    check("chain: nightly once", len(nights) == 1 and nights[0].hour == 18)
    check("chain: holdings news after the close", len(exts) > 5 and all((x.hour, x.minute) > (16, 5) for x in exts))
    check("chain: hand-over on time", (clock[0].year, rc2) == (2026, 0))
    # eyes-2.6: the work of 14-17 Nov 2026 that had never been uploaded
    TR_OFF = True
    check("critical: a bare «CEO» or «oust» is not news, a departure is",
          not any(CRIT_RX.search(x) for x in ("Hive CEO says bitcoin will rise next year", "Why this fund manager wants to oust the board, in theory",
                                              "Interim results due next week", "Fidelity CEO says retirement savers should stay the course",
                                              "Acme CEO says company to leave the China market", "Nvidia shares in focus"))
          and all(CRIT_RX.search(x) for x in ("Nvidia CEO Jensen Huang resigns, CFO named interim chief", "Acme CEO stepped down after probe",
                                              "Acme chief executive to retire in March", "Acme names new CEO", "Acme CEO Jane Roe out as board loses patience",
                                              "Acme announces CEO transition", "Acme cuts guidance", "Acme CEO steps aside", "Board ousted the founder")))

    class FakeWire:
        def __init__(self, items):
            self.items = items

        def get(self, path, **q):
            return self.items if (path, q.get("category")) == ("/news", "general") else None
    nowt = time.time()
    wire = [{"id": 1, "headline": "Missile attack hits Gulf oil terminal, crude jumps", "summary": "Crude rose after the strike.", "source": "Reuters", "datetime": nowt - 300},
            {"id": 2, "headline": "Fed cuts rates by a surprise half point", "summary": "", "source": "CNBC", "datetime": nowt - 600},
            {"id": 3, "headline": "Celebrity chef opens a new restaurant", "source": "X", "datetime": nowt - 200},
            {"id": 4, "headline": "Tariff talks collapse", "source": "Bloomberg", "datetime": nowt - 2 * 3600}]
    mk_r, mk_st = [], {"sent": {}}

    def monce(k, *a, **kw):
        if k in mk_st["sent"]:
            return False
        mk_st["sent"][k] = 1
        mk_r.append((k, a[0], a[1], kw.get("priority")))
        return True
    n1 = market_news_watch(FakeWire(wire), mk_st, nn, monce)
    n2 = market_news_watch(FakeWire(wire), mk_st, nn, monce)
    check("market news: a crisis rings loud, a market headline rings, the rest and the old stay silent, nothing twice",
          (n1, n2) == (2, 0) and [(k, p) for k, _, _, p in mk_r] == [("mkth:1", 5), ("mkt:2", 4)])
    check("market news: Arabic only on the phone, the source in Arabic, Amsterdam time",
          len(mk_r) == 2 and all(not latin_left(a + " " + b, set()) for _, a, b, _ in mk_r) and "رويترز" in mk_r[0][2]
          and mk_r[0][1].startswith("عاجل: ") and "الوقت: " in mk_r[0][2] and mk_r[0][2].startswith("حدث أمني") and mk_r[1][2].startswith("خبر عن البنوك المركزية"))
    check("market news: only a crisis wakes the tasks", (wake_kind("mkth:1"), wake_kind("mkt:2")) == ("market", None))
    # eyes-2.8: the daily-trade module starts at its hours, once each
    check("day module: due once, never very late", (day_due((10, 9), []), day_due((10, 9), ["10:05"]), day_due((12, 0), [])) == ([("10:05", "first")], [], []))
    # eyes-2.7: every alert carries its day and time
    if AMS is not None:
        check("time line: the day, the month and the Amsterdam time", stamp_ar(dt.datetime(2026, 12, 24, 14, 15, tzinfo=AMS)) == "24 كانون الأول 2:15 بعد الضهر")
    check("time line: added to an alert that has none, kept when it has its own",
          with_time("خبر").startswith("خبر\nالوقت: ") and any(m in with_time("خبر") for m in AR_MONTHS) and with_time("خبر\nالوقت: هلّق") == "خبر\nالوقت: هلّق")
    check("time line: the market headline says its day", any(m in mk_r[0][2] for m in AR_MONTHS))
    many = [{"id": 100 + i, "headline": "Stocks plunge as inflation jumps %d" % i, "source": "AP", "datetime": nowt - 60} for i in range(6)]
    mk_st2 = {"sent": {}}
    check("market news: at most three rings a check", market_news_watch(FakeWire(many), mk_st2, nn, lambda k, *a, **kw: True) == 3 and len(mk_st2["seen_mkt"]) == 6)
    capst, capr = {"sent": {}}, []

    def conce2(k, *a, **kw):
        capr.append(k)
        return True
    for b in range(4):   # four checks, three fresh ordinary headlines each, then one crisis
        market_news_watch(FakeWire([{"id": 500 + 10 * b + i, "headline": "Fed official says inflation is cooling %d-%d" % (b, i), "source": "AP", "datetime": nowt - 30} for i in range(3)]), capst, nn, conce2)
    market_news_watch(FakeWire([{"id": 900, "headline": "Flash crash hits Asian markets", "source": "AP", "datetime": nowt - 30}]), capst, nn, conce2)
    check("market news: at most six ordinary headlines a day, a crisis still rings",
          len([k for k in capr if k.startswith("mkt:")]) == MKT_DAY_CAP and capr[-1] == "mkth:900" and len(capst["seen_mkt"]) == 13)
    check("market news: a wire that fails stops nothing", market_news_watch(FakeWire(None), {"sent": {}}, nn, monce) == 0)
    check("summary: no translation, no line (never English)", sum_ar("Crude rose after the strike.", "x") == "" and sum_ar("", "x") == "" and sum_ar("same", "same") == "")
    print("SELFTEST", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def main(argv):
    mode = (argv[1] if len(argv) > 1 else "intraday").lower()
    dry = "--dry" in argv
    if mode == "intraday":
        return intraday(dry)
    if mode == "nightly":
        return nightly(dry)
    if mode == "session":
        return session(dry)
    if mode == "test":
        n = now_ny()
        ok = ring("تجربة: العيون موصولة (%s بتوقيت أمستردام)" % t12a(n),
                  "إذا وصلك هالجرس بصوت عالي، كل شي جاهز. وقت الذعر رح يجيك متله، ومعه الأسهم والسعر والوقف.\nتجربة ترجمة خبر: "
                  + ar_head("Congress passes sweeping AI chip and tool export curbs, sending bill to Trump"), priority=5,
                  tags=["white_check_mark"], dry=dry)
        return 0 if ok or dry else 1
    if mode == "selftest":
        return selftest()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
