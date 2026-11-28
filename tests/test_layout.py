import os
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import trip_calendar as tc  # noqa: E402

NY, LON, PAR = ZoneInfo("America/New_York"), ZoneInfo("Europe/London"), ZoneInfo("Europe/Paris")
TYO, HNL = ZoneInfo("Asia/Tokyo"), ZoneInfo("Pacific/Honolulu")


def ev(title, s, e, **kw):
    return tc.Event(title=title, start=s, end=e, **kw)


def test_eastbound_overnight_flight_splits_across_days():
    f = ev("BA", datetime(2026, 12, 3, 18, 30, tzinfo=NY), datetime(2026, 12, 4, 6, 35, tzinfo=LON))
    segs = tc.split_into_days(f)
    assert [(g.day, g.s, g.e, g.has_start, g.has_end) for g in segs] == [
        (date(2026, 12, 3), 18 * 60 + 30, 1440, True, False),
        (date(2026, 12, 4), 0, 6 * 60 + 35, False, True),
    ]
    assert f.crosses_tz
    assert tc.fmt_dur(f.duration) == "7h 05m"
    assert tc.time_range_text(f, False) == "6:30pm EST → 6:35am GMT (+1)"


def test_auto_hours_ignores_midnight_split_edges():
    f = ev("BA", datetime(2026, 12, 3, 18, 30, tzinfo=NY), datetime(2026, 12, 4, 6, 35, tzinfo=LON))
    m = ev("Museum", datetime(2026, 12, 4, 10, tzinfo=LON), datetime(2026, 12, 4, 22, tzinfo=LON))
    layout = tc.build_layout([f, m], None, None, None)
    assert (layout.lo, layout.hi) == (6, 22)
    assert layout.tz_labels[(0, date(2026, 12, 4))] == ["EST", "GMT"]


def test_westbound_dateline_repeats_the_date_in_a_new_column():
    f = ev("JL", datetime(2026, 12, 3, 21, 0, tzinfo=TYO), datetime(2026, 12, 3, 9, 30, tzinfo=HNL))
    lunch = ev("Lunch", datetime(2026, 12, 3, 11, tzinfo=HNL), datetime(2026, 12, 3, 12, tzinfo=HNL))
    temple = ev("Temple", datetime(2026, 12, 3, 9, tzinfo=TYO), datetime(2026, 12, 3, 11, tzinfo=TYO))
    assert tc.wall_interval(f)[2]
    layout = tc.build_layout([f, lunch, temple], None, None, None)
    d = date(2026, 12, 3)
    assert layout.days == [(0, d), (1, d)]
    assert {g.ev.title for g in layout.segs[(0, d)]} == {"JL", "Temple"}
    assert {g.ev.title for g in layout.segs[(1, d)]} == {"JL", "Lunch"}
    assert layout.tz_labels[(1, d)] == ["JST", "HST"]
    assert tc.time_range_text(f, False) == "9pm JST → 9:30am HST"


def test_train_with_tz_change_same_day():
    t = ev("Eurostar", datetime(2026, 12, 6, 9, 1, tzinfo=LON), datetime(2026, 12, 6, 12, 20, tzinfo=PAR))
    (g,) = tc.split_into_days(t)
    assert (g.s, g.e) == (9 * 60 + 1, 12 * 60 + 20)
    assert tc.fmt_dur(t.duration) == "2h 19m"


def test_overlapping_events_get_lanes():
    a = ev("Lunch", datetime(2026, 12, 5, 12, 30, tzinfo=LON), datetime(2026, 12, 5, 14, tzinfo=LON))
    b = ev("Call", datetime(2026, 12, 5, 13, tzinfo=LON), datetime(2026, 12, 5, 13, 30, tzinfo=LON))
    c = ev("Show", datetime(2026, 12, 5, 19, tzinfo=LON), datetime(2026, 12, 5, 22, tzinfo=LON))
    layout = tc.build_layout([a, b, c], None, None, None)
    segs = {g.ev.title: g for g in layout.segs[(0, date(2026, 12, 5))]}
    assert (segs["Lunch"].lane, segs["Lunch"].lanes) == (0, 2)
    assert (segs["Call"].lane, segs["Call"].lanes) == (1, 2)
    assert segs["Show"].lanes == 1


def test_long_timed_event_becomes_banner_and_days_have_no_padding():
    hotel = ev("Hotel", datetime(2026, 12, 3, 15, tzinfo=PAR), datetime(2026, 12, 7, 11, tzinfo=PAR))
    x = ev("Thing", datetime(2026, 12, 4, 10, tzinfo=PAR), datetime(2026, 12, 4, 11, tzinfo=PAR))
    layout = tc.build_layout([hotel, x], None, None, None)
    assert layout.banners == [hotel]
    assert layout.days[0] == (0, date(2026, 12, 3)) and layout.days[-1] == (0, date(2026, 12, 7))


def test_free_gaps():
    a = ev("A", datetime(2026, 12, 5, 9, tzinfo=LON), datetime(2026, 12, 5, 10, tzinfo=LON))
    b = ev("B", datetime(2026, 12, 5, 10, 30, tzinfo=LON), datetime(2026, 12, 5, 12, tzinfo=LON))
    segs = [g for e in (a, b) for g in tc.split_into_days(e)]
    assert tc.free_gaps(segs, 8 * 60, 18 * 60, 60) == [(8 * 60, 9 * 60), (12 * 60, 18 * 60)]


def test_events_outside_hour_window_are_kept_as_chips():
    a = ev("Red-eye", datetime(2026, 12, 5, 1, tzinfo=LON), datetime(2026, 12, 5, 2, tzinfo=LON))
    b = ev("B", datetime(2026, 12, 5, 10, tzinfo=LON), datetime(2026, 12, 5, 12, tzinfo=LON))
    layout = tc.build_layout([a, b], None, None, (7, 23))
    assert [g.ev.title for g in layout.hidden[(0, date(2026, 12, 5))]] == ["Red-eye"]


def test_render_sample_ics(tmp_path):
    sample = os.path.join(os.path.dirname(__file__), "..", "examples", "sample_trip.ics")
    out = tmp_path / "out.html"
    tc.main(["--ics", sample, "-o", str(out), "--details"])
    text = out.read_text()
    assert "now GMT +5h" in text and "now EST −6h" in text
    assert "Boarding pass.pdf" in text
    assert text.count('class="dayhead') == 6
