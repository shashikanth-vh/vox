"""The live channel: news read as it is published, all day, instead of searched for at night.

WHY. The monitor searches each firm's NAME once a night, and the search agents (Claude,
Grok) did the same from outside. A name search finds a story only after an index has
caught up with it, and only under the name we asked for. On 18 Dec 2026 a Claude run
searched 75 firms (196 queries) and found three stories, all three already on file.
Searching firm by firm finds what we have.

The channel turns it round. Every few minutes it reads the publishers' own feeds (the
business, energy, legal and regional desks; the exchange's announcements) and a few
sector-wide searches with no firm name in them ("solar insolvency", in English and the
regional languages). It then asks one question of each new story: does it name one of
our firms? A match is filed at once, through the monitor's own door (``_file_all``):
the same name rules, the same dedupe, and the analyst reads it first when one is set
up. A feed story is on the desk minutes after it is published, not the next morning.
Each filing keeps ``seen_at`` and ``published_at``, so the screen can show how early it
was caught.

The official sources (SEBI, IBBI, NSE) used to be read only with the night's batches.
The channel reads them once an hour, all day.

Nothing is guessed. A feed that fails is named with its reason in the status; a story
with no date counts as published when it was first seen; a story older than
``max_age_days`` is recorded as seen and not filed (the night's search and the
history pass own the past).
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

# Fetched XML is parsed with defusedxml: entity expansion and external references
# in a feed are refused instead of expanded.
from defusedxml.ElementTree import fromstring as parse_xml
from evam_backend_core.logging import get_logger

from app.news.schedules import desk_tz, trading_name
from app.news.search import GOOGLE_NEWS, _domain, _unwrapped
from app.news.triage import triage

log = get_logger("pulse.live")

# A browser's agent: several publishers answer a bot-named client with 403.
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0 Safari/537.36"}


@dataclass(frozen=True)
class Feed:
    name: str
    url: str
    # "news" files every story that names a firm. "filings" (an exchange's announcement
    # list) files only what the headline rules call adverse: a listed firm's board-meeting
    # notices are not news.
    kind: str = "news"


# Probed from cipher-test on 18 Dec 2026: each answered 200 with dated items. Left out
# because they refuse a cloud host or serve broken XML: Moneycontrol, BSE, ET Auto,
# Iamrenew, Tribune, DNA, Moneylife (403); Financial Express, ETV Bharat, Down To Earth,
# Loksatta, Eenadu (bad XML); ThePrint, Taxscan, Indian Kanoon (Cloudflare).
FEEDS: tuple[Feed, ...] = (
    Feed("ET Companies", "https://economictimes.indiatimes.com/news/company/rssfeeds/2143429.cms"),
    Feed("ET Markets", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms"),
    Feed("ET Renewables", "https://economictimes.indiatimes.com/industry/renewables/rssfeeds/81585238.cms"),
    Feed("ET Energy", "https://economictimes.indiatimes.com/industry/energy/rssfeeds/13358350.cms"),
    Feed("ET Startups", "https://economictimes.indiatimes.com/tech/startups/rssfeeds/78570540.cms"),
    Feed("ET EnergyWorld", "https://energy.economictimes.indiatimes.com/rss/recentstories"),
    Feed("ET EnergyWorld renewables", "https://energy.economictimes.indiatimes.com/rss/renewable"),
    Feed("ET BFSI", "https://bfsi.economictimes.indiatimes.com/rss/topstories"),
    Feed("ET Infra", "https://infra.economictimes.indiatimes.com/rss/topstories"),
    Feed("Business Standard", "https://www.business-standard.com/rss/companies-101.rss"),
    Feed("Mint", "https://www.livemint.com/rss/companies"),
    Feed("BusinessLine", "https://www.thehindubusinessline.com/companies/feeder/default.rss"),
    Feed("The Hindu Business", "https://www.thehindu.com/business/feeder/default.rss"),
    Feed("Times of India Business", "https://timesofindia.indiatimes.com/rssfeeds/1898055.cms"),
    Feed("NDTV Profit", "https://feeds.feedburner.com/ndtvprofit-latest"),
    Feed("CNBC-TV18", "https://www.cnbctv18.com/commonfeeds/v1/cne/rss/business.xml"),
    Feed("Business Today", "https://www.businesstoday.in/rssfeeds/?id=home"),
    Feed("Free Press Journal", "https://www.freepressjournal.in/stories.rss"),
    Feed("New Indian Express", "https://www.newindianexpress.com/business/rssfeed/?id=180&getXmlFeed=true"),
    Feed("Hindustan Times Business", "https://www.hindustantimes.com/feeds/rss/business/rssfeed.xml"),
    Feed("Indian Express Business", "https://www.indianexpress.com/section/business/feed/"),
    Feed("Mercom India", "https://www.mercomindia.com/feed"),
    Feed("Mercom Capital", "https://mercomcapital.com/feed/"),
    Feed("SolarQuarter", "https://solarquarter.com/feed/"),
    Feed("pv magazine India", "https://www.pv-magazine-india.com/feed/"),
    Feed("Saur Energy", "https://www.saurenergy.com/rss"),
    Feed("Renewable Watch", "https://renewablewatch.in/feed/"),
    Feed("EQ Mag", "https://www.eqmagpro.com/feed/"),
    Feed("ChiniMandi", "https://www.chinimandi.com/feed/"),
    Feed("EVreporter", "https://evreporter.com/feed/"),
    Feed("eMobility+", "https://emobilityplus.com/feed/"),
    Feed("Energy-Storage.news", "https://www.energy-storage.news/feed/"),
    Feed("PV Tech", "https://www.pv-tech.org/feed/"),
    Feed("electrive", "https://www.electrive.com/feed/"),
    Feed("Carbon Brief", "https://www.carbonbrief.org/feed/"),
    Feed("Entrackr", "https://entrackr.com/rss"),
    Feed("Inc42", "https://inc42.com/feed/"),
    Feed("YourStory", "https://yourstory.com/feed"),
    Feed("MediaNama", "https://www.medianama.com/feed/"),
    Feed("LiveLaw", "https://www.livelaw.in/feeds.xml"),
    Feed("LiveLaw Business", "https://www.livelawbiz.com/feeds.xml"),
    Feed("IBC Laws", "https://ibclaw.in/feed/"),
    Feed("Dainik Bhaskar Business", "https://www.bhaskar.com/rss-v1--category-1051.xml"),
    Feed("Amar Ujala Business", "https://www.amarujala.com/rss/business.xml"),
    Feed("Dainik Jagran", "https://rss.jagran.com/rss/news/national.xml"),
    Feed("Manorama Business", "https://www.manoramaonline.com/business.feeds.rss.xml"),
    Feed("Sakshi", "https://www.sakshi.com/rss.xml"),
    Feed("RBI press releases", "https://www.rbi.org.in/pressreleases_rss.xml"),
    Feed("NSE announcements",
         "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml", "filings"),
)

# Sector-wide searches with no firm name: what a firm's own name search misses when a
# story names it only in passing, or a feed we do not read carries it. Google News,
# last day only. A few per cycle, in turn, well inside the hourly Google budget.
_ADVERSE = ("(insolvency OR NCLT OR default OR fraud OR raid OR downgrade OR SEBI OR "
            "arrested OR penalty OR blacklisted OR lawsuit OR shutdown)")
_BUSINESS = "(funding OR raises OR acquires OR order OR IPO OR rating OR commissioned)"
_SECTORS = ('solar', '"renewable energy"', '"electric vehicle" OR EV', '"battery storage" OR BESS',
            'biogas OR CBG OR ethanol', '"wind energy"', '"green hydrogen"',
            '"solar EPC" OR "power EPC"', 'recycling OR "waste management"',
            '"water treatment"', '"rooftop solar"', '"EV charging"', '"solar module"',
            'cleantech startup')
SECTOR_QUERIES: tuple[str, ...] = (
    *(f"{s} {_ADVERSE} india" for s in _SECTORS),
    *(f"{s} {_BUSINESS} india" for s in _SECTORS[:8]),
    # The regional press reaches a district-level default or raid days before English.
    "सोलर कंपनी (दिवालिया OR धोखाधड़ी OR छापा OR गिरफ्तार OR डिफॉल्ट)",
    "इलेक्ट्रिक वाहन कंपनी (धोखाधड़ी OR छापा OR दिवालिया)",
    "सौर ऊर्जा कंपनी (घोटाला OR छापेमारी OR एनसीएलटी)",
    "सोलर कंपनी (फसवणूक OR छापा OR दिवाळखोरी)",
    "સોલાર કંપની (છેતરપિંડી OR દરોડા OR નાદારી)",
    "சோலார் நிறுவனம் (மோசடி OR சோதனை OR திவால்)",
    "సోలార్ కంపెనీ (మోసం OR దాడులు OR దివాలా)",
    "ಸೋಲಾರ್ ಕಂಪನಿ (ವಂಚನೆ OR ದಾಳಿ OR ದಿವಾಳಿ)",
)


@dataclass
class LiveConfig:
    enabled: bool = True
    every_s: int = 300
    # Google searches a cycle (sector queries, in turn): 4 every 5 minutes is 48 an hour,
    # well inside the 300 an hour the night's batches use and Google tolerates.
    google_per_cycle: int = 4
    # The official sources (SEBI, IBBI, NSE) are read again when their last read is
    # older than this.
    official_every_s: int = 3600
    # A story older than this is recorded as seen and not filed.
    max_age_days: float = 3.0
    extra_feeds: tuple[Feed, ...] = field(default_factory=tuple)

    def feeds(self) -> tuple[Feed, ...]:
        return FEEDS + self.extra_feeds


def parse_extra_feeds(spec: str) -> tuple[Feed, ...]:
    """``name|url`` pairs, comma separated (``PULSE_LIVE_EXTRA_FEEDS``). A pair without
    an http(s) URL is ignored."""
    out = []
    for part in (spec or "").split(","):
        name, _, url = part.partition("|")
        if url.strip().startswith(("http://", "https://")):
            out.append(Feed(name.strip() or _domain(url.strip()), url.strip()))
    return tuple(out)


# ------------------------------------------------------------------------ parsing
def _when_ts(text: str | None) -> float | None:
    """A feed's date (RFC 822 or ISO 8601) as epoch seconds, or None."""
    s = (text or "").strip()
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError, IndexError):
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=UTC)
    return d.timestamp()


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def parse_feed(xml_text: str, via: str) -> list[dict[str, Any]]:
    """RSS items and Atom entries, in one shape: title, url, source, snippet, when
    (YYYYMMDD) and published (epoch, or None when the feed gave no date). Raises on a
    body that is not XML, for the caller to report as that feed's failure."""
    # The standard parser refuses external entities and DTD fetches; a hostile feed
    # can cost a parse, not a file read. Bounded by the HTTP body anyway.
    root = parse_xml(xml_text)
    out: list[dict[str, Any]] = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        title = link = desc = source = ""
        published: float | None = None
        for ch in el:
            name = _local(ch.tag)
            if name == "title":
                title = "".join(ch.itertext()).strip()
            elif name == "link":
                link = (ch.get("href") or ch.text or "").strip() or link
            elif name in ("description", "summary", "content", "encoded") and not desc:
                desc = "".join(ch.itertext())
            elif name == "source" and ch.text:
                source = ch.text.strip()
            elif name in ("pubdate", "published", "updated", "date") and published is None:
                published = _when_ts(ch.text)
        link = _unwrapped(link)
        if not title or not link.startswith("http"):
            continue
        source = source or _domain(link)
        if source and title.endswith(" - " + source):
            title = title[: -(len(source) + 3)].strip()
        snippet = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", desc)).strip()[:500]
        # The desk's day: a story out at 01:00 IST is that day's news, not the day before.
        when = (datetime.fromtimestamp(published, desk_tz()).strftime("%Y%m%d")
                if published else "")
        out.append({"title": title, "url": link, "source": source, "snippet": snippet,
                    "when": when, "published": published, "via": via})
    return out


def seen_key(item: dict[str, Any]) -> str:
    """One story, once: the normalised headline (the same story reaches us from a
    feed and a search under two URLs), else the URL."""
    ident = re.sub(r"[^a-z0-9ऀ-෿]+", "", str(item.get("title") or "").lower())[:100]
    return hashlib.sha256((ident or str(item.get("url") or "")).encode()).hexdigest()[:16]


def _words(text: str) -> str:
    return " " + " ".join(re.findall(r"[a-z0-9&]+", (text or "").lower())) + " "


class Matcher:
    """Which watched firms a story names. A cheap word test picks the candidates; the
    monitor's own rules (``about_firm``) decide, so a feed story is held to the same
    test as a searched one."""

    def __init__(self, firms: list[dict[str, Any]]) -> None:
        # Imported here: the monitor imports this module's neighbours, not the other way.
        from app.news.monitor import firm_names

        self.entries: list[tuple[dict[str, Any], list[str], str | None, list[str]]] = []
        for f in firms:
            names, short, _aliases = firm_names(f)
            needles = {_words(n) for n in names}
            # A firm whose names are all everyday phrases is matched only on its
            # registered name with the suffix (``_registered`` in the monitor).
            for full in (str(f.get("legal_name") or ""), str(f.get("name") or "")):
                core = trading_name(full)
                if core and core.casefold() != full.strip().casefold():
                    needles.add(_words(core))
            needles = {n for n in needles if n.strip()}
            if needles:
                self.entries.append((f, names, short, sorted(needles)))

    def firms_in(self, item: dict[str, Any]) -> list[tuple[dict[str, Any], str]]:
        """(firm, the name it was matched under) for every firm the story is about."""
        from app.news.monitor import about_firm

        text = _words(f"{item.get('title', '')} {item.get('snippet', '')}")
        out = []
        for f, names, short, needles in self.entries:
            hit = next((n for n in needles if n in text), None)
            if hit is None:
                continue
            if about_firm(item, f, names, short) or (not names and _registered_only(item, f)):
                out.append((f, hit.strip()))
        return out


def _registered_only(item: dict[str, Any], firm: dict[str, Any]) -> bool:
    from app.news.monitor import _registered

    return _registered(item, firm)


def severity_of(item: dict[str, Any], kind: str) -> dict[str, str]:
    """The headline rules' colour. An exchange's announcement puts the company in the
    title and the event in the description, so both are read and the worse one kept."""
    v = triage(str(item.get("title") or "")).as_dict()
    if kind == "filings" or v["severity"] in ("GOOD", "POLICY"):
        w = triage(str(item.get("snippet") or "")[:300]).as_dict()
        rank = {"UGLY": 0, "BAD": 1, "POLICY": 2, "GOOD": 3}
        if rank.get(w["severity"], 3) < rank.get(v["severity"], 3):
            v = w
    return v


# ------------------------------------------------------------------------ the channel
SEEN_KEPT_S = 8 * 86400
SEEN_MAX = 40_000
FEED_CONCURRENCY = 8


class LiveChannel:
    """Runs beside the monitor and files through it (``monitor._file_all``)."""

    def __init__(self, monitor: Any, config: LiveConfig, *,
                 client: httpx.AsyncClient | None = None) -> None:
        self.monitor, self.config = monitor, config
        self._client = client
        self.running: set[str] = set()

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(headers=UA, follow_redirects=True, timeout=20.0)
        return self._client

    async def aclose(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    def state(self, tenant: str) -> dict[str, Any]:
        t = self.monitor.store.tenant(tenant.upper())
        live = t.setdefault("live", {})
        for k, v in (("seen", {}), ("feeds", {}), ("cycle", {}), ("day", {}),
                     ("query_at", 0), ("recent", [])):
            live.setdefault(k, v)
        return live

    async def loop(self) -> None:
        """A cycle every ``every_s``, for every tenant, all day. Cancelled on shutdown."""
        while True:
            try:
                await asyncio.sleep(5)
                if not self.config.enabled:
                    await asyncio.sleep(self.config.every_s)
                    continue
                for tenant in self.monitor.tenants:
                    live = self.state(tenant)
                    if time.time() - float(live["cycle"].get("at") or 0) >= self.config.every_s:
                        await self.cycle(tenant)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the loop itself must never die
                log.error("pulse_live_cycle_failed", extra={"error": str(exc)[:300]})
                await asyncio.sleep(self.config.every_s)

    async def _feed(self, client: httpx.AsyncClient, feed: Feed,
                    ) -> tuple[Feed, list[dict[str, Any]], str]:
        try:
            resp = await client.get(feed.url)
            if resp.status_code != 200:
                return feed, [], f"HTTP {resp.status_code}"
            return feed, parse_feed(resp.text, feed.name), ""
        except Exception as exc:  # noqa: BLE001 - one feed never ends a cycle
            return feed, [], (f"{type(exc).__name__}: {exc}"[:160])

    async def _queries(self, live: dict[str, Any]) -> tuple[list[dict[str, Any]], int, str]:
        """The next few sector searches, in turn, through the monitor's Google gate."""
        n = max(0, self.config.google_per_cycle)
        if not n:
            return [], 0, ""
        start = int(live.get("query_at") or 0) % len(SECTOR_QUERIES)
        terms = [SECTOR_QUERIES[(start + i) % len(SECTOR_QUERIES)] for i in range(n)]
        live["query_at"] = (start + n) % len(SECTOR_QUERIES)
        search = self.monitor.search
        client = await search.http()
        items: list[dict[str, Any]] = []
        failed = ""
        for term in terms:
            q = term + " when:1d"

            async def call(q: str = q) -> tuple[list[dict[str, Any]], dict[str, Any]]:
                try:
                    resp = await client.get(GOOGLE_NEWS % urllib.parse.quote(q))
                    if resp.status_code == 429:
                        return [], {"name": "Google News", "ok": False, "throttled": True,
                                    "error": "HTTP 429"}
                    resp.raise_for_status()
                    found = parse_feed(resp.text, "Google News (sector)")
                    return found, {"name": "Google News", "ok": True, "count": len(found)}
                except Exception as exc:  # noqa: BLE001
                    return [], {"name": "Google News", "ok": False, "error": str(exc)[:120]}

            got, status = await search._gated("Google News", True, 20.0, call)
            if not status.get("ok"):
                failed = str(status.get("error") or status.get("note") or "skipped")
            items.extend(got)
        return items, len(terms), failed

    async def cycle(self, tenant: str) -> dict[str, Any]:
        """One read of every feed and a few sector searches; every new story that names
        a watched firm filed. Answers the cycle's counts."""
        tenant = tenant.upper()
        if tenant in self.running:
            return {"skipped": "a cycle is running"}
        self.running.add(tenant)
        try:
            return await self._cycle(tenant)
        finally:
            self.running.discard(tenant)

    async def _cycle(self, tenant: str) -> dict[str, Any]:
        live = self.state(tenant)
        started = time.time()
        live["cycle"] = {**live["cycle"], "at": started, "running": True}
        firms = await self.monitor.watched(tenant)
        matcher = Matcher(firms)
        client = await self._http()
        gate = asyncio.Semaphore(FEED_CONCURRENCY)

        async def one(feed: Feed) -> tuple[Feed, list[dict[str, Any]], str]:
            async with gate:
                return await self._feed(client, feed)

        results = await asyncio.gather(*(one(f) for f in self.config.feeds()))
        batches: list[tuple[str, list[dict[str, Any]]]] = []
        for feed, items, err in results:
            newest = max((float(i["published"]) for i in items if i.get("published")),
                         default=0.0)
            live["feeds"][feed.name] = {
                "url": feed.url, "kind": feed.kind, "at": started, "ok": not err,
                "items": len(items), "newest": newest or None, "error": err,
                "new": 0, "matched": 0,
                # A feed is quiet, or failing: how long since it last answered with items.
                "ok_at": started if not err else
                (live["feeds"].get(feed.name) or {}).get("ok_at"),
            }
            if feed.kind == "filings":
                # An exchange titles each announcement with the company alone; the
                # subject is in the description. Put together they are the headline —
                # otherwise two filings by one firm are one story to every dedupe.
                for i in items:
                    if i.get("snippet") and i["snippet"] not in i["title"]:
                        i["title"] = f"{i['title']}: {i['snippet'][:200]}"
            batches.append((feed.name, items))
        q_items, q_sent, q_err = await self._queries(live)
        batches.append(("Google News (sector)", q_items))
        kind_of = {f.name: f.kind for f in self.config.feeds()}
        seen: dict[str, float] = live["seen"]
        max_age = self.config.max_age_days * 86400
        new = matched = filed = old = not_filed = 0
        for name, items in batches:
            for item in items:
                key = seen_key(item)
                if key in seen:
                    continue
                seen[key] = started
                new += 1
                if name in live["feeds"]:
                    live["feeds"][name]["new"] += 1
                pub = item.get("published")
                if pub and started - float(pub) > max_age:
                    old += 1
                    continue
                hits = matcher.firms_in(item)
                if not hits:
                    continue
                verdict = severity_of(item, kind_of.get(name, "news"))
                if kind_of.get(name) == "filings" and verdict["severity"] not in ("UGLY", "BAD"):
                    continue
                for firm, under in hits:
                    matched += 1
                    if name in live["feeds"]:
                        live["feeds"][name]["matched"] += 1
                    article = {**item, **verdict, "matched": under,
                               "via": f"Live: {name}", "seen_at": started,
                               "published_at": (datetime.fromtimestamp(float(pub), UTC)
                                                .isoformat() if pub else None)}
                    article.pop("published", None)
                    n, failed = await self.monitor._file_all(tenant, firm, [article],
                                                             read=True)
                    filed += n
                    if failed:
                        # Not seen until it is on file: offered again by the next cycle
                        # while the feed still carries it (a firm it did reach is known
                        # by then, and not filed twice).
                        seen.pop(key, None)
                        not_filed += failed
                    if n:
                        self._remember(live, firm, article)
        # The official records, all day — the night's batches read them too.
        official_n = 0
        o = self.monitor.store.tenant(tenant).get("official") or {}
        last = max((float(v.get("at") or 0) for v in o.values()), default=0.0)
        if time.time() - last >= self.config.official_every_s:
            try:
                official_n = await self.monitor._official(tenant, firms, history=False)
            except Exception as exc:  # noqa: BLE001 - reported in the log; next hour again
                log.warning("pulse_live_official_failed", extra={"error": str(exc)[:200]})
        filed += official_n
        # Seen-memory pruned: a week and a day is longer than any feed's tail.
        cut = started - SEEN_KEPT_S
        for k in [k for k, at in seen.items() if at < cut]:
            del seen[k]
        if len(seen) > SEEN_MAX:
            for k in sorted(seen, key=seen.__getitem__)[: len(seen) - SEEN_MAX]:
                del seen[k]
        # The desk's day, rolled at its midnight — not at 05:30 IST.
        day = datetime.now(desk_tz()).strftime("%Y-%m-%d")
        if live["day"].get("date") != day:
            live["day_before"] = live["day"]
            live["day"] = {"date": day, "cycles": 0, "new": 0, "matched": 0, "filed": 0,
                           "searches": 0}
        for k, v in (("cycles", 1), ("new", new), ("matched", matched), ("filed", filed),
                     ("searches", q_sent)):
            live["day"][k] = int(live["day"].get(k) or 0) + v
        took = round(time.time() - started, 1)
        live["cycle"] = {"at": started, "running": False, "seconds": took,
                         "feeds": len(results),
                         "feeds_ok": sum(1 for _, _, e in results if not e),
                         "searches": q_sent, "search_error": q_err, "new": new,
                         "old": old, "matched": matched, "filed": filed,
                         "official_filed": official_n, "firms": len(firms),
                         "not_filed": not_filed}
        self.monitor.store.save()
        log.info("pulse_live_cycle", extra={"tenant": tenant, **live["cycle"]})
        return live["cycle"]

    @staticmethod
    def _remember(live: dict[str, Any], firm: dict[str, Any], article: dict[str, Any]) -> None:
        """The last few filings, for the screen's "caught live" list."""
        pub = article.get("published_at")
        lag = None
        if pub:
            lag = max(0, round((float(article["seen_at"])
                                - datetime.fromisoformat(pub).timestamp()) / 60))
        live["recent"].insert(0, {
            "firm": firm.get("name"), "entity_id": str(firm.get("id")),
            "title": article.get("title"), "url": article.get("url"),
            "source": article.get("source"), "feed": str(article.get("via", ""))[6:],
            "severity": article.get("severity"), "seen_at": article.get("seen_at"),
            "published_at": pub, "lag_minutes": lag})
        del live["recent"][60:]

    def status(self, tenant: str) -> dict[str, Any]:
        live = self.state(tenant)
        feeds = [{"name": k, **v} for k, v in live["feeds"].items()]
        feeds.sort(key=lambda f: (f.get("ok", False), f["name"]))
        lags = [r["lag_minutes"] for r in live["recent"] if r.get("lag_minutes") is not None]
        return {"enabled": self.config.enabled, "every_s": self.config.every_s,
                "cycle": live["cycle"], "today": live["day"],
                "yesterday": live.get("day_before") or {},
                "feeds": feeds, "feeds_total": len(self.config.feeds()),
                "queries_total": len(SECTOR_QUERIES),
                "google_per_cycle": self.config.google_per_cycle,
                "recent": live["recent"][:30],
                "median_lag_minutes": sorted(lags)[len(lags) // 2] if lags else None}
