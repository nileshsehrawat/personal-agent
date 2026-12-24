"""Finds free time and the best days for things. Pure: no database, clock or model, every input is an
argument. Times are naive local."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from itertools import combinations
from math import ceil
from typing import Dict, List, Optional, Set, Tuple

from app.dates import DAY_NAMES, runs_on

STEP = 15                                   # minutes, start times land on this grid
LEAD = 30                                   # soonest start from now
DEFAULT_WAKE, DEFAULT_BED = time(7), time(22, 30)
EVENT_MIN, UNTIMED_MIN, UNTIMED_CAP = 60, 30, 120
ADJACENT, WRONG_TIME = 240, 600             # costs, in minutes of load
SMALL_MOVE = timedelta(hours=3)             # further than this, another day suits better than the same one
ANCHOR = {"morning": time(7), "afternoon": time(14), "evening": time(18), "any": time(18)}
BAND = {"morning": (0, 12), "afternoon": (12, 17), "evening": (17, 24), "any": (0, 24)}
Span = Tuple[datetime, datetime]


@dataclass(frozen=True)
class Routine:
    name: str
    kind: str                               # work | sleep | other
    days: str                               # 'daily' or 'mon,tue'
    start: time
    end: time                               # end <= start means it ends the next day


@dataclass(frozen=True)
class DayException:
    kind: str                               # off | hours | away
    start: Optional[time] = None
    end: Optional[time] = None


@dataclass(frozen=True)
class Item:                                 # an open todo or event with a date
    id: int
    day: date
    at: Optional[time]
    kind: str = "task"                      # task | event
    minutes: Optional[int] = None
    habit_id: Optional[int] = None


@dataclass(frozen=True)
class Day:
    day: date
    kind: str                               # work | off | away
    busy: Tuple[Span, ...]
    free: Tuple[Span, ...]                  # awake, unblocked, from now on
    load: int                               # minutes of work, events and todos; not sleep
    spare: int                              # free minutes left after untimed todos, which count for at most 2 hours
    free_minutes: int
    todo_minutes: int                       # what the day's untimed todos need, all of them
    work_end: Optional[datetime] = None


@dataclass(frozen=True)
class Session:
    start: datetime
    minutes: int
    why: Tuple[str, ...]


@dataclass(frozen=True)
class Plan:
    sessions: Tuple[Session, ...]
    short_by: int
    skipped: Dict[date, str]                # past | done | planned | not_allowed | away | called_off | full


def _span(d, start, end) -> Span:
    s, e = datetime.combine(d, start), datetime.combine(d, end)
    return s, e if e > s else e + timedelta(days=1)


def _merge(spans):
    out = []
    for s, e in sorted(spans):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(e, out[-1][1]))
        else:
            out.append((s, e))
    return out


def _mins(spans):
    return sum(int((e - s).total_seconds() // 60) for s, e in spans)


def day_view(d: date, routine: List[Routine], exceptions: Dict[date, DayException], items: List[Item], now: datetime) -> Day:
    lo, hi = datetime.combine(d, time()), datetime.combine(d + timedelta(days=1), time())
    clip = lambda spans: [(max(s, lo), min(e, hi)) for s, e in spans if s < hi and e > lo]
    exc = exceptions.get(d)

    def of(kind):
        # yesterday too: sleep or a night shift can run into today
        return clip(_span(x, r.start, r.end) for x in (d - timedelta(days=1), d) for r in routine
                    if r.kind == kind and runs_on(r.days, x) and not (kind == "work" and x in exceptions))
    work = of("work")
    for x in (d - timedelta(days=1), d):
        e = exceptions.get(x)
        if e and e.kind == "hours":
            work += clip([_span(x, e.start, e.end)])
    sleep = of("sleep")
    if not any(r.kind == "sleep" for r in routine):
        sleep = [(lo, datetime.combine(d, DEFAULT_WAKE)), (datetime.combine(d, DEFAULT_BED), hi)]
    timed = []
    for i in items:
        minutes = i.minutes or (EVENT_MIN if i.kind == "event" else 0)
        if i.at and minutes:                # a timed task with no length is only a ping
            s = datetime.combine(i.day, i.at)
            timed.append((s, s + timedelta(minutes=minutes)))
    committed = _merge(work + of("other") + clip(timed))
    todo = sum(i.minutes or UNTIMED_MIN for i in items if i.day == d and not i.at and i.kind == "task")
    untimed = min(UNTIMED_CAP, todo)
    away = bool(exc and exc.kind == "away")
    busy = [(lo, hi)] if away else _merge(committed + sleep)
    free, cur = [], max(lo, now)
    for s, e in busy + [(hi, hi)]:
        if s > cur:
            free.append((cur, s))
        cur = max(cur, e)
    return Day(d, "away" if away else "work" if work else "off", tuple(busy), tuple(free),
               _mins(committed) + untimed, _mins(free) - untimed, _mins(free), todo, max((e for _, e in work), default=None))


def slots(day: Day, minutes: int, buffer: int, now: datetime) -> List[datetime]:
    """Every start on the 15-minute grid that fits with buffer on both sides."""
    out = []
    if day.spare < minutes + 2 * buffer:
        return out
    lo = datetime.combine(day.day, time())
    for s, e in day.free:
        first = max(s + timedelta(minutes=0 if s == now else buffer), now + timedelta(minutes=LEAD))
        t = lo + timedelta(minutes=STEP * ceil((first - lo).total_seconds() / 60 / STEP))
        while t + timedelta(minutes=minutes + buffer) <= e:
            out.append(t)
            t += timedelta(minutes=STEP)
    return out


def best_slot(day, minutes, buffer, prefer, now) -> Optional[Tuple[datetime, bool]]:
    """The start nearest the preferred hour, and whether it is inside the preferred part of the day."""
    anchor = datetime.combine(day.day, ANCHOR[prefer])
    a, b = BAND[prefer]
    found = slots(day, minutes, buffer, now)
    if not found:
        return None
    t = min(found, key=lambda x: (not a <= x.hour < b, abs(x - anchor), x))
    return t, a <= t.hour < b


def _pairs(days):
    return sum((d + timedelta(days=1)) in days for d in days)


def plan(days: List[Day], count: int, minutes: int, now: datetime, prefer="any", buffer=30, spacing=True,
         done: Set[date] = frozenset(), kept: Set[date] = frozenset(), allowed: Optional[Set[str]] = None, avoid: Set[date] = frozenset()) -> Plan:
    """count is the week's target. Sessions done or kept count towards it. At most one a day."""
    need = max(0, count - len(done | kept))
    skipped, options = {}, {}
    for v in days:
        d = v.day
        why = ("done" if d in done else "past" if d < now.date() else "planned" if d in kept
               else "not_allowed" if allowed and DAY_NAMES[d.weekday()] not in allowed
               else "away" if v.kind == "away" else "called_off" if d in avoid else None)
        slot = None if why else best_slot(v, minutes, buffer, prefer, now)
        if slot:
            options[d] = (v, *slot)
        else:
            skipped[d] = why or "full"
    k = min(need, len(options))
    fixed = set(done | kept)

    def cost(c):
        return (sum(options[d][0].load + (0 if options[d][2] else WRONG_TIME) for d in c)
                + (ADJACENT * _pairs(set(c) | fixed) if spacing else 0), c)
    chosen = min(combinations(sorted(options), k), key=cost)
    taken, out = set(chosen) | fixed, []
    works = any(v.kind == "work" for v in days)  # else the office hours may simply not be known
    for d in chosen:
        v, start, fits = options[d]
        why = [("no office" if works else "free") if v.kind == "off" else "after office" if start >= v.work_end else "before office"]
        loads = [o[0].load for o in options.values()]
        if v.load == min(loads) < max(loads):
            why.append("lightest day")
        if not fits:
            why.append(f"no {prefer} slot")
        if spacing and {d - timedelta(days=1), d + timedelta(days=1)} & taken:
            why.append("back to back")
        out.append(Session(start, minutes, tuple(why)))
    return Plan(tuple(out), need - k, skipped)


def clashes(day: Day, start: datetime, minutes: int, buffer: int) -> bool:
    """True if the session no longer fits. Build `day` without the session itself."""
    a, b = start - timedelta(minutes=buffer), start + timedelta(minutes=minutes + buffer)
    return any(s < b and e > a for s, e in day.busy)


def move(days: List[Day], start: datetime, minutes: int, now: datetime, prefer="any", buffer=30,
         taken: Set[date] = frozenset()) -> Optional[Session]:
    """A new time for one session: a small shift on the same day, else the best other day not in taken, else any time that day."""
    same = plan([v for v in days if v.day == start.date()], 1, minutes, now, prefer, buffer).sessions
    if same and abs(same[0].start - start) <= SMALL_MOVE and f"no {prefer} slot" not in same[0].why:
        return same[0]
    others = plan([v for v in days if v.day not in taken and v.day != start.date()], 1 + len(taken - {start.date()}), minutes, now,
                  prefer, buffer, done=taken - {start.date()}).sessions
    return (others or same or (None,))[0]


def pull_to(days: List[Day], target: date, planned: Set[date], done: Set[date] = frozenset()) -> Optional[date]:
    """Which planned later day is worth swapping for target (a day that just got free). None if no swap saves ADJACENT or more."""
    load = {v.day: v.load for v in days}
    if target in planned | done or target not in load:
        return None

    def cost(ds):
        return sum(load.get(d, 0) for d in ds) + ADJACENT * _pairs(ds | done)
    saving = {d: cost(planned) - cost(planned - {d} | {target}) for d in planned if d > target}
    best = max(saving, key=lambda d: (saving[d], d), default=None)
    return best if best and saving[best] >= ADJACENT else None
