#!/usr/bin/env python3
"""Render a trip itinerary calendar as a single, printable, one-page HTML file.

Sources
  --calendar NAME_OR_ID   Google Calendar API (OAuth; includes attachments & colors)
  --ics URL_OR_FILE       An iCalendar feed, e.g. Google's "secret address in iCal format"

Layout
  * One column per trip day (first event day .. last event day, no week padding).
  * A shared vertical hour axis, auto-cropped to the hours actually used.
  * Every event is drawn at the wall-clock time of the zone it happens in.
    Events whose start and end zones differ (flights, trains) are labelled
    "6:30pm EST -> 6:35am GMT (+1)" with their real duration, and the day
    column marks where the time zone changes.
  * Free time between events is labelled; overlapping events share the column.
  * All-day events and anything longer than 24h (hotel stays) become banners.
"""
from __future__ import annotations

import argparse
import html
import math
import os
import re
import sys
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

# --------------------------------------------------------------------------- model

GOOGLE_EVENT_COLORS = {
    "1": "#7986cb", "2": "#33b679", "3": "#8e24aa", "4": "#e67c73",
    "5": "#f6bf26", "6": "#f4511e", "7": "#039be5", "8": "#616161",
    "9": "#3f51b5", "10": "#0b8043", "11": "#d50000",
}
DEFAULT_COLOR = "#039be5"
BANNER_THRESHOLD = timedelta(hours=24)
MINUS, DOT, ELLIPSIS = "\u2212", " \u00b7 ", "\u2026"

PAPER = {  # (width, height) in inches, portrait
    "letter": (8.5, 11), "legal": (8.5, 14), "tabloid": (11, 17),
    "a4": (8.27, 11.69), "a3": (11.69, 16.54),
}

MAPS_URL_RE = re.compile(
    r"https?://(?:maps\.app\.goo\.gl|goo\.gl/maps|(?:www\.)?google\.[a-z.]+/maps|maps\.google\.[a-z.]+|maps\.apple\.com)\S*",
    re.I,
)


@dataclass
class Event:
    title: str
    start: datetime | date          # aware datetime in the start zone, or date (all-day)
    end: datetime | date            # aware datetime in the end zone, or exclusive date
    all_day: bool = False
    location: str = ""
    description: str = ""
    attachments: list[tuple[str, str]] = field(default_factory=list)  # (title, url)
    color: str = DEFAULT_COLOR
    url: str = ""

    # ---- derived helpers
    @property
    def crosses_tz(self) -> bool:
        if self.all_day:
            return False
        return (tz_key(self.start) != tz_key(self.end)
                or self.start.utcoffset() != self.end.utcoffset())

    @property
    def duration(self) -> timedelta:
        if self.all_day:
            return self.end - self.start
        return self.end - self.start  # aware arithmetic -> real elapsed time

    @property
    def is_banner(self) -> bool:
        return self.all_day or self.duration > BANNER_THRESHOLD

    @property
    def map_url(self) -> str:
        for text in (self.location, self.description):
            m = MAPS_URL_RE.search(text or "")
            if m:
                return m.group(0).rstrip(").,>\"'")
        loc = (self.location or "").strip()
        if not loc:
            return ""
        if re.match(r"https?://", loc):
            return loc
        return "https://www.google.com/maps/search/?api=1&query=" + urllib.parse.quote(loc)


def tz_key(dt: datetime) -> str:
    tz = dt.tzinfo
    return getattr(tz, "key", None) or getattr(tz, "zone", None) or str(tz)


def tz_abbr(dt: datetime) -> str:
    name = dt.tzname() or ""
    if not name or re.fullmatch(r"[+-]\d+", name):
        return utc_offset_label(dt)
    return name


def utc_offset_label(dt: datetime) -> str:
    off = dt.utcoffset() or timedelta(0)
    mins = int(off.total_seconds() // 60)
    sign = "+" if mins >= 0 else "−"
    h, m = divmod(abs(mins), 60)
    return f"UTC{sign}{h}" + (f":{m:02d}" if m else "")


# --------------------------------------------------------------------------- sources

def load_google(calendar: str, credentials: str, token: str,
                start: date | None, end: date | None) -> tuple[str, list[Event]]:
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except ImportError:
        sys.exit("Google mode needs: pip install google-api-python-client google-auth-oauthlib")

    scopes = ["https://www.googleapis.com/auth/calendar.readonly"]
    creds = None
    if os.path.exists(token):
        creds = Credentials.from_authorized_user_file(token, scopes)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not os.path.exists(credentials):
                sys.exit(f"OAuth client file not found: {credentials} (see README)")
            flow = InstalledAppFlow.from_client_secrets_file(credentials, scopes)
            creds = flow.run_local_server(port=0)
        with open(token, "w") as fh:
            fh.write(creds.to_json())
    svc = build("calendar", "v3", credentials=creds, cache_discovery=False)

    # Resolve a calendar name to an id.
    cals, page = [], None
    while True:
        resp = svc.calendarList().list(pageToken=page).execute()
        cals += resp.get("items", [])
        page = resp.get("nextPageToken")
        if not page:
            break
    if calendar == "?":
        for c in cals:
            print(f"{c.get('summaryOverride') or c.get('summary')}\t{c['id']}")
        sys.exit(0)
    match = [c for c in cals if c["id"] == calendar] or [
        c for c in cals
        if calendar.lower() in {(c.get("summary") or "").lower(),
                                (c.get("summaryOverride") or "").lower()}]
    if not match:
        names = "\n  ".join(c.get("summaryOverride") or c.get("summary", "") for c in cals)
        sys.exit(f"Calendar {calendar!r} not found. Available:\n  {names}")
    cal = match[0]
    cal_name = cal.get("summaryOverride") or cal.get("summary") or calendar
    cal_color = cal.get("backgroundColor") or DEFAULT_COLOR

    params = dict(calendarId=cal["id"], singleEvents=True, orderBy="startTime",
                  maxResults=2500) #, supportsAttachments=True)
    if start:
        params["timeMin"] = datetime.combine(start - timedelta(days=1), time(), timezone.utc).isoformat()
    if end:
        params["timeMax"] = datetime.combine(end + timedelta(days=2), time(), timezone.utc).isoformat()

    items, page = [], None
    while True:
        resp = svc.events().list(pageToken=page, **params).execute()
        cal_tz = resp.get("timeZone") or "UTC"
        items += resp.get("items", [])
        page = resp.get("nextPageToken")
        if not page:
            break

    events = []
    for it in items:
        if it.get("status") == "cancelled" or it.get("eventType") in ("workingLocation", "birthday"):
            continue
        s, e = it["start"], it["end"]
        if "date" in s:
            st, en, all_day = date.fromisoformat(s["date"]), date.fromisoformat(e["date"]), True
        else:
            iso = lambda v: datetime.fromisoformat(re.sub(r"Z$", "+00:00", v))
            st = iso(s["dateTime"]).astimezone(ZoneInfo(s.get("timeZone") or cal_tz))
            en = iso(e["dateTime"]).astimezone(
                ZoneInfo(e.get("timeZone") or s.get("timeZone") or cal_tz))
            all_day = False
        events.append(Event(
            title=it.get("summary") or "(no title)", start=st, end=en, all_day=all_day,
            location=it.get("location", ""), description=it.get("description", ""),
            attachments=[(a.get("title") or "attachment", a["fileUrl"])
                         for a in it.get("attachments", []) if a.get("fileUrl")],
            color=GOOGLE_EVENT_COLORS.get(it.get("colorId", ""), cal_color),
            url=it.get("htmlLink", ""),
        ))
    return cal_name, events


def load_ics(source: str, fallback_tz: str | None) -> tuple[str, list[Event]]:
    try:
        import icalendar
    except ImportError:
        sys.exit("ICS mode needs: pip install icalendar")

    if re.match(r"(https?|webcal)://", source, re.I):
        url = re.sub(r"^webcal://", "https://", source, flags=re.I)
        req = urllib.request.Request(url, headers={"User-Agent": "trip-calendar/1.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = resp.read()
    else:
        with open(source, "rb") as fh:
            data = fh.read()

    cal = icalendar.Calendar.from_ical(data)
    name = str(cal.get("X-WR-CALNAME") or os.path.splitext(os.path.basename(source))[0])
    cal_tz_name = fallback_tz or (str(cal.get("X-WR-TIMEZONE")) if cal.get("X-WR-TIMEZONE") else None)
    cal_tz = ZoneInfo(cal_tz_name) if cal_tz_name else None

    def norm(dt):
        if isinstance(dt, datetime):
            if dt.tzinfo is None:  # floating time
                return dt.replace(tzinfo=cal_tz or datetime.now().astimezone().tzinfo)
            if cal_tz and dt.utcoffset() == timedelta(0) and tz_key(dt) in ("UTC", "Etc/UTC", "UTC+00:00"):
                # Feeds often store times as UTC "Z": show them in the calendar's zone.
                return dt.astimezone(cal_tz)
        return dt

    events, warned = [], False
    for c in cal.walk("VEVENT"):
        if str(c.get("STATUS", "")).upper() == "CANCELLED":
            continue
        if c.get("RRULE") and not warned:
            print("warning: recurring events show only their first occurrence in ICS mode",
                  file=sys.stderr)
            warned = True
        st = norm(c.decoded("DTSTART"))
        if c.get("DTEND") is not None:
            en = norm(c.decoded("DTEND"))
        elif c.get("DURATION") is not None:
            en = st + c.decoded("DURATION")
        else:
            en = st + timedelta(days=1) if not isinstance(st, datetime) else st
        all_day = not isinstance(st, datetime)
        if all_day and isinstance(en, datetime):
            en = en.date()

        raw = c.get("ATTACH") or []
        if not isinstance(raw, list):
            raw = [raw]
        atts = []
        for a in raw:
            url = str(a)
            if not re.match(r"https?://", url):
                continue  # inline binary attachments are skipped
            params = getattr(a, "params", {}) or {}
            title = params.get("FILENAME") or params.get("X-FILENAME") or url.rstrip("/").rsplit("/", 1)[-1]
            atts.append((str(title), url))

        color = str(c.get("COLOR") or c.get("X-APPLE-CALENDAR-COLOR") or DEFAULT_COLOR)
        events.append(Event(
            title=str(c.get("SUMMARY") or "(no title)"), start=st, end=en, all_day=all_day,
            location=str(c.get("LOCATION") or ""), description=str(c.get("DESCRIPTION") or ""),
            attachments=atts, color=color, url=str(c.get("URL") or ""),
        ))
    return name, events


# --------------------------------------------------------------------------- layout

@dataclass
class Seg:
    """The part of a timed event drawn in one day column (minutes from local midnight)."""
    ev: Event
    day: date
    s: int
    e: int
    has_start: bool
    has_end: bool
    clipped_top: bool = False
    clipped_bottom: bool = False
    lane: int = 0
    lanes: int = 1
    epoch: int = 0  # bumps each time a westbound date-line crossing repeats a date

    @property
    def col(self) -> tuple[int, date]:
        return self.epoch, self.day

    @property
    def cont_before(self):
        return not self.has_start or self.clipped_top

    @property
    def cont_after(self):
        return not self.has_end or self.clipped_bottom


MIN_VISUAL = 20  # minutes; zero/short events still get a readable box


def wall_interval(ev: Event) -> tuple[datetime, datetime, bool]:
    """Naive wall-clock (start, end): start in the start zone, end in the end zone.

    The flag is True when the local arrival is *earlier* than the local departure
    (westbound over the date line), i.e. the traveller lives part of a date twice.
    """
    ws = ev.start.replace(tzinfo=None)
    we = ev.end.replace(tzinfo=None)
    return ws, we, we < ws


def split_into_days(ev: Event, epoch: int = 0) -> list[Seg]:
    ws, we, back = wall_interval(ev)
    mins = lambda dt: dt.hour * 60 + dt.minute
    if back:
        # Departure column runs to midnight; arrival is drawn in the *next* column,
        # which repeats (or precedes) the departure date after the date line.
        segs = [Seg(ev, ws.date(), mins(ws), 1440, has_start=True, has_end=False, epoch=epoch)]
        if mins(we) > 0:
            segs.append(Seg(ev, we.date(), 0, mins(we), has_start=False, has_end=True,
                            epoch=epoch + 1))
        else:
            segs[0].has_end = True
        return segs
    if we == ws:
        we = ws + timedelta(minutes=MIN_VISUAL)
    segs, d = [], ws.date()
    while True:
        d0 = datetime.combine(d, time())
        d1 = d0 + timedelta(days=1)
        if d0 >= we:
            break
        s, e = max(ws, d0), min(we, d1)
        if e > s:
            segs.append(Seg(ev, d, int((s - d0).total_seconds() // 60),
                            int((e - d0).total_seconds() // 60),
                            has_start=(s == ws), has_end=(e == we), epoch=epoch))
        d += timedelta(days=1)
    return segs


def auto_hours(segs: list[Seg]) -> tuple[int, int]:
    marks = []
    for sg in segs:
        if sg.has_start:
            marks += [sg.s, min(sg.e, sg.s + 60)]  # keep at least an hour visible
        if sg.has_end:
            marks.append(sg.e)
    if not marks:
        return 8, 20
    lo, hi = math.floor(min(marks) / 60), math.ceil(max(marks) / 60)
    while hi - lo < 8:  # keep a reasonable minimum window
        if lo > 0:
            lo -= 1
        if hi - lo < 8 and hi < 24:
            hi += 1
        if lo == 0 and hi == 24:
            break
    return lo, hi


def assign_lanes(segs: list[Seg]) -> None:
    segs.sort(key=lambda g: (g.s, -g.e))
    cluster, lane_ends, cluster_end = [], [], -1

    def close():
        for g in cluster:
            g.lanes = len(lane_ends)

    for g in segs:
        vis_end = max(g.e, g.s + MIN_VISUAL)
        if cluster and g.s >= cluster_end:
            close()
            cluster, lane_ends = [], []
        for i, le in enumerate(lane_ends):
            if le <= g.s:
                g.lane, lane_ends[i] = i, vis_end
                break
        else:
            g.lane = len(lane_ends)
            lane_ends.append(vis_end)
        cluster.append(g)
        cluster_end = max(cluster_end, vis_end) if len(cluster) > 1 else vis_end
    if cluster:
        close()


def free_gaps(segs: list[Seg], lo: int, hi: int, min_free: int) -> list[tuple[int, int]]:
    if min_free <= 0:
        return []
    busy = sorted((g.s, g.e) for g in segs)
    gaps, cur = [], lo
    for s, e in busy:
        if s - cur >= min_free:
            gaps.append((cur, s))
        cur = max(cur, e)
    if hi - cur >= min_free:
        gaps.append((cur, hi))
    return gaps


@dataclass
class Layout:
    days: list[tuple[int, date]]  # columns: (date-line epoch, local date)
    lo: int                       # first hour shown
    hi: int                       # last hour shown (exclusive end)
    segs: dict[tuple, list[Seg]]
    hidden: dict[tuple, list[Seg]]  # segments fully outside the hour window
    banners: list[Event]
    tz_labels: dict[tuple, list[str]]


def build_layout(events: list[Event], start: date | None, end: date | None,
                 hours: tuple[int, int] | None) -> Layout:
    timed = [e for e in events if not e.is_banner]
    banners = [e for e in events if e.is_banner]

    # Each westbound date-line crossing starts a new "epoch" so repeated dates get
    # their own columns instead of piling onto the earlier ones.
    jumps = sorted(ev.end for ev in timed if wall_interval(ev)[2])
    epoch_at = lambda t: sum(1 for j in jumps if j <= t)
    all_segs = [sg for ev in timed for sg in split_into_days(ev, epoch_at(ev.start))]
    if start:
        all_segs = [g for g in all_segs if g.day >= start]
    if end:
        all_segs = [g for g in all_segs if g.day <= end]

    ranges: dict[int, list[date]] = {}
    for g in all_segs:
        r = ranges.setdefault(g.epoch, [g.day, g.day])
        r[0], r[1] = min(r[0], g.day), max(r[1], g.day)
    extra = []
    for b in banners:
        a, z = _banner_span(b)
        if (not end or a <= end) and (not start or z >= start):
            extra += [max(a, start) if start else a, min(z, end) if end else z]
    extra += [x for x in (start, end) if x]
    if not ranges and not extra:
        sys.exit("No events found in range.")
    if not ranges:
        ranges = {0: [min(extra), max(extra)]}
    eps = sorted(ranges)
    for dt in extra:
        if any(r[0] <= dt <= r[1] for r in ranges.values()):
            continue
        if dt < ranges[eps[0]][0]:
            ranges[eps[0]][0] = dt
        elif dt > ranges[eps[-1]][1]:
            ranges[eps[-1]][1] = dt
        else:
            ranges[max(k for k in eps if ranges[k][1] < dt)][1] = dt
    cols = [(k, ranges[k][0] + timedelta(days=i))
            for k in eps for i in range((ranges[k][1] - ranges[k][0]).days + 1)]

    lo, hi = hours or auto_hours(all_segs)
    by_col: dict[tuple, list[Seg]] = {c: [] for c in cols}
    hidden: dict[tuple, list[Seg]] = {c: [] for c in cols}
    for g in all_segs:
        s, e = max(g.s, lo * 60), min(g.e, hi * 60)
        if e <= s:
            if g.has_start:
                hidden[g.col].append(g)
            continue
        g.clipped_top, g.clipped_bottom = s > g.s, e < g.e
        g.s, g.e = s, e
        by_col[g.col].append(g)
    for c in cols:
        assign_lanes(by_col[c])

    # Time zone label per column, following the traveller through zone changes.
    tz_labels: dict[tuple, list[str]] = {}
    current = None
    for c in cols:
        labels = [current] if current else []
        for g in sorted((g for g in all_segs if g.col == c), key=lambda g: (g.s, g.e)):
            if g.has_start:
                labels.append(tz_abbr(g.ev.start))
            if g.has_end and g.ev.crosses_tz:
                labels.append(tz_abbr(g.ev.end))
        dedup = [x for i, x in enumerate(labels) if x and (i == 0 or labels[i - 1] != x)]
        tz_labels[c] = dedup
        if dedup:
            current = dedup[-1]
    return Layout(cols, lo, hi, by_col, hidden, banners, tz_labels)


def _banner_span(b: Event) -> tuple[date, date]:
    if b.all_day:
        return b.start, b.end - timedelta(days=1)
    ws, we, _ = wall_interval(b)
    last = we.date() if we.time() != time() else we.date() - timedelta(days=1)
    return ws.date(), last


# --------------------------------------------------------------------------- formatting

def fmt_time(dt_or_min, h24: bool) -> str:
    if isinstance(dt_or_min, int):
        h, m = divmod(dt_or_min, 60)
    else:
        h, m = dt_or_min.hour, dt_or_min.minute
    h %= 24
    if h24:
        return f"{h:02d}:{m:02d}"
    suffix = "am" if h < 12 else "pm"
    h12 = h % 12 or 12
    return f"{h12}{suffix}" if m == 0 else f"{h12}:{m:02d}{suffix}"


def fmt_hour_label(h: int, h24: bool) -> str:
    h %= 24
    if h24:
        return f"{h:02d}"
    return {0: "12a", 12: "noon"}.get(h, f"{h % 12}{'a' if h < 12 else 'p'}")


def fmt_dur(td: timedelta | int) -> str:
    mins = td if isinstance(td, int) else int(td.total_seconds() // 60)
    h, m = divmod(mins, 60)
    if h and m:
        return f"{h}h {m:02d}m"
    return f"{h}h" if h else f"{m}m"


def time_range_text(ev: Event, h24: bool) -> str:
    dd = (ev.end.replace(tzinfo=None).date() - ev.start.replace(tzinfo=None).date()).days
    plus = f" ({'+' if dd > 0 else '−'}{abs(dd)})" if dd else ""
    if ev.crosses_tz or wall_interval(ev)[2]:
        return (f"{fmt_time(ev.start, h24)} {tz_abbr(ev.start)} → "
                f"{fmt_time(ev.end, h24)} {tz_abbr(ev.end)}{plus}")
    if ev.start == ev.end:
        return fmt_time(ev.start, h24)
    return f"{fmt_time(ev.start, h24)}–{fmt_time(ev.end, h24)}{plus}"


def strip_html(text: str) -> str:
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", text or "")
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def linkify(text: str) -> str:
    out, pos = [], 0
    for m in re.finditer(r"https?://[^\s<>\"]+", text):
        out.append(html.escape(text[pos:m.start()]))
        url = m.group(0).rstrip(").,")
        out.append(f'<a href="{html.escape(url)}">{html.escape(url)}</a>')
        pos = m.start() + len(url)
    out.append(html.escape(text[pos:]))
    return "".join(out).replace("\n", "<br>")


def tint(hex_color: str, amount: float) -> str:
    """Mix a CSS hex color with white (amount=0 -> white, 1 -> color)."""
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", hex_color.strip())
    if not m:
        return "#eef3fb"
    r, g, b = (int(m.group(1)[i:i + 2], 16) for i in (0, 2, 4))
    mix = lambda c: round(255 + (c - 255) * amount)
    return f"#{mix(r):02x}{mix(g):02x}{mix(b):02x}"


def safe_color(c: str) -> str:
    return c if re.fullmatch(r"#[0-9a-fA-F]{6}", c or "") else DEFAULT_COLOR


# --------------------------------------------------------------------------- HTML

CSS = r"""
:root { --ink:#1f2430; --muted:#6b7280; --line:#e3e6ec; --line2:#f1f3f6; --accent:#b45309; }
* { box-sizing:border-box; }
html, body { margin:0; padding:0; background:#e9ebef; color:var(--ink);
  font-family: -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  -webkit-print-color-adjust:exact; print-color-adjust:exact; }
a { color:inherit; text-decoration:none; }
a:hover { text-decoration:underline; }
.page { width:var(--pw); height:var(--ph); margin:24px auto; background:#fff; padding:0;
  display:flex; flex-direction:column; gap:6px; overflow:hidden; font-size:var(--fs);
  box-shadow:0 2px 14px rgba(0,0,0,.15); outline:18px solid #fff; }
header.top { display:flex; justify-content:space-between; align-items:flex-end;
  border-bottom:2px solid var(--ink); padding-bottom:3px; }
header.top h1 { font-size:1.9em; margin:0; line-height:1.1; letter-spacing:-.01em; }
header.top .sub { color:var(--muted); font-size:1.1em; }
header.top .meta { text-align:right; color:var(--muted); font-size:1em; line-height:1.35; }
.band { flex:1 1 0; min-height:0; display:grid;
  grid-template-columns: var(--gutter) repeat(var(--n), minmax(0,1fr));
  grid-template-rows:auto auto minmax(0,1fr); }
.dayhead { border-left:1px solid var(--line); padding:2px 4px 3px; line-height:1.2; }
.dayhead .dn { font-weight:700; font-size:1.15em; }
.dayhead .dd { color:var(--muted); font-weight:500; }
.dayhead .tz { font-size:.92em; color:var(--muted); }
.dayhead .again { color:var(--accent); font-weight:700; font-size:.9em; }
.dayhead.tzchange .tz { color:var(--accent); font-weight:700; }
.dayhead.empty, .allday.empty, .daycol.empty { background:#fafafa; }
.allday { grid-column: 2 / -1; display:grid; grid-template-columns:repeat(var(--n), minmax(0,1fr));
  grid-auto-rows:1.55em; gap:1px 0; border-top:1px solid var(--line); padding:1px 0; }
.banner { margin:0 2px; padding:0 5px; border-radius:3px; white-space:nowrap; overflow:hidden;
  text-overflow:ellipsis; background:var(--bg); border-left:3px solid var(--c); line-height:1.55em; }
.banner.cl { border-top-left-radius:0; border-bottom-left-radius:0; border-left-style:dashed; }
.banner.cr { border-top-right-radius:0; border-bottom-right-radius:0; }
.banner .bt { font-weight:600; }
.banner .bx { color:var(--muted); }
.hours { position:relative; border-top:1px solid var(--line); }
.hours span { position:absolute; right:4px; transform:translateY(-50%); color:var(--muted);
  font-size:.88em; font-variant-numeric:tabular-nums; }
.hours span:first-child { transform:none; }
.daycol { position:relative; border-left:1px solid var(--line); border-top:1px solid var(--line); }
.hl { position:absolute; left:0; right:0; border-top:1px solid var(--line); }
.hl.half { border-top:1px dotted var(--line2); }
.free { position:absolute; left:3px; right:3px; border:1px dashed #cfd5dd; border-radius:3px;
  color:#8a93a1; font-size:.86em; display:flex; align-items:center; justify-content:center;
  text-align:center; line-height:1.15; overflow:hidden; }
.free b { font-weight:600; color:#6b7686; }
.ev { position:absolute; border-radius:3px; background:var(--bg); border-left:3px solid var(--c);
  padding:1px 3px 1px 4px; overflow:hidden; line-height:1.2; box-shadow:0 0 0 1px #fff; }
.ev.cb { border-top-left-radius:0; border-top-right-radius:0; border-top:2px dashed var(--c); }
.ev.ca { border-bottom-left-radius:0; border-bottom-right-radius:0; border-bottom:2px dashed var(--c); }
.ev.cross { background-image:repeating-linear-gradient(135deg, transparent 0 6px, rgba(255,255,255,.55) 6px 9px); }
.ev .t { font-weight:650; }
.ev .tm { color:#3a4150; font-variant-numeric:tabular-nums; }
.ev .tm .dur { color:var(--muted); }
.ev .x { color:#3a4150; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.ev.short { display:flex; gap:4px; white-space:nowrap; align-items:baseline; }
.ev.short > * { overflow:hidden; text-overflow:ellipsis; }
.ev.short .tm { flex:none; }
.ev .icons a { margin-right:2px; }
.tzmark { position:absolute; left:0; right:0; border-top:1.5px solid var(--accent); z-index:2; }
.tzmark span { position:absolute; right:2px; top:-0.75em; background:#fff; color:var(--accent);
  font-weight:700; font-size:.82em; padding:0 3px; border:1px solid var(--accent); border-radius:6px; line-height:1.3; }
.hidden-chip { position:absolute; left:3px; right:3px; font-size:.82em; color:var(--muted);
  white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
footer.bot { color:var(--muted); font-size:.85em; display:flex; justify-content:space-between; }
.details { width:var(--pw); margin:0 auto 24px; background:#fff; padding:18px; font-size:10pt;
  box-shadow:0 2px 14px rgba(0,0,0,.15); }
.details h2 { font-size:12pt; margin:14px 0 4px; border-bottom:1px solid var(--line); }
.details .de { margin:6px 0 10px; break-inside:avoid; }
.details .de .h { font-weight:700; }
.details .de .m { color:var(--muted); }
.details .de .d { margin-top:2px; font-size:9pt; color:#374151; }
@media print {
  html, body { background:#fff; }
  .page { margin:0; box-shadow:none; outline:none; }
  .details { box-shadow:none; margin:0; padding:0; break-before:page; }
}
"""


def render(name: str, layout: Layout, *, h24: bool, paper: str, portrait: bool,
           min_free: int, details: bool, days_per_row: int | None, title: str | None) -> str:
    pw, ph = PAPER[paper]
    if not portrait:
        pw, ph = ph, pw
    margin = 0.32
    days = layout.days
    n_days = len(days)
    per_row = days_per_row or (n_days if n_days <= (7 if portrait else 10)
                               else math.ceil(n_days / math.ceil(n_days / (7 if portrait else 10))))
    rows = [days[i:i + per_row] for i in range(0, n_days, per_row)]
    cols = max(len(r) for r in rows)
    usable_w = pw - 2 * margin
    col_in = (usable_w - 0.45) / cols
    fs = max(5.6, min(8.0, col_in * 6.2))  # pt; shrinks with narrow columns

    lo, hi = layout.lo, layout.hi
    span = (hi - lo) * 60

    def pct(minutes: int) -> str:
        return f"{(minutes - lo * 60) / span * 100:.3f}%"

    e = html.escape
    out = []
    first, last = days[0][1], days[-1][1]
    n_dates = len({c[1] for c in days})
    index = {c: i for i, c in enumerate(days)}
    date_range = (f"{first:%a %b} {first.day} – {last:%a %b} {last.day}, {last.year}"
                  if first.year == last.year else
                  f"{first:%a %b} {first.day}, {first.year} – {last:%a %b} {last.day}, {last.year}")
    heading = title or name
    dl = (" · <span style='color:var(--accent)'>↺</span> date repeats (date line)"
          if any(days[i][1] <= days[i - 1][1] for i in range(1, len(days))) else "")
    out.append(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(heading)}</title>
<style>
@page {{ size:{pw}in {ph}in; margin:{margin}in; }}
:root {{ --pw:{pw - 2 * margin:.2f}in; --ph:{ph - 2 * margin - 0.03:.2f}in; --fs:{fs:.2f}pt; --gutter:0.42in; }}
{CSS}</style></head><body>
<div class="page">
<header class="top"><div><h1>{e(heading)}</h1><div class="sub">{e(date_range)} · {n_dates} day{'s' if n_dates != 1 else ''}</div></div>
<div class="meta">Times are local to each event’s time zone<br>
<span style="color:var(--accent)">▬</span> time zone change · dashed edge = continues{dl}</div></header>
""")

    trip_start = first
    for row in rows:
        n = len(row)
        out.append(f'<section class="band" style="--n:{cols}">')
        out.append('<div class="corner"></div>')
        for c in row:
            d = c[1]
            repeat = index[c] > 0 and days[index[c] - 1][1] >= d
            labels = layout.tz_labels.get(c, [])
            change = len(labels) > 1
            tz_txt = " → ".join(labels)
            empty = not layout.segs[c] and not any(_banner_covers(b, d) for b in layout.banners)
            out.append(
                f'<div class="dayhead{" tzchange" if change else ""}{" empty" if empty else ""}">'
                f'<div><span class="dn">{d:%a}</span> <span class="dd">{d:%b} {d.day}</span>'
                f' <span class="dd">· Day {(d - trip_start).days + 1}</span>'
                + (' <span class="again" title="Date repeats after crossing the date line">'
                   '↺</span>' if repeat else "") + '</div>'
                f'<div class="tz">{e(tz_txt) or "&nbsp;"}</div></div>')
        for _ in range(cols - n):
            out.append('<div></div>')

        # ---- all-day / multi-day banners
        out.append('<div class="corner"></div>')
        items, lanes = [], []
        for b in sorted(layout.banners, key=lambda b: _banner_span(b)):
            a, z = _banner_span(b)
            idxs = [i for i, c in enumerate(days) if a <= c[1] <= z]
            r0, r1 = index[row[0]], index[row[-1]]
            if not idxs or max(idxs) < r0 or min(idxs) > r1:
                continue
            c0, c1 = max(min(idxs), r0) - r0, min(max(idxs), r1) - r0
            for li, end_col in enumerate(lanes):
                if end_col < c0:
                    lanes[li] = c1
                    break
            else:
                li = len(lanes)
                lanes.append(c1)
            color = safe_color(b.color)
            extra = ""
            if not b.all_day:
                extra = f" {fmt_time(b.start, h24)} → {d_short(b.end)} {fmt_time(b.end, h24)}"
            loc = ""
            if b.map_url:
                loc = f' <a class="bx" href="{e(b.map_url)}">\U0001F4CD {e(b.location or "map")}</a>'
            atts = "".join(f' <a href="{e(u)}" title="{e(t)}">\U0001F4CE</a>' for t, u in b.attachments)
            cls = "banner" + (" cl" if min(idxs) < r0 else "") + (" cr" if max(idxs) > r1 else "")
            items.append(
                f'<div class="{cls}" style="grid-column:{c0 + 1}/{c1 + 2};grid-row:{li + 1};'
                f'--c:{color};--bg:{tint(color, .2)}" title="{e(b.title + extra)}">'
                f'<span class="bt">{e(b.title)}</span><span class="bx">{e(extra)}</span>{loc}{atts}</div>')
        out.append(f'<div class="allday{"" if items else " empty"}" style="grid-template-columns:repeat({cols},minmax(0,1fr))">'
                   + ("".join(items) or "") + "</div>")

        # ---- hour gutter
        hours_html = "".join(
            f'<span style="top:{pct(h * 60)}">{fmt_hour_label(h, h24)}</span>' for h in range(lo, hi))
        out.append(f'<div class="hours">{hours_html}</div>')

        # ---- day columns
        for c in row:
            out.append(_render_day(c, layout, pct, h24, min_free))
        for _ in range(cols - n):
            out.append('<div class="daycol empty"></div>')
        out.append('</section>')

    out.append(f'<footer class="bot"><span>{e(name)}</span>'
               f'<span>Generated {datetime.now():%b %d, %Y %H:%M}</span></footer></div>')

    if details:
        out.append(_render_details(layout, h24))
    out.append("</body></html>")
    return "\n".join(out)


def d_short(d) -> str:
    d = d.date() if isinstance(d, datetime) else d
    return f"{d:%a} {d.day}"


def _banner_covers(b: Event, d: date) -> bool:
    a, z = _banner_span(b)
    return a <= d <= z


def _render_day(d: tuple, layout: Layout, pct, h24: bool, min_free: int) -> str:
    e = html.escape
    lo, hi = layout.lo, layout.hi
    segs = layout.segs[d]
    parts = [f'<div class="daycol{"" if segs else " empty"}">']
    for h in range(lo, hi):
        if h > lo:
            parts.append(f'<div class="hl" style="top:{pct(h * 60)}"></div>')
        parts.append(f'<div class="hl half" style="top:{pct(h * 60 + 30)}"></div>')

    for s, t in free_gaps(segs, lo * 60, hi * 60, min_free):
        dur = fmt_dur(t - s)
        rng = f"{fmt_time(s, h24)}–{fmt_time(t, h24)}"
        label = f"<b>free {dur}</b><br>{rng}" if t - s >= 90 else f"<b>free {dur}</b>"
        parts.append(f'<div class="free" style="top:calc({pct(s)} + 2px);'
                     f'height:calc({pct(t + lo * 60 - s)} - 4px)">'
                     f'<span>{label}</span></div>')

    span = (hi - lo) * 60
    for g in segs:
        ev = g.ev
        color = safe_color(ev.color)
        vis_e = max(g.e, min(g.s + MIN_VISUAL, hi * 60))
        height_min = vis_e - g.s
        w = 100 / g.lanes
        cls = ["ev"]
        if g.cont_before:
            cls.append("cb")
        if g.cont_after:
            cls.append("ca")
        if ev.crosses_tz:
            cls.append("cross")
        short = height_min < 50
        if short:
            cls.append("short")

        tm = e(time_range_text(ev, h24))
        dur = ""
        if ev.crosses_tz or (g.cont_before or g.cont_after) or wall_interval(ev)[2]:
            dur = f' <span class="dur">· {fmt_dur(ev.duration)}</span>'
        title_txt = e(ev.title) + (" <span class='dur'>(cont.)</span>" if not g.has_start else "")
        icons = ""
        if ev.map_url:
            icons += f'<a href="{e(ev.map_url)}" title="{e(ev.location)}">\U0001F4CD</a>'
        for t, u in ev.attachments:
            icons += f'<a href="{e(u)}" title="{e(t)}">\U0001F4CE</a>'
        tooltip = "\n".join(x for x in [ev.title, time_range_text(ev, h24), ev.location,
                                         strip_html(ev.description)[:400]] if x)
        style = (f"top:{pct(g.s)};height:calc({height_min / span * 100:.3f}% - 1px);"
                 f"left:calc({g.lane * w:.3f}% + 1px);width:calc({w:.3f}% - 2px);"
                 f"--c:{color};--bg:{tint(color, .22)}")
        if short:
            body = (f'<span class="tm">{e(fmt_time(ev.start, h24)) if g.has_start else "…"}</span>'
                    f'<span class="t">{title_txt}</span>'
                    + (f'<span class="icons">{icons}</span>' if icons else ""))
        else:
            loc = ""
            if ev.location:
                loc_txt = e(ev.location.splitlines()[0])
                loc = (f'<div class="x"><a href="{e(ev.map_url)}">\U0001F4CD {loc_txt}</a></div>'
                       if ev.map_url else f'<div class="x">{loc_txt}</div>')
            atts = "".join(f'<div class="x"><a href="{e(u)}">\U0001F4CE {e(t)}</a></div>'
                           for t, u in ev.attachments)
            body = (f'<div class="t">{title_txt}</div><div class="tm">{tm}{dur}</div>{loc}{atts}')
        parts.append(f'<div class="{" ".join(cls)}" style="{style}" title="{e(tooltip)}">{body}</div>')

        if ev.crosses_tz and g.has_end and not g.clipped_bottom:
            off = (ev.end.utcoffset() - ev.start.utcoffset()).total_seconds() / 3600
            off_txt = f"{'+' if off >= 0 else '−'}{abs(off):g}h"
            parts.append(f'<div class="tzmark" style="top:{pct(g.e)}">'
                         f'<span>now {e(tz_abbr(ev.end))} {off_txt}</span></div>')

    for g in layout.hidden[d]:
        at_top = g.s < lo * 60
        pos = "top:1px" if at_top else "bottom:1px"
        arrow = "▲" if at_top else "▼"
        parts.append(f'<div class="hidden-chip" style="{pos}" title="{e(g.ev.title)}">'
                     f'{arrow} {e(fmt_time(g.ev.start, h24))} {e(g.ev.title)}</div>')
    parts.append("</div>")
    return "".join(parts)


def _render_details(layout: Layout, h24: bool) -> str:
    e = html.escape
    out = ['<section class="details">']
    seen = set()
    for c in layout.days:
        d = c[1]
        evs = [b for b in layout.banners if _banner_span(b)[0] == d and d not in seen]
        evs += [g.ev for g in sorted(layout.segs[c] + layout.hidden[c], key=lambda g: g.s) if g.has_start]
        again = " (again, after the date line)" if d in seen else ""
        seen.add(d)
        if not evs:
            continue
        out.append(f"<h2>{d:%A, %B} {d.day}{again}</h2>")
        for ev in evs:
            when = "all day" if ev.all_day else time_range_text(ev, h24)
            if not ev.all_day and (ev.crosses_tz or ev.is_banner):
                when += f" · {fmt_dur(ev.duration)}"
            meta = [e(when)]
            if ev.location:
                meta.append(f'<a href="{e(ev.map_url)}">\U0001F4CD {e(ev.location)}</a>'
                            if ev.map_url else e(ev.location))
            meta += [f'<a href="{e(u)}">\U0001F4CE {e(t)}</a>' for t, u in ev.attachments]
            desc = strip_html(ev.description)
            out.append(f'<div class="de"><div class="h">{e(ev.title)}</div>'
                       f'<div class="m">{" · ".join(meta)}</div>'
                       + (f'<div class="d">{linkify(desc)}</div>' if desc else "") + "</div>")
    out.append("</section>")
    return "\n".join(out)


# --------------------------------------------------------------------------- CLI

def parse_hours(s: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{1,2})-(\d{1,2})", s)
    if not m or not (0 <= int(m.group(1)) < int(m.group(2)) <= 24):
        raise argparse.ArgumentTypeError("use START-END in whole hours, e.g. 7-23")
    return int(m.group(1)), int(m.group(2))


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--calendar", help="Google calendar name or id ('?' lists calendars)")
    src.add_argument("--ics", help="iCalendar URL (https/webcal) or file path")
    p.add_argument("-o", "--output", default="itinerary.html", help="output HTML file")
    p.add_argument("--from", dest="start", type=date.fromisoformat, help="first day (YYYY-MM-DD)")
    p.add_argument("--to", dest="end", type=date.fromisoformat, help="last day (YYYY-MM-DD)")
    p.add_argument("--title", help="heading (default: calendar name)")
    p.add_argument("--hours", type=parse_hours, help="hour window, e.g. 6-24 (default: auto)")
    p.add_argument("--24h", dest="h24", action="store_true", help="24-hour clock")
    p.add_argument("--paper", choices=sorted(PAPER), default="letter")
    p.add_argument("--portrait", action="store_true", help="portrait instead of landscape")
    p.add_argument("--days-per-row", type=int, help="wrap long trips into rows of N days")
    p.add_argument("--min-free", type=int, default=60, metavar="MIN",
                   help="label free gaps at least this long (0 = off, default 60)")
    p.add_argument("--details", action="store_true",
                   help="append a full event list (descriptions, links) after the page")
    p.add_argument("--tz", help="zone for floating/UTC times in ICS feeds (default: X-WR-TIMEZONE)")
    p.add_argument("--credentials", default="credentials.json", help="Google OAuth client file")
    p.add_argument("--token", default="token.json", help="cached Google OAuth token")
    a = p.parse_args(argv)

    if a.calendar:
        name, events = load_google(a.calendar, a.credentials, a.token, a.start, a.end)
    else:
        name, events = load_ics(a.ics, a.tz)

    layout = build_layout(events, a.start, a.end, a.hours)
    doc = render(name, layout, h24=a.h24, paper=a.paper, portrait=a.portrait,
                 min_free=a.min_free, details=a.details, days_per_row=a.days_per_row,
                 title=a.title)
    with open(a.output, "w", encoding="utf-8") as fh:
        fh.write(doc)
    print(f"Wrote {a.output}: {len(layout.days)} days, {len(events)} events, "
          f"hours {layout.lo}:00–{layout.hi}:00")


if __name__ == "__main__":
    main()
