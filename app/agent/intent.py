"""Checks on what the user literally asked for, applied to the model's tool calls. Models get these
wrong often enough that code decides."""
import re
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, Optional

from app.config import now_local
from app.dates import parse_date, parse_time

_REMIND = re.compile(r"\b(?:remind|nudge|ping|alert)\b(.*?)(?=[.!?](?:\s|$)|\n|\b(?:remind|nudge|ping|alert)\b|$)", re.I | re.S)
_LEAD = re.compile(r"\b(?:before|early|earlier|ahead|prior|advance)\b", re.I)
_CLOCK = re.compile(r"(\bat\s+)?\b(\d{1,2})(?:[:.](\d{2}))?(?:\s*([ap])\.?m\b\.?)?(\s*(?:baje|bje|बजे))?", re.I)
_SENTENCE = re.compile(r"[.!?]\s+|\n")
# A day, other than today
_DAY = re.compile(
    r"\b(?:tomorrow|tmrw?|kal|parso\w*|(?:mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?s?|(?:som|mangal|budh|guru|shukra?|shani|ravi|it)[vw]aa?r|"
    r"weekend|next (?:week|month)|days?|din|every|each|daily|\d{1,2}(?:st|nd|rd|th)|\d{1,2}/\d{1,2}|\d{4}-\d\d-\d\d|"
    r"\d{1,2} (?:jan|feb|mar|apr|may|june?|july?|aug|sep|oct|nov|dec)[a-z]*|(?:jan|feb|mar|apr|may|june?|july?|aug|sep|oct|nov|dec)[a-z]* \d{1,2})\b|"
    r"कल|परसों|सोमवार|मंगलवार|बुधवार|गुरुवार|शुक्रवार|शनिवार|रविवार", re.I)
_MORNING = re.compile(r"\b(?:mornings?|mrng|sub+a?h+a?|subeh|sa[vw]ere|breakfast|wake|alarm|utha\w*|before (?:office|work))\b|सुबह", re.I)
_PART_OF_DAY = [(re.compile(words, re.I), hours) for words, hours in (
    (r"\b(?:morning|subah|savere)\b|सुबह", range(3, 12)), (r"\b(?:afternoon|dopahar|dopeher)\b|दोपहर", range(12, 18)),
    (r"\b(?:evening|shaam|sham)\b|शाम", range(16, 22)), (r"\b(?:night|tonight|raat)\b|रात", range(18, 24)))]
_RELATIVE = re.compile(r"\bin\s+(?:\d+|an?|half an)\s*(?:m|min|mins|minutes?|h|hrs?|hours?)\b", re.I)


def _asks_for(text: str, hour: int, minute: int) -> Optional[str]:
    """'exact' if text names this clock time, 'either' if it could be am or pm ('6:30'), else None."""
    for at, h, m, half, baje in _CLOCK.findall(text):
        if not (at or m or half or baje) or int(m or 0) != minute:
            continue
        h = int(h)
        if half:
            h = h % 12 + (12 if half.lower() == "p" else 0)
        if not half and h <= 12 and h % 12 == hour % 12:
            return "either"
        if h == hour:
            return "exact"
    return None


# Words that show the user wants something gone or called off
_REMOVAL = re.compile(
    r"\b(?:delet\w*|remov\w*|forget|scrap|drop\w*|clear|pause\w*|end(?:ing)?(?! of)|give up|giving up|break from|cancel\w*|stop\w*|quit\w*|on hold|undo|erase|wipe|discard|get rid|skip\w*|"
    r"not?|nah|nope|never|cannot|(?:only|just) (?:for )?(?:today|once|tomorrow)|one[- ]off|wrong|mistake|duplicate|leave it|no longer|"
    r"(?:take|turn|call|switch|knock)\w*\b.{0,60}?\boff|"
    r"hata\w*|nahi\w*|nhi|mat|ch+h?o+d+\w*|chhor\w*|rehne|band k\w+|nikal\w*|"
    r"(?:ca|wo|do|did|is|are|was|does|should|could|would)n[' ]?t)\b|हटा|नहीं|मत|बंद|रद्द|छोड़|निकाल", re.I)
# Answers to a question such as "Delete both?". Only when the message is nothing else: "ok, what's next?" agrees to nothing
_PLAIN_NO = re.compile(r"\b(?:not?|nah|nope|never|cannot|wrong|mistake|duplicate|mat|nahi\w*|nhi)\b", re.I)
_AGREES = re.compile(
    r"(?:(?:yes|yeah|yep|yup|sure|ok|okay|haan|han|ha|ji|confirm|confirmed|do|it|go ahead|please|both|all of them|all|that one|those|the|"
    r"first|second|third|last|one|and|that|this|go for it|pls|plz|sure thing|y|kar ?do|kr ?do|bhai|yaar|sab|👍|\#?\d+)[\s,.!]*)+", re.I)
FOLLOW_UP_WORDS = 6  # "the bank one", after "delete the call todo" and "Which one?"
# Ending a goal can't be guessed: it takes clear words, and none that mean time off. Anything else skips one week
_ENDS_GOAL = re.compile(r"\b(?:stop tracking|quit\w*|giv(?:e|ing) up|end(?! of)|delete|for good|for ?ever|permanently|no longer|any ?more|"
                        r"(?:drop|remove|cancel|scrap)\b.{0,20}\bgoal)\b", re.I)
_TIME_OFF = re.compile(r"\b(?:paus\w*|skip\w*|sick|ill|unwell|for now|break|on hold|travel\w*|(?:not|\w+n't|without) (?:\w+ )?(?:end|delet\w*|quit\w*))\b", re.I)
_ONE_DAY = re.compile(r"\b(?:today|tonight|tomorrow|aaj|kal|till|until|(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?)\b", re.I)
_SCHEDULE = re.compile(r"\b(?:brief\w*|review|check|schedul\w*|messages?|send|every|daily|weekdays?|morning|evening|night|pause|resume|start|"
                       r"instead|remind\w*|at \d|to \d|[ap]m|\d[:.]\d\d|make it|make this|change|move|push|shorter|longer|earlier|later|include|add)\b", re.I)
_WEEKEND = re.compile(r"\b(?:7|seven) days|\bsat(?:urday)?s?\b|\bsun(?:day)?s?\b|\bweekends?\b|\ball week\b", re.I)
_ONE_WEEK = re.compile(r"\b(this|next|iss?|agle) (?:week|hafte)\b", re.I)
_WEEKS = {"this": "this", "is": "this", "iss": "this", "next": "next", "agle": "next"}
_FROM_WEEK = re.compile(r"\b(?:from|start|starting) (?:this|next) week\b|\bhafte se\b", re.I)
# "4 times a week", but not "I have a week off"
_EVERY_WEEK = re.compile(r"\b(?:every|each|per|har) (?:single )?(?:week|hafte)\b|\bweekly\b|(?:\d|\btimes|\bdays|\bsessions|\bonce|\btwice|\bthrice) a week\b", re.I)
_ANY_TIME = re.compile(r"\bany ?time\b|\bany time of|\bwhenever\b|\bkabhi\b", re.I)


def _removes(tool: str, args: Dict[str, Any]) -> bool:
    return (tool in ("delete_todo", "delete_memory", "delete_schedule", "delete_habit")
            or tool == "update_todo" and args.get("status") == "cancelled"
            or tool == "set_routine" and str(args.get("days")).strip().lower() == "none"
            or tool == "plan_sessions" and args.get("times") == 0)


def is_asked_for(message: str, tool: str, args: Dict[str, Any], previous: str = "") -> bool:
    """
    Removing something, or changing a scheduled message, needs a sign of it in the user's own words,
    so text stored in a todo or memory can't cause it. previous: the message before, for short answers.
    """
    message, previous = plain(message), plain(previous)
    if _removes(tool, args):
        follow_up = len(message.split()) <= FOLLOW_UP_WORDS and "?" not in message and bool(_REMOVAL.search(previous))
        return follow_up or bool(_REMOVAL.search(message)) or agrees(message)
    return tool != "update_schedule" or bool(_SCHEDULE.search(message) or _REMOVAL.search(message)) or agrees(message)


def says_finished(message: str) -> bool:
    return bool(_FINISHED.search(plain(message)))


_MAIL = re.compile(r"\b(?:e-?)?mails?\b|\binbox\b|\brepl(?:y|ied)\b|\bunsubscribe\w*", re.I)
_MAIL_DONE = re.compile(
    r"\b(?:I(?:'ve| have)?|just|been|is|it's) (?:just |now |also |already )?(?:replied|answered|emailed|mailed|forwarded|unsubscribed|archived|"
    r"sent (?:them |him |her |it |the |a |an |your )*(?:e-?mail|mail|reply|response|answer|message|note)|(?:deleted|removed) (?:the |that |this |your )*(?:\w+ )?(?:e-?mail|mail))\b|"
    r"\b(?:reply|mail|jawab) (?:kar|bhej) ?(?:diya|di|dia)\b|\breply sent\b", re.I)


def is_only_a_mail_question(message: str) -> bool:
    """'any important mail?', and nothing else to do or to answer."""
    return len(message.split()) <= 8 and bool(_MAIL.search(message)) and not re.search(r"\b(?:and|aur|also|then|reply|answer|write|send|delete|unsubscribe|say)\b", message, re.I)


def claims_mail_action(message: str, reply: str) -> bool:
    """The bot can only read mail. True if the reply says it answered, sent or deleted one."""
    return bool(_MAIL.search(plain(message)) and _MAIL_DONE.search(plain(reply)))


def without_a_plain_no(message: str) -> str:
    """"not mine lol" about a forwarded message is no request to remove anything."""
    return _PLAIN_NO.sub(" ", plain(message))


def agrees(message: str) -> bool:
    return bool(_AGREES.fullmatch(plain(message).strip()))


def plain(text: str) -> str:
    return text.replace("\u2019", "'")  # phone keyboards type can’t


def skipped_week(message: str) -> Optional[str]:
    """'this' or 'next' for "skip gym next week", which is the whole week and not single sessions."""
    message = plain(message)
    named = {_WEEKS[w.lower()] for w in _ONE_WEEK.findall(message)}
    single = _ONE_DAY.search(message) or re.search(r"\b(?:one|a|ek|two|\d+) (?:gym |of |session|day)|\bsessions? on\b", message, re.I)
    return min(named) if len(named) == 1 and _REMOVAL.search(message) and not single else None


_FINISHED = re.compile(r"\b(?:complet(?:ed|e kar\w*)|finished|done|did|wrapped up|ho ?ga?ya|kar ?(?:diya|liya)|khatam)\b|हो गया|कर दिया|कर लिया", re.I)
# "every day", "roz", "on weekdays", "mondays", "at 8 and 9 daily"
_REPEATS = re.compile(
    r"\b(?:every(?:day)?|each|daily|weekly|weekdays?|weekends?|(?:mon|tues|wednes|thurs|fri|satur|sun)days|mornings|evenings|nights|nightly|"
    r"repeat\w*|recurring|regular\w*|always|routine|schedul\w*|mon ?(?:-|to) ?fri|(?:mon|tue|wed|thu|fri|sat|sun)s?(?: ?(?:,|and|&) ?(?:mon|tue|wed|thu|fri|sat|sun)s?)+|"
    r"roz\w*|har|hamesha|pratidin)\b|हर|रोज़?|प्रतिदिन", re.I)


def _which_week(message: str, previous: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """
    Which week a goal is meant for, and whether for every week. One week named in the user's words decides;
    with both or none, the model's choice stands. What stays open (None) continues what the user was talking
    about, see plan_service.
    """
    if agrees(message):  # "yes" to "End it for good?"
        message = previous
    named = {_WEEKS[w.lower()] for w in _ONE_WEEK.findall(message)}
    # Models fill in "this" when no week was named, so that alone says nothing
    week = min(named) if len(named) == 1 else args.get("week") if named or args.get("week") == "next" else None
    if args.get("times") != 0:
        prefer = args.get("prefer") if args.get("prefer") != "any" or _ANY_TIME.search(message) else None
        repeats = True if _EVERY_WEEK.search(message) else False if named and not _FROM_WEEK.search(message) else args.get("repeats") or None
        return {**args, "week": week, "repeats": repeats, "prefer": prefer}
    if not named and _ONE_DAY.search(message) and not re.search(r"\bgoal\b", message, re.I):
        raise ValueError("That is about single days, not the whole goal. Cancel those days' sessions with update_todo, status cancelled.")
    return {**args, "week": week, "repeats": bool(not named and _ENDS_GOAL.search(message) and not _TIME_OFF.search(message))}


def check(message: str, tool: str, args: Dict[str, Any], now: Optional[datetime] = None, previous: str = "",
          recent: str = "", due: Optional[date] = None) -> Dict[str, Any]:
    """Corrects arguments. Raises ValueError, with a message for the model, if it needs another tool."""
    message = plain(message)
    if tool == "set_routine" and args.get("kind") == "work" and args.get("days") == "daily" and not _WEEKEND.search(message):
        return {**args, "days": "weekdays"}  # "office 9 to 5:30 daily" does not mean Sunday
    if tool == "save_plan" and isinstance(args.get("items"), list):
        return {**args, "items": [_plan_item(message, item, now) for item in args["items"]]}
    if tool == "add_schedule" and not _REPEATS.search(message) and not _REPEATS.search(plain(previous)) \
            and not (agrees(message) and _REPEATS.search(plain(recent))):
        raise ValueError("Not saved: the user didn't say it repeats. For a one-off, call add_todo with that due_date and due_time. If it is unclear, ask.")
    if tool == "plan_sessions":
        return _which_week(message, plain(previous), args)
    return exact_reminder(message, tool, args, now, recent, due)


def _plan_item(message: str, item: Any, now: Optional[datetime]) -> Any:
    """'call Raj at 7', said at 9 in the morning, is 19:00."""
    if not isinstance(item, dict) or not item.get("time") or item.get("day") not in (None, "", "today"):
        return item
    now = now or now_local()
    fixed = exact_reminder(message, "add_todo", {"due_date": str(now.date()), "due_time": item["time"]}, now)
    return {**item, "time": fixed["due_time"]} if fixed["due_date"] == str(now.date()) else item


def exact_reminder(message: str, tool: str, args: Dict[str, Any], now: Optional[datetime] = None,
                   recent: str = "", due: Optional[date] = None) -> Dict[str, Any]:
    """
    'Remind me at 6:30' means a ping at 6:30 with a Done button, even if the model filed it as
    an event, which would remind 30 minutes early. Other items in the message are left alone.
    recent: what was said just before. due: the date the todo has now.
    """
    if tool not in ("add_todo", "update_todo") or not args.get("due_time"):
        return args
    try:
        at = parse_time(args["due_time"])
        fixed = {**args, **_next_one(message, args, at, now or now_local(), recent, due)}
    except ValueError:
        return args  # the tool explains what is wrong with it
    for part in _REMIND.findall(message):
        if not _LEAD.search(part) and (_asks_for(part, at.hour, at.minute) or _RELATIVE.search(part)):
            return {**fixed, "kind": "task", "remind_before": 0}
    return fixed


def _next_one(message: str, args: Dict[str, Any], at: time, now: datetime, recent: str, due: Optional[date]) -> Dict[str, str]:
    """
    '9:30' without am, pm or a day is the next one coming up: said in the evening, tonight. The date and time
    to use instead of the model's, if they differ. A day or part of the day the user named always wins.
    """
    said = [s for s in _SENTENCE.split(message) if _asks_for(s, at.hour, at.minute)]
    if not said or any(_asks_for(s, at.hour, at.minute) == "exact" or _DAY.search(s) for s in said):
        return {}
    today = now.date()
    day = parse_date(args.get("due_date")) or due
    around = f"{message}\n{recent}"
    if day and day > today and (day == due or day > today + timedelta(days=1) or _DAY.search(around) or _MORNING.search(around)):
        return {}
    moment = datetime.combine(today, at)
    if moment <= now and at.hour < 12:
        moment += timedelta(hours=12)
    if moment <= now or any(p.search(s) and moment.hour not in hours for p, hours in _PART_OF_DAY for s in said):
        return {}
    if moment.time() == at and (day is None or day == today):
        return {}
    return {"due_date": str(today), "due_time": f"{moment:%H:%M}"}
