# Trip itinerary → one-page HTML

`trip_calendar.py` takes one calendar (Google Calendar or any iCalendar feed) and
writes a single self-contained HTML file. You can share it as is, or print or save
it as a PDF, and it fits on one page.

![sample](examples/sample_trip.png)

* **Only the trip's days.** Columns run from the first event to the last, so a trip
  from Thursday to Monday has five columns and no padding out to full weeks.
  Trips longer than about 10 days (7 in portrait) wrap into rows on the same page.
* **The hours you use.** The vertical axis is trimmed to your earliest start and
  latest end. Hour lines stay visible, and each gap gets a label such as
  `free 3h 30m · 1–4:30pm`.
* **Time zones.** Each event is placed at the local clock time where it happens.
  * A flight or train whose start and end are in different zones is drawn from its
    local departure time to its local arrival time. It is labelled with both zones
    and the real travel time, for example `6:30pm EST → 6:35am GMT (+1) · 7h 05m`.
  * An orange line marks the moment the zone changes (`now GMT +5h`), and the day
    header shows the change (`EST → GMT`).
  * Overnight events continue into the next column, with a dashed edge.
  * A westbound date-line crossing (Tokyo → Honolulu lands "before" it took off)
    gives the repeated date its own column, marked ↺.
* **Details on each event.** Each event shows its title, times, a 📍 map link built
  from its location (or a Maps link found in the event), and 📎 links to its
  attachments. It uses the event's Google color. Hovering over an event shows the
  full description.
* **Banners for all-day and long events.** All-day events, and anything longer than
  24h (such as a hotel stay entered as check-in → check-out), become banners above
  the grid.
* **Overlaps.** Events that overlap share the column side by side.
* Use `--details` to add a full event list with descriptions and links after the
  page (it prints on page 2).

## Install

```sh
pip install -r requirements.txt     # Python 3.10+
```

## Option A: ICS feed (no OAuth)

In Google Calendar, open **Settings → (your trip calendar) → Integrate calendar →
Secret address in iCal format**, then run:

```sh
python trip_calendar.py --ics "https://calendar.google.com/calendar/ical/.../basic.ics" -o trip.html
python trip_calendar.py --ics examples/sample_trip.ics -o trip.html      # local file works too
```

Some feeds store times in UTC and drop the zone each event was entered in. When
that happens the script falls back to the calendar's zone (or `--tz`). If an
event's zones look wrong, use the API mode below.

## Option B: Google Calendar API (most accurate: per-event zones, attachments, colors)

1. In the [Google Cloud Console](https://console.cloud.google.com/), create a project
   and enable the **Google Calendar API**.
2. Under **APIs & Services → Credentials**, create an **OAuth client ID** of type
   *Desktop app*. Download it as `credentials.json` and put it next to the script.
   If the consent screen is in "Testing" mode, add yourself as a test user.
3. Run:

```sh
python trip_calendar.py --calendar '?'                       # list your calendars
python trip_calendar.py --calendar "Japan 2027" -o japan.html
```

The first run opens a browser window to sign in. A read-only token is then cached
in `token.json`.

## Options

| flag | |
|---|---|
| `--from / --to YYYY-MM-DD` | limit to a date range (default: the whole calendar) |
| `--hours 7-23` | fix the hour window (default: auto). Events outside it show as ▲/▼ chips |
| `--24h` | use a 24-hour clock |
| `--paper letter\|a4\|legal\|tabloid\|a3`, `--portrait` | page size (default: letter, landscape) |
| `--days-per-row N` | wrap columns into rows of N days |
| `--min-free 60` | label free gaps of at least this many minutes (`0` turns labels off) |
| `--details` | add a full event list after the page |
| `--title "..."` | heading (default: the calendar name) |
| `--tz Europe/Paris` | zone for floating or UTC times in ICS feeds |

To print, open the HTML in a browser and choose Print. The page size and margins
are already set, and backgrounds are forced on so the colors print.

## Tips for the calendar itself

* For flights and trains, set the start zone to the origin and the end zone to the
  destination. In Google Calendar, click **Time zone** in the event editor.
* Attach tickets and boarding passes to the event (Drive attachments). They appear
  as 📎 links.

## Tests

```sh
python -m pytest tests
```
