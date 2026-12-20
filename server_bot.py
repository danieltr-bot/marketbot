"""
Market news bot for Telegram - always-on server version, messages in Hebrew.

Runs 24/7 and sends:
  * market-wide news (Fed, inflation, jobs, oil, indices, geopolitics...)
  * news on relevant stocks: US-listed companies above MIN_MARKET_CAP + your watchlist
  * sharp price moves and price levels you set
  * a daily summary (Mon-Fri)

Settings live in config.json (created on first run) and can be changed from
Telegram: /status /list /add /remove /level /unlevel /help
Secrets come from the environment: TELEGRAM_TOKEN, CHAT_ID
"""
import calendar
import datetime as dt
import html
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

import feedparser
import yfinance as yf

TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
CHAT_ID = os.environ.get("CHAT_ID", "")
DATA_DIR = os.environ.get("DATA_DIR", ".")
NY, IL = ZoneInfo("America/New_York"), ZoneInfo("Asia/Jerusalem")
UTC = dt.timezone.utc

DEFAULT_CONFIG = {
    "watchlist": ["AVGO", "TSM", "MRK", "STX", "COHR", "AMAT", "PANW", "CRWD", "FTNT",
                  "BUG", "HACK", "CIBR", "IHAK", "WCBR"],
    "price_levels": {"BUG": [57.54, 56.92, 52.36]},
    "min_market_cap": 10_000_000_000,
    "move_alerts_main": [3, 5, 10],     # watchlist + 100 largest companies
    "move_alerts_others": [8, 15],      # the other relevant companies
    "max_news_per_hour": 20,            # the rest goes into an hourly headline list
    "news_max_age_hours": 3,
    "summary_time": "23:05",            # Israel time, Mon-Fri
}

FEEDS = [
    ("CNBC", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114"),
    ("CNBC", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664"),
    ("CNBC", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258"),
    ("CNBC", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=15839135"),
    ("CNBC", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=19854910"),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories"),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_realtimeheadlines"),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_marketpulse"),
    ("Investing.com", "https://www.investing.com/rss/news_25.rss"),
    ("Investing.com", "https://www.investing.com/rss/news_14.rss"),
    ("Yahoo Finance", "https://finance.yahoo.com/news/rssindex"),
    ("Seeking Alpha", "https://seekingalpha.com/market_currents.xml"),
    ("הפדרל ריזרב", "https://www.federalreserve.gov/feeds/press_monetary.xml"),
]
FEED_INTERVAL, QUOTE_INTERVAL = 60, 120
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0 Safari/537.36", "Accept-Language": "en-US,en;q=0.9"}
US_EXCHANGES = {"NMS", "NYQ", "NGM", "NCM", "ASE", "PCX", "BTS"}

# (category shown in the message, pattern, weight). First match gives the category.
CATEGORIES = [
    ("🏦 ריבית ופד", r"federal reserve|\bfed\b|\bfomc\b|powell|interest rates?|rate (?:cut|hike)s?|central banks?|\becb\b|bank of japan", 5),
    ("📊 נתוני מאקרו", r"inflation|\bcpi\b|\bppi\b|\bpce\b|jobs report|payrolls?|unemployment|jobless claims|\bgdp\b|retail sales|consumer confidence|recession", 5),
    ("🌍 מדיניות וגאופוליטיקה", r"tariffs?|trade war|sanctions?|export controls?|white house|government shutdown|ceasefire|invasion|missiles?", 4),
    ("🤝 מיזוגים ורכישות", r"\bacquir\w+|acquisition|merger|takeover|buyout|to buy .* for \$", 4),
    ("📑 דוחות", r"earnings|quarterly|revenue|profit|guidance|outlook|forecast|\beps\b|results|\bq[1-4]\b", 3),
    ("⚖️ רגולציה ומשפט", r"antitrust|lawsuit|\bsues?\b|\bsued\b|probe|investigation|\bfda\b|\bsec\b|\bdoj\b|\bftc\b|recall", 3),
    ("👔 הנהלה ועובדים", r"\bceo\b|\bcfo\b|steps down|resigns?|layoffs?|job cuts", 3),
    ("🔒 סייבר", r"data breach|cyberattack|hack(?:ed|ers)|ransomware", 3),
    ("🎯 אנליסטים", r"upgrade[sd]?|downgrade[sd]?|price target", 2),
    ("🛢 סחורות", r"\boil\b|crude|\bopec\b|gold prices?|natural gas", 3),
    ("📈 שוק", r"stock market|stocks|wall street|s&p 500|nasdaq|\bdow\b|treasury|yields?|bitcoin|futures|bond market", 2),
]
CATEGORIES = [(n, re.compile(p, re.I), w) for n, p, w in CATEGORIES]
MARKET_WIDE = {"🏦 ריבית ופד", "📊 נתוני מאקרו", "🌍 מדיניות וגאופוליטיקה", "🛢 סחורות", "📈 שוק"}

JUNK_TITLE = re.compile(
    r"\b\d+ (?:\w+ ){0,4}(?:stocks?|etfs?|shares|reasons|things|ways)\b.*\b(?:buy|own|hold|watch|know|consider|retire)"
    r"|should you (?:buy|invest)|is it too late|better buy|stocks? to buy|buy now\b|here'?s why you"
    r"|where will .* be in|if you('d)? (?:had )?invested|could make you|millionaire|motley fool|jim cramer"
    r"|shareholder alert|class action|investors? (?:alert|who lost)|law (?:firm|offices)|deadline alert"
    r"|horoscope|recipe|my (?:husband|wife|mother|father|son|daughter|brother|sister)|best (?:credit cards|cd rates|savings)"
    r"|mortgage rates today|podcast|transcript", re.I)
JUNK_TEXT = ("cookie", "subscribe", "sign up", "newsletter", "all rights reserved", "click here",
             "javascript", "advertisement", "story continues", "privacy policy", "terms of service",
             "download the app", "log in", "not investment advice")

# Company names that are ordinary words: matched only by ticker, e.g. "(TGT)".
AMBIGUOUS = {"target", "gap", "visa", "block", "ball", "dow", "progressive", "global", "general", "american",
             "national", "united", "first", "southern", "public", "international", "the", "match", "unity", "key",
             "chase", "corning", "citizens", "regions", "principal", "loews", "masco", "nu", "on", "sea", "carrier",
             "realty", "best", "waters", "pool", "post", "snap", "cooper", "cloud", "fox", "news", "republic",
             "consolidated", "cardinal", "travelers", "crown", "williams", "jacobs", "smith", "super", "western",
             "toast", "roper", "a", "royal", "trade", "liberty", "nasdaq", "equitable", "insulet", "entergy",
             "dover", "host", "ally", "unum", "century", "everest", "lincoln", "amer", "reliance", "medline"}
SUFFIX = re.compile(r"[,.]|\b(?:inc|incorporated|corp|corporation|company|co|ltd|limited|plc|holdings?|group|"
                    r"class [a-c]|common stock|n\.?v|s\.?a|ag|the|adr|technologies|platforms|\(the\))\b|\.com", re.I)
ALIASES = {"GOOGL": ["Google", "Alphabet"], "META": ["Meta Platforms", "Facebook", "Meta"], "TSM": ["TSMC"],
           "JPM": ["JPMorgan", "JP Morgan"], "BAC": ["Bank of America"], "GS": ["Goldman Sachs"],
           "MS": ["Morgan Stanley"], "C": ["Citigroup"], "BRK-B": ["Berkshire Hathaway", "Berkshire"],
           "LLY": ["Eli Lilly"], "JNJ": ["Johnson & Johnson"], "PG": ["Procter & Gamble"], "KO": ["Coca-Cola"],
           "XOM": ["Exxon"], "GM": ["General Motors"], "GE": ["GE Aerospace"], "T": ["AT&T"], "DIS": ["Disney"],
           "AMD": ["AMD"], "IBM": ["IBM"], "PANW": ["Palo Alto Networks"], "HD": ["Home Depot"],
           "SMCI": ["Super Micro", "Supermicro"], "TGT": ["Target Corp"], "V": ["Visa Inc"], "AMZN": ["Amazon"],
           "MCD": ["McDonald's"], "WMT": ["Walmart"], "AAPL": ["Apple"]}

lock = threading.RLock()


# ---------------------------------------------------------------- storage
def _path(name):
    return os.path.join(DATA_DIR, name)


def load_json(name, default):
    try:
        with open(_path(name), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except json.JSONDecodeError:
        os.replace(_path(name), _path(name + ".broken"))
        return default


def save_json(name, value):
    tmp = _path(name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _path(name))


config = {}
state = {}
quotes = {}         # ticker -> {name, cap, price, pct, volume}
matchers = []       # [(ticker, compiled regex)]
main_tickers = set()
health = {"started": time.time(), "feeds": {}, "quotes_ok": 0.0, "sent": 0, "warned": 0.0}


def load_all():
    config.clear()
    config.update({**json.loads(json.dumps(DEFAULT_CONFIG)), **load_json("config.json", {})})
    save_json("config.json", config)
    state.clear()
    state.update({"seen": [], "titles": [], "moves": {}, "day_news": [], "overflow": [], "sent_times": [],
                  "level_side": {}, "seeded": False, "summary_date": "", "overflow_at": 0, "offset": 0,
                  **load_json("state.json", {})})


def save_state():
    with lock:
        state["seen"] = state["seen"][-8000:]
        save_json("state.json", state)


# ---------------------------------------------------------------- telegram
def telegram(method, timeout=25, **params):
    data = urllib.parse.urlencode(params).encode()
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    for attempt in range(4):
        try:
            with urllib.request.urlopen(url, data=data, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            body = e.read()[:300].decode("utf-8", "ignore")
            if e.code == 429:
                try:
                    wait = json.loads(body)["parameters"]["retry_after"]
                except Exception:
                    wait = 5
                time.sleep(min(int(wait) + 1, 60))
                continue
            print("telegram", method, e.code, body, flush=True)
            if e.code < 500:
                return {"ok": False, "code": e.code}
        except Exception as e:
            print("telegram", method, type(e).__name__, flush=True)
        time.sleep(2 * (attempt + 1))
    return {"ok": False}


def send(text, silent=False):
    ok = bool(telegram("sendMessage", chat_id=CHAT_ID, text=text[:4096], parse_mode="HTML",
                       disable_web_page_preview="true",
                       disable_notification="true" if silent else "false").get("ok"))
    if ok:
        health["sent"] += 1
    time.sleep(1)
    return ok


def send_lines(header, lines, silent=False):
    chunk, ok = header, True
    for line in lines:
        if len(chunk) + len(line) > 3800:
            ok = send(chunk, silent) and ok
            chunk = header
        chunk += "\n" + line
    return send(chunk, silent) and ok


# ---------------------------------------------------------------- text helpers
def http_get(url, timeout=10, limit=3_000_000):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read(limit)


def clean(text):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def shorten(text, limit):
    """Cut at the end of a sentence where possible, so messages stay readable."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "), cut.rfind(".\n"))
    return cut[:end + 1] if end > limit * 0.5 else cut.rsplit(" ", 1)[0] + "…"


class Paragraphs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.out, self.buf, self.in_p, self.skip = [], [], False, 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.skip += 1
        elif tag == "p":
            self.in_p, self.buf = True, []

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self.skip = max(0, self.skip - 1)
        elif tag == "p" and self.in_p:
            self.in_p = False
            self.out.append(clean("".join(self.buf)))

    def handle_data(self, data):
        if self.in_p and not self.skip:
            self.buf.append(data)


def article_excerpt(url, limit=900):
    if not (url or "").startswith("https://"):
        return ""
    try:
        parser = Paragraphs()
        parser.feed(http_get(url, 8).decode("utf-8", "ignore"))
    except Exception:
        return ""
    good, total = [], 0
    for p in parser.out:
        if len(p) < 60 or any(w in p.lower() for w in JUNK_TEXT):
            continue
        good.append(p)
        total += len(p)
        if total >= limit:
            break
    return shorten("\n\n".join(good), limit)


def translate(text):
    """English -> Hebrew with Google's free endpoint. Returns None on failure."""
    if not text:
        return ""
    data = urllib.parse.urlencode({"client": "gtx", "sl": "en", "tl": "iw", "dt": "t", "q": text}).encode()
    for attempt in range(3):
        try:
            req = urllib.request.Request("https://translate.googleapis.com/translate_a/single", data=data, headers=UA)
            with urllib.request.urlopen(req, timeout=12) as r:
                out = "".join(s[0] for s in json.load(r)[0] if s and s[0]).strip()
            if out:
                return out
        except Exception as e:
            print("translate", type(e).__name__, flush=True)
        time.sleep(2 * (attempt + 1))
    return None


STOP = set("a an the of to in on for and or as at by with from after is are its it be this that says said "
           "will stock stocks shares".split())


def title_key(title):
    return sorted({w for w in re.findall(r"[a-z0-9$%.]+", title.lower()) if w not in STOP and len(w) > 1})


def is_duplicate(title):
    key, cutoff = set(title_key(title)), time.time() - 24 * 3600
    with lock:
        state["titles"] = [x for x in state["titles"] if x[0] > cutoff][-1500:]
        for _, other in state["titles"]:
            o = set(other)
            if key and o and len(key & o) / len(key | o) >= 0.6:
                return True
    return False


# ---------------------------------------------------------------- stocks
def read_quote(q):
    price, pct = q.get("regularMarketPrice"), q.get("regularMarketChangePercent")
    if price is None:
        return None
    return {"name": q.get("shortName") or q.get("longName") or q["symbol"], "cap": q.get("marketCap") or 0,
            "price": float(price), "pct": float(pct or 0), "time": q.get("regularMarketTime") or 0}


def refresh_quotes():
    """All US-listed companies above the size limit, with live prices, plus the watchlist."""
    query = yf.EquityQuery("and", [yf.EquityQuery("eq", ["region", "us"]),
                                   yf.EquityQuery("gte", ["intradaymarketcap", config["min_market_cap"]])])
    fresh, offset = {}, 0
    while offset < 2000:
        page = yf.screen(query, offset=offset, size=250, sortField="intradaymarketcap", sortAsc=False)
        rows = page.get("quotes") or []
        for q in rows:
            if q.get("exchange") in US_EXCHANGES and q.get("symbol"):
                r = read_quote(q)
                if r:
                    fresh[q["symbol"]] = r
        offset += 250
        if len(rows) < 250:
            break
    with lock:
        extra = (set(config["watchlist"]) | set(config["price_levels"]) |
                 {"SPY", "QQQ", "DIA", "IWM", "^VIX", "BTC-USD"}) - set(fresh)
    for t in sorted(extra):
        try:
            fi = yf.Ticker(t).fast_info
            price, prev = float(fi["lastPrice"]), float(fi["previousClose"])
            old = quotes.get(t, {})
            # fast_info has no timestamp; a changed price shows the quote is live.
            changed = not old or old["price"] != price
            fresh[t] = {"name": t, "cap": 0, "price": price, "pct": (price / prev - 1) * 100,
                        "time": time.time() if changed else old["time"]}
        except Exception as e:
            print("quote", t, type(e).__name__, flush=True)
    if len(fresh) < 50:
        raise RuntimeError(f"only {len(fresh)} quotes")
    with lock:
        quotes.clear()
        quotes.update(fresh)
        health["quotes_ok"] = time.time()
        biggest = sorted((t for t in fresh if fresh[t]["cap"]), key=lambda t: -fresh[t]["cap"])
        main_tickers.clear()
        main_tickers.update(biggest[:100], config["watchlist"])


def build_matchers():
    result = []
    with lock:
        items = [(t, q["name"]) for t, q in quotes.items()
                 if not t.startswith("^") and t not in ("SPY", "QQQ", "DIA", "IWM", "BTC-USD")]
    for t, name in items:
        names = list(ALIASES.get(t, []))
        if not names and name != t:
            base = re.sub(r"\s+", " ", SUFFIX.sub(" ", name)).strip(" -&")
            if len(base) > 2 and base.lower() not in AMBIGUOUS:
                names.append(base)
        sym = re.escape(t)
        parts = [rf"\((?:NYSE|NASDAQ|Nasdaq|NasdaqGS)?:?\s*{sym}\)", rf"\${sym}\b"]
        if len(t) >= 3 and t in config["watchlist"] and t not in ("BUG", "HACK"):
            parts.append(rf"\b{sym}\b")
        # Capital first letter, any case after it: matches both "NVIDIA" and "Nvidia".
        parts += [rf"\b{re.escape(n[0])}(?i:{re.escape(n[1:])})(?!\w)" for n in names]
        result.append((t, re.compile("|".join(parts))))
    with lock:
        matchers[:] = result


def find_tickers(text):
    with lock:
        current = list(matchers)
    found = [t for t, rx in current if rx.search(text)]
    if "GOOG" in found and "GOOGL" in found:
        found.remove("GOOG")
    return sorted(found, key=lambda t: (t not in config["watchlist"], -quotes.get(t, {}).get("cap", 0)))


def market_open(now=None):
    now = now or dt.datetime.now(NY)
    return now.weekday() < 5 and dt.time(9, 30) <= now.time() <= dt.time(16, 5)


def check_moves():
    now = dt.datetime.now(NY)
    today = now.date().isoformat()
    lines, hits = [], {}
    with lock:
        if state["moves"].get("date") != today:
            state["moves"] = {"date": today, "hit": {}}
        done = state["moves"]["hit"]
        for t, q in quotes.items():
            if t.startswith("^") or t in ("SPY", "QQQ", "DIA", "IWM", "BTC-USD"):
                continue
            if time.time() - q["time"] > 1800:       # holiday, halt or stale quote
                continue
            steps = config["move_alerts_main"] if t in main_tickers else config["move_alerts_others"]
            hit = max((s for s in steps if abs(q["pct"]) >= s), default=0)
            side = "up" if q["pct"] > 0 else "down"
            if hit > done.get(f"{t}:{side}", 0):
                hits[f"{t}:{side}"] = hit
                lines.append((-abs(q["pct"]), f"{'🟢' if q['pct'] > 0 else '🔴'} <b>{html.escape(t)}</b> "
                              f"({html.escape(q['name'])}) \u200e{q['pct']:+.1f}%\u200e | \u200e${q['price']:,.2f}"))
    if lines and send_lines("⚡ <b>תנועה חדה</b>", [x for _, x in sorted(lines)]):
        with lock:
            state["moves"]["hit"].update(hits)


def check_levels():
    with lock:
        levels = {t: list(v) for t, v in config["price_levels"].items()}
    for t, values in levels.items():
        q = quotes.get(t)
        if not q:
            continue
        for level in values:
            key, side = f"{t}:{level}", "above" if q["price"] >= level else "below"
            before = state["level_side"].get(key)
            if before and before != side:
                word = "עלתה מעל" if side == "above" else "ירדה מתחת ל-"
                if not send(f"🎯 <b>{t}</b> {word} \u200e{level:g}\nהמחיר עכשיו: \u200e${q['price']:,.2f} "
                            f"(\u200e{q['pct']:+.1f}%\u200e היום)"):
                    continue
            state["level_side"][key] = side


# ---------------------------------------------------------------- news
def classify(title, summary):
    for text in (title, summary):
        for name, rx, weight in CATEGORIES:
            if rx.search(text):
                return name, weight
    return "📰 חדשות", 1


def score_item(title, summary, tickers):
    """Returns (category, score) or None when the item is not relevant."""
    if JUNK_TITLE.search(title):
        return None
    category, weight = classify(title, summary)
    if not tickers:
        # Without a relevant company, the headline itself must be about the market.
        if category not in MARKET_WIDE or not any(
                rx.search(title) for n, rx, _ in CATEGORIES if n in MARKET_WIDE):
            return None
    score = weight
    if any(t in config["watchlist"] for t in tickers):
        score += 2
    elif any(t in main_tickers for t in tickers):
        score += 1
    return category, score


def handle_item(uid, title, summary, link, source, published):
    """Filter one raw news item and send it. Network failures leave it unseen, so it is retried."""
    title, summary = clean(title), clean(summary)
    if not title:
        return
    with lock:
        if uid in seen:
            return
    age = (dt.datetime.now(UTC) - published).total_seconds() / 3600 if published else 0
    tickers = find_tickers(title) or find_tickers(summary[:300])
    tickers = tickers[:4]
    verdict = score_item(title, summary, tickers)
    if not state["seeded"] or age > config["news_max_age_hours"] or not verdict or is_duplicate(title):
        remember(uid)
        return
    category, score = verdict
    with lock:
        state["sent_times"] = [x for x in state["sent_times"] if x > time.time() - 3600]
        full = len(state["sent_times"]) >= config["max_news_per_hour"]
    record = {"t": time.time(), "title": title, "tickers": tickers, "score": score}

    if full and score < 5:
        with lock:
            state["overflow"].append(record)
            state["day_news"].append(record)
        remember(uid, title)
        return

    body = article_excerpt(link)
    if len(body) < len(summary):
        body = shorten(summary, 900)
    title_he, body_he = translate(title), translate(body)
    if title_he is None:
        fails[uid] = fails.get(uid, 0) + 1
        if fails[uid] < 5:
            return                                 # retry on a later pass
        title_he, body_he = title, body            # still better than losing the story
    lines = [f"{category}" + (f" | <b>{html.escape(', '.join(tickers))}</b>" if tickers else ""),
             f"<b>{html.escape(title_he)}</b>"]
    if body_he:
        lines += ["", html.escape(body_he)]
    prices = [f"{t}: \u200e${quotes[t]['price']:,.2f} (\u200e{quotes[t]['pct']:+.1f}%\u200e)"
              for t in tickers if t in quotes]
    if prices:
        lines += ["", "💵 " + " · ".join(html.escape(p) for p in prices)]
    when = published.astimezone(IL).strftime("%H:%M") if published else ""
    lines.append(f"<i>{html.escape(source)}{' · ' + when if when else ''}</i>")
    if send("\n".join(lines), silent=score < 4):
        with lock:
            state["sent_times"].append(time.time())
            state["day_news"].append({**record, "title_he": title_he})
        remember(uid, title)


seen = set()
fails = {}


def remember(uid, title=None):
    with lock:
        if uid not in seen:
            seen.add(uid)
            state["seen"].append(uid)
        if title:
            state["titles"].append([time.time(), title_key(title)])
        fails.pop(uid, None)


def poll_feed(source, url):
    try:
        feed = feedparser.parse(http_get(url, 12))
        if not feed.entries:
            raise ValueError("empty feed")
    except Exception as e:
        print("feed", source, url[-40:], type(e).__name__, getattr(e, "code", ""), flush=True)
        return
    health["feeds"][url] = time.time()
    for e in reversed(feed.entries[:40]):
        stamp = e.get("published_parsed") or e.get("updated_parsed")
        published = dt.datetime.fromtimestamp(calendar.timegm(stamp), UTC) if stamp else None
        try:
            handle_item(e.get("id") or e.get("link") or e.get("title", ""), e.get("title", ""),
                        e.get("summary", ""), e.get("link", ""), source, published)
        except Exception as err:
            print("item", type(err).__name__, err, flush=True)


def poll_ticker(ticker):
    for item in yf.Ticker(ticker).news or []:
        c = item.get("content") or item
        link = (c.get("canonicalUrl") or {}).get("url") or (c.get("clickThroughUrl") or {}).get("url") or ""
        published = None
        if c.get("pubDate"):
            published = dt.datetime.fromisoformat(c["pubDate"].replace("Z", "+00:00"))
        handle_item(item.get("id") or link, c.get("title") or "", c.get("summary") or c.get("description") or "",
                    link, (c.get("provider") or {}).get("displayName") or "Yahoo Finance", published)


def flush_overflow():
    """Once an hour: headlines that were over the hourly limit, as one quiet message."""
    with lock:
        if not state["overflow"] or time.time() - state["overflow_at"] < 3600:
            return
        batch = sorted(state["overflow"], key=lambda r: -r["score"])[:15]
    lines = []
    for r in batch:
        he = translate(r["title"])
        tag = f"<b>{html.escape(', '.join(r['tickers']))}</b>: " if r["tickers"] else ""
        lines.append(f"• {tag}{html.escape(he or r['title'])}")
    if send_lines("🗞 <b>עוד כותרות מהשעה האחרונה</b>", lines, silent=True):
        with lock:
            state["overflow"], state["overflow_at"] = [], time.time()


def daily_summary(now=None):
    now = now or dt.datetime.now(IL)
    today = now.date().isoformat()
    if now.weekday() >= 5 or now.strftime("%H:%M") < config["summary_time"] or state["summary_date"] == today:
        return
    with lock:
        day = [r for r in state["day_news"] if r["t"] > time.time() - 24 * 3600]
        state["day_news"] = day
        rows = {t: dict(q) for t, q in quotes.items()}
    names = [("SPY", "S&P 500"), ("QQQ", "נאסד\"ק 100"), ("DIA", "דאו ג'ונס"), ("IWM", "ראסל 2000"),
             ("^VIX", "מדד הפחד VIX"), ("BTC-USD", "ביטקוין")]
    lines = [f"{label}: \u200e{rows[t]['pct']:+.2f}%" for t, label in names if t in rows]
    top = sorted(day, key=lambda r: (-r["score"], -r["t"]))[:5]
    if top:
        lines += ["", "<b>5 הידיעות הבולטות</b>"]
        for i, r in enumerate(top, 1):
            he = r.get("title_he") or translate(r["title"]) or r["title"]
            tag = f" ({html.escape(', '.join(r['tickers']))})" if r["tickers"] else ""
            lines.append(f"{i}. {html.escape(he)}{tag}")
    big = [(t, q) for t, q in rows.items() if t in main_tickers and q["cap"]]
    big.sort(key=lambda x: x[1]["pct"])
    if len(big) >= 10:
        fmt = lambda part: " · ".join(f"{t} \u200e{q['pct']:+.1f}%\u200e" for t, q in part)
        lines += ["", "<b>עלו הכי הרבה:</b> " + fmt(big[::-1][:5]), "<b>ירדו הכי הרבה:</b> " + fmt(big[:5])]
    mine = [(t, rows[t]) for t in config["watchlist"] if t in rows]
    if mine:
        lines += ["", "<b>הרשימה שלך:</b>"] + [f"{t} \u200e{q['pct']:+.1f}%\u200e | \u200e${q['price']:,.2f}"
                                               for t, q in sorted(mine, key=lambda x: -x[1]["pct"])]
    if send_lines(f"🌙 <b>סיכום היום · {now.strftime('%d.%m')}</b>", lines):
        state["summary_date"] = today
        save_state()


# ---------------------------------------------------------------- commands
HELP = ("<b>פקודות</b>\n/status – האם הכול עובד\n/list – המניות והרמות שלך\n/add NVDA – הוספת מניה\n"
        "/remove NVDA – הסרת מניה\n/level BUG 57.54 – התראה כשהמחיר חוצה רמה\n/unlevel BUG – מחיקת הרמות")


def ago(stamp):
    return "עוד לא" if not stamp else f"לפני {int((time.time() - stamp) // 60)} דק'"


def command(text):
    parts = text.strip().split()
    if not parts:
        return HELP
    cmd, args = parts[0].split("@")[0].lower(), parts[1:]
    ticker = args[0].upper().replace(".", "-") if args else ""
    if cmd in ("/add", "/remove", "/level", "/unlevel") and not re.fullmatch(r"[A-Z][A-Z0-9-]{0,7}", ticker):
        return "צריך לכתוב טיקר באנגלית, למשל: /add NVDA"
    with lock:
        wl, lv = config["watchlist"], config["price_levels"]
        if cmd == "/status":
            working = sum(1 for x in health["feeds"].values() if time.time() - x < 900)
            return (f"✅ הבוט פועל {int((time.time() - health['started']) // 3600)} שעות\n"
                    f"מקורות חדשות פעילים: {working} מתוך {len(FEEDS)}\nמחירים עודכנו: {ago(health['quotes_ok'])}\n"
                    f"מניות במעקב: {len(quotes)}\nהודעות שנשלחו מאז ההפעלה: {health['sent']}")
        if cmd == "/list":
            rows = "\n".join(f"{t}: {', '.join(f'{x:g}' for x in v)}" for t, v in lv.items()) or "אין"
            return f"<b>המניות שלך:</b> {', '.join(wl) or 'אין'}\n<b>רמות מחיר:</b>\n{rows}"
        if cmd == "/add":
            if ticker not in wl:
                wl.append(ticker)
            reply = f"✅ {ticker} נוספה"
        elif cmd == "/remove":
            if ticker in wl:
                wl.remove(ticker)
            reply = f"✅ {ticker} הוסרה"
        elif cmd == "/level":
            try:
                level = float(args[1])
                assert 0 < level < 1e7
            except (IndexError, ValueError, AssertionError):
                return "צריך לכתוב גם מחיר, למשל: /level BUG 57.54"
            if level not in lv.setdefault(ticker, []):
                lv[ticker].append(level)
            reply = f"✅ אתריע כש-{ticker} חוצה את {level:g}"
        elif cmd == "/unlevel":
            lv.pop(ticker, None)
            for key in [k for k in state["level_side"] if k.startswith(ticker + ":")]:
                del state["level_side"][key]
            reply = f"✅ הרמות של {ticker} נמחקו"
        else:
            return HELP
        save_json("config.json", config)
    return reply


def command_loop():
    while True:
        try:
            for u in telegram_updates(state["offset"]):
                state["offset"] = u["update_id"] + 1
                msg = u.get("message") or {}
                if str((msg.get("chat") or {}).get("id")) == str(CHAT_ID) and msg.get("text"):
                    send(command(msg["text"]))      # only the owner's chat is answered
        except Exception as e:
            print("commands", type(e).__name__, flush=True)
            time.sleep(10)


def telegram_updates(offset):
    data = urllib.parse.urlencode({"offset": offset, "timeout": 25}).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{TOKEN}/getUpdates", data=data, timeout=40) as r:
        return json.load(r).get("result", [])


# ---------------------------------------------------------------- main loops
def forever(name, step, interval):
    while True:
        start = time.time()
        try:
            step()
        except Exception as e:
            print(name, type(e).__name__, e, flush=True)
        time.sleep(max(1, interval - (time.time() - start)))


def quote_step():
    refresh_quotes()
    if not matchers or time.time() - health.get("matchers", 0) > 3600:
        build_matchers()
        health["matchers"] = time.time()
    if market_open():
        check_moves()
        check_levels()


rotation = []


def news_step():
    if not matchers and time.time() - health["started"] < 600:
        return                                     # wait for the company list (up to 10 minutes)
    for source, url in FEEDS:
        poll_feed(source, url)
    if not rotation:
        with lock:
            rotation.extend(sorted(main_tickers, key=lambda t: t not in config["watchlist"]))
    for _ in range(len(rotation) if not state["seeded"] else min(25, len(rotation))):
        t = rotation.pop(0)
        try:
            poll_ticker(t)
        except Exception as e:
            print("ticker news", t, type(e).__name__, flush=True)
    if not state["seeded"]:
        if not health["feeds"]:
            return
        state["seeded"] = True
        send("✅ <b>הבוט פועל</b>\nמעכשיו יגיעו לכאן חדשות שוק וחדשות על מניות רלוונטיות, בעברית.\n\n" + HELP)
    flush_overflow()
    daily_summary()
    save_state()
    last_ok = max(health["feeds"].values(), default=health["started"])
    if time.time() - last_ok > 3600 and time.time() - health["warned"] > 12 * 3600:
        if send("⚠️ כבר שעה שאף מקור חדשות לא עונה. ייתכן שהחדשות לא מגיעות."):
            health["warned"] = time.time()


def main():
    if not TOKEN or not CHAT_ID:
        raise SystemExit("TELEGRAM_TOKEN and CHAT_ID are required")
    load_all()
    seen.update(state["seen"])
    threading.Thread(target=command_loop, daemon=True).start()
    threading.Thread(target=forever, args=("quotes", quote_step, QUOTE_INTERVAL), daemon=True).start()
    forever("news", news_step, FEED_INTERVAL)


if __name__ == "__main__":
    main()
