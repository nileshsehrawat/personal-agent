import unittest
from datetime import date, datetime, time, timedelta

from app.planner import DayException, Item, Routine, best_slot, clashes, day_view, move, plan, pull_to

MON = date(2026, 12, 28)
WEEK = [MON + timedelta(days=i) for i in range(7)]
OFFICE = [Routine("Office", "work", "mon,tue,wed,thu,fri", time(9), time(17, 30))]


def at(day, hour, minute=0):
    return datetime.combine(WEEK[day], time(hour, minute))


def views(now, items=(), exc=None, routine=OFFICE):
    return [day_view(d, routine, exc or {}, list(items), now) for d in WEEK]


def run(count, now=at(0, 8), items=(), exc=None, routine=OFFICE, minutes=60, **options):
    return plan(views(now, items, exc, routine), count, minutes, now, **options)


def times(p):
    return [f"{s.start:%a %H:%M}" for s in p.sessions]


class Plan(unittest.TestCase):
    def check(self, p, expected, short=0):
        self.assertEqual((times(p), p.short_by), (expected.split(", ") if expected else [], short))

    def test_four_times_uses_the_weekend_and_spreads_the_rest(self):
        p = run(4)
        self.check(p, "Mon 18:00, Wed 18:00, Sat 18:00, Sun 18:00")
        self.assertEqual(p.sessions[0].why, ("after office",))
        self.assertIn("no office", p.sessions[2].why)
        self.check(run(4, prefer="morning"), "Tue 07:30, Thu 07:30, Sat 07:30, Sun 07:30")

    def test_what_is_done_or_planned_counts(self):
        self.check(run(4, now=at(1, 8), done={WEEK[0]}), "Wed 18:00, Sat 18:00, Sun 18:00")
        self.check(run(5, kept={WEEK[1], WEEK[3], WEEK[5], WEEK[6]}), "Mon 18:00")
        self.check(run(3, now=at(3, 8), done=set(WEEK[:3])), "")

    def test_says_when_the_week_is_too_short(self):
        self.check(run(4, now=at(5, 10)), "Sat 18:00, Sun 18:00", short=2)
        self.check(run(1, now=at(6, 21, 30)), "", short=1)

    def test_full_away_and_disallowed_days_are_skipped(self):
        self.check(run(2, items=[Item(1, WEEK[5], time(8), "event", 840)]), "Mon 18:00, Sun 18:00")
        self.check(run(2, exc={WEEK[5]: DayException("away"), WEEK[6]: DayException("away")}), "Mon 18:00, Wed 18:00")
        self.check(run(2, allowed={"tue", "thu"}), "Tue 18:00, Thu 18:00")

    def test_a_day_off_is_preferred(self):
        self.check(run(3, exc={WEEK[2]: DayException("off")}), "Wed 18:00, Sat 18:00, Sun 18:00")
        self.check(run(1, items=[Item(i, WEEK[5], None) for i in range(4)]), "Sun 18:00")

    def test_time_of_day_works_around_the_calendar(self):
        self.check(run(1, allowed={"wed"}, items=[Item(1, WEEK[2], time(17, 30), "event", 90)]), "Wed 19:30")
        self.check(run(1, allowed={"mon"}, now=at(0, 18, 20)), "Mon 19:00")
        self.check(run(1, allowed={"wed"}, prefer="afternoon", exc={WEEK[2]: DayException("hours", time(9), time(13, 15))}), "Wed 14:00")
        late = run(1, allowed={"thu"}, prefer="evening", exc={WEEK[3]: DayException("hours", time(9), time(21))})
        self.check(late, "Thu 07:30")
        self.assertIn("no evening slot", late.sessions[0].why)
        self.check(run(1, allowed={"tue"}, items=[Item(1, WEEK[1], time(18, 30))]), "Tue 18:00")  # a ping takes no time

    def test_sleep_hours(self):
        late_riser = OFFICE + [Routine("Sleep", "sleep", "daily", time(23, 30), time(7, 30))]
        self.check(run(1, routine=late_riser, prefer="morning", allowed={"tue"}), "Tue 18:00")

    def test_unknown_office_hours_are_not_called_a_day_off(self):
        p = run(4, routine=[])
        self.check(p, "Mon 18:00, Wed 18:00, Fri 18:00, Sun 18:00")
        self.assertEqual({s.why for s in p.sessions}, {("free",)})

    def test_never_two_a_day(self):
        self.assertEqual(len(run(7).sessions), 7)


class Days(unittest.TestCase):
    def test_free_time(self):
        v = views(at(0, 8))[1]
        self.assertEqual([(f"{a:%H:%M}", f"{b:%H:%M}") for a, b in v.free], [("07:00", "09:00"), ("17:30", "22:30")])
        self.assertEqual((v.load, v.spare), (510, 420))

    def test_night_shift_runs_into_the_next_day(self):
        v = views(at(0, 8), routine=[Routine("Shift", "work", "mon", time(22), time(6)), Routine("S", "sleep", "none", time(1), time(2))])[1]
        self.assertEqual(v.busy[0], (at(1, 0), at(1, 6)))

    def test_clash(self):
        n = at(0, 8)
        v = views(n, [Item(1, WEEK[1], time(18, 30), "event", 60)])[1]
        self.assertTrue(clashes(v, at(1, 18), 60, 30))
        self.assertEqual(best_slot(v, 60, 30, "evening", n), (at(1, 20), True))
        self.assertFalse(clashes(views(n)[1], at(1, 18), 60, 30))


class Moves(unittest.TestCase):
    def test_same_day_first_then_another(self):
        n, taken = at(0, 8), {WEEK[1], WEEK[3], WEEK[5]}
        later = move(views(n, [Item(1, WEEK[1], time(17, 30), "event", 60)]), at(1, 18), 60, n, "evening", taken=taken)
        self.assertEqual(later.start, at(1, 19))
        busy = views(n, exc={WEEK[1]: DayException("hours", time(9), time(21))})
        self.assertEqual(move(busy, at(1, 18), 60, n, "evening", taken=taken | {WEEK[6]}).start, at(0, 18))
        # Free at 07:30 that day, but that is no small shift
        self.assertEqual(move(busy, at(1, 18), 60, n, taken=taken).start, at(6, 18))
        away = views(at(6, 8), exc={WEEK[6]: DayException("away")})
        self.assertIsNone(move(away, at(6, 18), 60, at(6, 8), "evening", taken={WEEK[6]}))

    def test_pull_to_a_free_day_only_if_it_helps(self):
        free = views(at(1, 8), exc={WEEK[1]: DayException("off")})
        self.assertEqual(pull_to(free, WEEK[1], {WEEK[2], WEEK[4], WEEK[5], WEEK[6]}), WEEK[4])
        self.assertIsNone(pull_to(views(at(5, 8)), WEEK[5], {WEEK[6]}))
