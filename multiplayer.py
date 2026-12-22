"""Multiplayer rooms: who may join, who sits where, what each of them may know, and in which order things happen.

A :class:`Hub` holds the open rooms of this Chronos. A :class:`Room` is one lobby and the match played in it. The rules stay in ``rules.py`` and the game in ``match.py``: a
room decides *whether* a command is acceptable now and from whom, hands it to the :class:`~applications.chronos.match.Match`, and publishes what each recipient may see
(``Match.table_view``). Nothing here talks HTTP; ``lan.py`` does that for the players and ``routes.py`` for the host.

* **Stages.** ``lobby -> deployment -> planning -> resolving -> playback -> (choice | planning | complete)``, and ``complete -> lobby`` for a rematch. ``TRANSITIONS`` is
  the whole list; anything else is refused. *Paused* is a condition on top of a stage, not a stage: the stage waits, with its remaining time, until the match resumes.
* **Identity.** A participant is known by a random 256-bit key held in an HttpOnly cookie; the room keeps only its SHA-256. The seat is read from that session, never
  from a request. The PIN only lets somebody ask to join: the host still has to admit them.
* **Order.** Every change raises the room's ``cursor`` and appends an event. A client asks for "everything after cursor N" and gets one consistent snapshot plus the
  turns it lacks, so a missed or repeated answer cannot put it out of step.
* **Commands** carry a client-made id (a repeat returns the first answer) and the match and turn they are meant for (anything else is refused as stale).
* **Computer seats** think outside the room's lock, one at a time, on ``Match.observation`` (what that seat may know), with a time limit. If SLAI does not answer in time or
  fails, the scripted opponent plays that turn and everyone is told.
"""
from __future__ import annotations

import copy
import hashlib
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
import uuid
from collections import OrderedDict, deque
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Iterable

from ..tools.errors import AppError, BadRequest, Conflict, DependencyMissing, Forbidden, NotFound, StorageError, Unauthorized, classify_sqlite
from . import qr
from . import rules as R
from .match import CHOICE, DEPLOYMENT, PLANNING, Match, describe_turn, hosted_mode
from .npc import LEVELS
from .sentinel import Sentinel

if TYPE_CHECKING:                                                    # pragma: no cover
    from .app import ChronosApp

CONTRACT = "chronos.table.v1"                                        # the version of what a table client is sent; a client that does not know it must reload
LOBBY, RESOLVING, PLAYBACK, COMPLETE, CLOSED = "lobby", "resolving", "playback", "complete", "closed"
TRANSITIONS: dict[str, frozenset[str]] = {
    LOBBY: frozenset({DEPLOYMENT, CLOSED}),
    DEPLOYMENT: frozenset({PLANNING, COMPLETE, CLOSED}),
    PLANNING: frozenset({RESOLVING, COMPLETE, CLOSED}),
    RESOLVING: frozenset({PLAYBACK}),
    PLAYBACK: frozenset({PLANNING, CHOICE, COMPLETE, CLOSED}),
    CHOICE: frozenset({RESOLVING, COMPLETE, CLOSED}),
    COMPLETE: frozenset({LOBBY, CLOSED}),
    CLOSED: frozenset(),
}
LIVE = (DEPLOYMENT, PLANNING, PLAYBACK, CHOICE)                      # stages of a match in progress
TIMED = {DEPLOYMENT: "deployment", PLANNING: "planning", CHOICE: "choice"}

PIN_LETTERS, PIN_DIGITS = "ABCDEFGHJKMNPQRSTUVWXYZ", "23456789"      # no I, L, O, 0 or 1: they are misread
PIN_LENGTH = 4
COMMAND = re.compile(r"[A-Za-z0-9_-]{8,64}\Z")
NAME_MAX = 24
WAITING_MAX, PARTICIPANTS_MAX, EVENTS_KEPT, COMMANDS_KEPT = 12, 48, 200, 64
PRESENCE_S = 6.0                                                     # a client that has not been heard from for this long (and is not waiting for news) is disconnected
SYNC_WAIT_MAX = 10.0
WAITING_S, REJECTED_S = 120.0, 600.0                                 # how long an unanswered request of somebody who left, and a refusal, are kept
ON_TIMEOUT = ("wait", "assist", "forfeit")
ON_DISCONNECT = ("pause", "forfeit", "takeover")


class TooManyAttempts(AppError):
    status, code = 429, "too_many_attempts"


class PinRefused(Forbidden):
    code = "pin_invalid"


class InviteRefused(Forbidden):
    """Somebody from afar without the key that is part of the host's link."""

    code = "invite_invalid"


class PinExpired(Forbidden):
    code = "pin_expired"


class AdmissionClosed(Forbidden):
    code = "admission_closed"


class NotJoined(Unauthorized):
    code = "not_joined"


class Stale(Conflict):
    """The command is for a match, turn or stage that is over."""

    code = "stale"


class Paused(Conflict):
    code = "paused"


@dataclass(frozen=True)
class Limits:
    """The ``multiplayer`` section of ``config.yaml`` that concerns rooms (the network part is in ``lan.py``)."""

    rooms_max: int = 4
    pin_minutes: int = 30
    join_attempts: int = 8                                           # wrong PINs one address may send per minute
    room_attempts: int = 40                                          # wrong PINs from everybody in ten minutes before admission closes until the host makes a new PIN
    session_hours: int = 12
    idle_hours: int = 12
    ai_timeout_s: int = 20


# ---------------------------------------------------------------------------------------------------------------------- small helpers
def normalize_pin(raw: Any) -> str:
    """The PIN as it is compared: upper case, without the spaces or dashes people add."""
    if not isinstance(raw, str) or len(raw) > 32:
        raise BadRequest("Enter the 4-character PIN shown on the host's screen.")
    pin = re.sub(r"[\s-]", "", raw).upper()
    if len(pin) != PIN_LENGTH or not pin.isascii() or not pin.isalnum():
        raise BadRequest("The PIN has exactly 4 letters and digits.")
    return pin


def make_pin(taken: Iterable[str] = ()) -> str:
    used = set(taken)
    while True:
        pin = "".join(secrets.choice(PIN_LETTERS + PIN_DIGITS) for _ in range(PIN_LENGTH))
        if any(c in PIN_LETTERS for c in pin) and any(c in PIN_DIGITS for c in pin) and pin not in used:
            return pin


def clean_name(raw: Any) -> str:
    """A nickname: 1 to 24 visible characters. Control, formatting and direction-changing characters are removed (the client draws it as text, never as markup)."""
    if not isinstance(raw, str) or len(raw) > 200:
        raise BadRequest("Enter a commander name.")
    text = "".join(c if unicodedata.category(c)[0] not in "CZ" else " " if unicodedata.category(c) == "Zs" else "" for c in unicodedata.normalize("NFKC", raw))
    name = " ".join(text.split())
    if not 1 <= len(name) <= NAME_MAX:
        raise BadRequest(f"A commander name has 1 to {NAME_MAX} characters.")
    return name


def key_hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _flag(body: dict[str, Any], name: str, default: bool) -> bool:
    value = body.get(name, default)
    if type(value) is not bool:
        raise BadRequest(f"'{name}' is true or false.")
    return value


def _whole(body: dict[str, Any], name: str, default: int, low: int, high: int, *, zero: bool = False) -> int:
    value = body.get(name, default)
    if type(value) is not int or not (low <= value <= high or (zero and value == 0)):
        raise BadRequest(f"'{name}' is a whole number from {low} to {high}{' (0 = off)' if zero else ''}.")
    return value


def _one_of(body: dict[str, Any], name: str, default: str, allowed: tuple[str, ...]) -> str:
    value = body.get(name, default)
    if value not in allowed:
        raise BadRequest(f"'{name}' is one of {', '.join(allowed)}.")
    return str(value)


def room_config(app: "ChronosApp", body: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
    """The host's settings, checked completely (the match rules by the rules engine). ``base`` supplies what ``body`` leaves out."""
    old = base or {}
    rules_in = body.get("rules", {})
    if not isinstance(rules_in, dict):
        raise BadRequest("'rules' must be an object.")
    wanted = {"size": 9, **old.get("rules", {}), **{k: v for k, v in rules_in.items() if k in ("size", "movesPerTurn", "tacticalDelays", "cavalry", "winPoints", "maxTurns")}}
    try:
        rules = app.match_rules(wanted)
    except R.RuleError as exc:
        raise BadRequest(exc.message, details={"rule": exc.code}) from exc
    raw_seats = body.get("seats", old.get("seats", [{"kind": "player"}, {"kind": "player"}]))
    if not isinstance(raw_seats, list) or len(raw_seats) != 2 or any(not isinstance(s, dict) for s in raw_seats):
        raise BadRequest("'seats' lists Player 1 and Player 2.")
    seats: list[dict[str, Any]] = []
    for raw in raw_seats:
        kind = raw.get("kind")
        if kind == "npc":
            if raw.get("level", "veteran") not in LEVELS:
                raise BadRequest(f"The NPC level is one of {', '.join(LEVELS)}.")
            seats.append({"kind": "npc", "level": raw.get("level", "veteran")})
        elif kind in ("player", "slai"):
            seats.append({"kind": kind})
        else:
            raise BadRequest("A seat is for a player, slai or an npc.")
    try:
        hosted_mode([s["kind"] for s in seats])
    except R.RuleError as exc:
        raise BadRequest(exc.message, details={"rule": exc.code}) from exc
    if any(s["kind"] == "slai" for s in seats) and app.brain is None:
        raise DependencyMissing("The SLAI player is not available.", hint="Start Chronos from inside the SLAI folder (see --check).")
    timers_in = body.get("timers", old.get("timers", {}))
    if not isinstance(timers_in, dict):
        raise BadRequest("'timers' must be an object.")
    return {
        "rules": {"size": rules.size, "movesPerTurn": rules.moves_per_turn, "tacticalDelays": rules.tactical_delays, "cavalry": rules.cavalry, "winPoints": rules.win_points,
                  "maxTurns": rules.max_turns},
        "seats": seats,
        "timers": {name: _whole(timers_in, name, 0, 15, 3600, zero=True) for name in TIMED.values()},
        "onTimeout": _one_of(body, "onTimeout", old.get("onTimeout", "assist"), ON_TIMEOUT),
        "graceSeconds": _whole(body, "graceSeconds", old.get("graceSeconds", 60), 10, 900),
        "onDisconnect": _one_of(body, "onDisconnect", old.get("onDisconnect", "pause"), ON_DISCONNECT),
        "spectators": _flag(body, "spectators", old.get("spectators", True)),
        "advice": _flag(body, "advice", old.get("advice", False)),
    }


# ---------------------------------------------------------------------------------------------------------------------- people
@dataclass
class Participant:
    id: str
    name: str
    role: str                                                        # what they asked for, then what they are: "player" or "spectator"
    key: str                                                         # SHA-256 of the session key
    joined: float
    expires: float
    status: str = "waiting"                                          # waiting -> admitted | rejected; admitted -> removed
    seat: int | None = None
    ready: bool = False
    connected: bool = False
    seen: float = 0.0
    polls: int = 0
    played: int = 0                                                  # how many turn records this client says it has played back
    commands: "OrderedDict[str, tuple[str, dict[str, Any]]]" = field(default_factory=OrderedDict)
    advice: tuple[int, dict[str, Any]] | None = None                 # the advice given for a turn (asked once, then repeated)
    asking: bool = False
    remote: bool = False                                             # came in from the internet
    warning: list[str] | None = None                                 # what SLAI found strange about the name (shown to the host)

    def saved(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "role": self.role, "key": self.key, "joined": self.joined, "expires": self.expires, "status": self.status, "seat": self.seat,
                "ready": self.ready, "remote": self.remote}


@dataclass
class Job:
    """One decision a computer seat owes. A result counts only while this very object is still the room's job for that seat."""

    match: str
    stage: str
    turn: int
    started: float
    future: "Future[Any] | None" = None


class Room:
    def __init__(self, room_id: str, config: dict[str, Any], now: float) -> None:
        self.id, self.config, self.created = room_id, config, now
        self.stage = LOBBY
        self.pin, self.pin_expires = "", 0.0
        self.invite = ""                                             # part of the link for people from afar, renewed with the PIN
        self.admission_closed = False                                # too many wrong PINs: the host must make a new one
        self.people: "OrderedDict[str, Participant]" = OrderedDict()
        self.match: Match | None = None
        self.number = 0                                              # how many matches this room has started
        self.cursor = 1
        self.events: deque[dict[str, Any]] = deque(maxlen=EVENTS_KEPT)
        self.paused: dict[str, Any] | None = None
        self.deadline: float | None = None
        self.overdue = False
        self.absent: dict[int, float] = {}                           # seat -> since when its player is away
        self.autopilot = [False, False]
        self.jobs: dict[int, Job] = {}
        self.notes: dict[int, dict[str, Any]] = {}
        self.playback_until = 0.0
        self.active = now
        self.unsaved: str | None = None
        self.retry_at = 0.0

    # -------------------------------------------------------------------------------------------------------------- facts
    @property
    def live(self) -> bool:
        return self.stage in LIVE

    def seated(self, seat: int) -> Participant | None:
        return next((p for p in self.people.values() if p.status == "admitted" and p.seat == seat), None)

    def person_seats(self) -> list[int]:
        return [s for s in (0, 1) if self.config["seats"][s]["kind"] == "player"]

    def committed(self, seat: int) -> bool:
        """Whether this seat has handed in what the stage asks for (the only thing others are told about it)."""
        m = self.match
        if m is None:
            return False
        if self.stage == DEPLOYMENT:
            return m.deployments[seat] is not None
        if self.stage == PLANNING:
            return m.plans[seat] is not None
        return self.stage == CHOICE and m.choices[seat] is not None

    def to(self, stage: str) -> None:
        if stage not in TRANSITIONS[self.stage]:
            raise Conflict(f"A match cannot go from {self.stage} to {stage}.")
        self.stage = stage
        self.deadline, self.overdue = None, False
        self.jobs.clear()

    def note(self, kind: str, now: float, *, host_only: bool = False, **details: Any) -> None:
        self.cursor += 1
        self.active = now
        self.events.append({"id": self.cursor, "type": kind, "at": round(now * 1000), "host": host_only, **details})

    def saved(self) -> dict[str, Any]:
        return {"schema": CONTRACT, "config": self.config, "stage": self.stage, "number": self.number, "cursor": self.cursor, "created": self.created,
                "people": [p.saved() for p in self.people.values() if p.status in ("waiting", "admitted")]}


# ---------------------------------------------------------------------------------------------------------------------- the rooms
class Hub:
    """All rooms. One condition variable guards them (every operation under it takes milliseconds); waiting for news and thinking happen outside it."""

    def __init__(self, app: "ChronosApp", limits: Limits | None = None, *, clock: Callable[[], float] = time.time, network: Any = None, tick_s: float = 0.25) -> None:
        self.app, self.limits, self.clock, self.tick_s = app, limits or Limits(), clock, tick_s
        self.cond = threading.Condition(threading.RLock())
        self.rooms: "OrderedDict[str, Room]" = OrderedDict()
        self.sentinel = Sentinel(enabled=False)                      # SLAI's watch over the door; ``build_server`` puts the real one here
        self.network = network                                       # the listener (``lan.Network``): opened with the first room, closed with the last
        self.failures: dict[str, deque[float]] = {}
        self.all_failures: deque[float] = deque(maxlen=1000)
        self.thinker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="chronos-think")
        self._stop = threading.Event()
        self._ticker: threading.Thread | None = None

    # -------------------------------------------------------------------------------------------------------------- opening and closing
    def create(self, body: dict[str, Any]) -> Room:
        config = room_config(self.app, body)
        with self.cond:
            if len(self.rooms) >= self.limits.rooms_max:
                raise Conflict(f"This Chronos already hosts {self.limits.rooms_max} rooms. Close one first.")
            self._open_network(body.get("address"))
            now = self.clock()
            room = Room(uuid.uuid4().hex[:12], config, now)
            self._new_pin(room)
            room.note("created", now)
            self.rooms[room.id] = room
            self._save(room)
            self._start_ticker()
            return room

    def _open_network(self, address: Any = None, port: int | None = None) -> None:
        if address is not None and not isinstance(address, str):
            raise BadRequest("'address' is one of this computer's network addresses.")
        if self.network is not None:
            self.network.open(address, port, keep=bool(self.rooms))
        self.sentinel.start()

    def _start_ticker(self) -> None:
        if self._ticker is None or not self._ticker.is_alive():
            self._stop.clear()
            self._ticker = threading.Thread(target=self._run, name="chronos-rooms", daemon=True)
            self._ticker.start()

    def recoverable(self) -> list[dict[str, Any]]:
        """Rooms left open by an earlier run (or a crash): nothing is hosted again until the host asks for it."""
        out = []
        with self.cond:
            for row in self.app.store.open_rooms():
                if row["id"] in self.rooms:
                    continue
                doc = row["doc"] or {}
                people = doc.get("people")
                config = doc.get("config")
                out.append({"id": row["id"], "updated": row["updated"], "stage": doc.get("stage"), "size": config.get("rules", {}).get("size") if isinstance(config, dict) else None,
                            "names": [str(p.get("name", "?"))[:NAME_MAX] for p in people if isinstance(p, dict) and p.get("seat") is not None] if isinstance(people, list) else []})
        return out

    def recover(self, room_id: str, address: Any = None) -> Room:
        """Open a saved room again. Its players keep their seats (their session keys are still valid); the match waits, paused, until they are back."""
        with self.cond:
            if room_id in self.rooms:
                return self.rooms[room_id]
            row = next((r for r in self.app.store.open_rooms() if r["id"] == room_id), None)
            if row is None:
                raise NotFound("That room does not exist any more.")
            if len(self.rooms) >= self.limits.rooms_max:
                raise Conflict(f"This Chronos already hosts {self.limits.rooms_max} rooms. Close one first.")
            try:
                room = self._rebuild(row)
            except (KeyError, TypeError, ValueError, AttributeError, AppError) as exc:      # RuleError is a ValueError
                reason = getattr(exc, "message", None) or f"the room document is damaged ({type(exc).__name__})"
                self.app.store.quarantine_room(room_id, reason)
                raise BadRequest(f"This room cannot be restored: {reason}", hint="It was moved aside, not deleted. Host a new match.", details={"rule": "corrupt_save"}) from exc
            self._open_network(address)
            self._new_pin(room)
            self.rooms[room.id] = room
            now = self.clock()
            room.note("recovered", now)
            if room.live or room.stage == RESOLVING:
                self._pause(room, "recovered", now)
            self._save(room)
            self._start_ticker()
            self.cond.notify_all()
            return room

    def _rebuild(self, row: dict[str, Any]) -> Room:
        doc = row["doc"]
        if doc is None or doc.get("schema") != CONTRACT:
            raise ValueError("unknown room format")
        now = self.clock()
        room = Room(row["id"], room_config(self.app, doc["config"]), now)
        room.created = float(doc["created"])
        number, cursor = doc["number"], doc["cursor"]
        if type(number) is not int or type(cursor) is not int or min(number, cursor) < 0:
            raise ValueError("bad counters")
        room.number, room.cursor = number, cursor + 1000             # past anything a client may have seen but the last save did not record
        taken: set[int] = set()
        for raw in doc["people"]:
            p = Participant(id=str(raw["id"]), name=clean_name(raw["name"]), role=raw["role"], key=str(raw["key"]), joined=float(raw["joined"]), expires=float(raw["expires"]),
                            status=raw["status"], seat=raw["seat"], ready=raw["ready"] is True, remote=raw.get("remote") is True)
            if p.role not in ("player", "spectator") or p.status not in ("waiting", "admitted") or p.seat not in (None, 0, 1) or not re.fullmatch(r"[0-9a-f]{64}", p.key):
                raise ValueError("a participant is damaged")
            if p.seat is not None:
                if p.seat in taken or p.status != "admitted":
                    raise ValueError("two people hold one seat")
                taken.add(p.seat)
            if p.expires > now:                                      # an expired session does not come back
                room.people[p.id] = p
        stage = doc["stage"]
        if stage == LOBBY:
            return room
        if stage not in (*LIVE, RESOLVING, COMPLETE) or not row["match"]:
            raise ValueError("the stage has no match")
        m = self.app.store.load_match(row["match"])
        if m is None or not m.hosted:
            raise ValueError("the match is missing")
        room.match = m
        room.stage = COMPLETE if m.over else m.phase                 # the match document is the authority on where the game stands
        for s in room.person_seats():
            room.absent[s] = now
        return room

    def close_room(self, room_id: str) -> None:
        """The host ends the room. An unfinished match is recorded as ended without a result (a match nobody has played a turn of is dropped)."""
        with self.cond:
            room = self.get(room_id)
            m = room.match
            now = self.clock()
            if m is not None and not m.over:
                if m.history:
                    m.forfeit((0, 1), "terminated", "The host ended the match.")
                self._after_match(room, abandoned=True)
            room.stage = CLOSED
            room.note("closed", now)
            self._save(room)
            if m is not None and not m.over:
                self.app.store.delete_match(m.id)
            del self.rooms[room.id]
            self.cond.notify_all()
            last = not self.rooms
        if last and self.network is not None:
            self.network.close_soon()

    def forget(self, room_id: str) -> None:
        """Discard a room that is waiting to be recovered."""
        with self.cond:
            if room_id in self.rooms:
                raise Conflict("That room is open. End it instead.")
            row = next((r for r in self.app.store.open_rooms() if r["id"] == room_id), None)
            if row is None:
                raise NotFound("That room does not exist any more.")
            self.app.store.close_room(room_id)
            if row["match"] and self.app.store.in_room(row["match"]):
                self.app.store.delete_match(row["match"])

    def close(self) -> None:
        """Chronos stops: rooms stay saved and can be recovered at the next start."""
        self._stop.set()
        with self.cond:
            for room in self.rooms.values():
                self._save(room)
            self.rooms.clear()
            self.cond.notify_all()
        if self._ticker is not None:
            self._ticker.join(timeout=2)
        self.sentinel.close()
        if self.network is not None:
            self.network.close()
        self.thinker.shutdown(wait=False, cancel_futures=True)

    def network_changed(self) -> None:
        """Something the host's lobby shows about the network is different now (called by ``lan.py``)."""
        with self.cond:
            for room in self.rooms.values():
                room.note("network", self.clock(), host_only=True)
            self.cond.notify_all()

    def get(self, room_id: str) -> Room:
        room = self.rooms.get(room_id)
        if room is None:
            raise NotFound("That room is not open.")
        return room

    # -------------------------------------------------------------------------------------------------------------- saving
    def _save(self, room: Room) -> None:
        """Write the room and its match in one transaction. If the disk refuses, play goes on from memory, the host is told, and the ticker keeps trying."""
        try:
            self.app.store.save_room(room.id, "closed" if room.stage == CLOSED else "open", room.saved(), room.match, room.created)
        except (StorageError, sqlite3.Error) as exc:
            failure = exc if isinstance(exc, StorageError) else classify_sqlite(exc)
            if room.unsaved is None:
                room.note("storage", self.clock(), host_only=True)
            room.unsaved = failure.hint or failure.message
            room.retry_at = self.clock() + 5
            return
        if room.unsaved is not None:
            room.unsaved = None
            room.note("storage_ok", self.clock(), host_only=True)

    def _changed(self, room: Room) -> None:
        self._save(room)
        self.cond.notify_all()

    # -------------------------------------------------------------------------------------------------------------- admission
    def _new_pin(self, room: Room) -> None:
        room.pin = make_pin(r.pin for r in self.rooms.values())
        room.pin_expires = self.clock() + self.limits.pin_minutes * 60
        room.invite = secrets.token_urlsafe(16)
        room.admission_closed = False

    def new_pin(self, room_id: str) -> None:
        with self.cond:
            room = self.get(room_id)
            self._new_pin(room)
            self.all_failures.clear()
            room.note("pin", self.clock(), host_only=False)
            self._changed(room)

    def _throttle(self, address: str, now: float) -> deque[float]:
        if len(self.failures) > 512:
            self.failures = {a: q for a, q in self.failures.items() if q and q[-1] > now - 60}
        mine = self.failures.setdefault(address, deque(maxlen=64))
        while mine and mine[0] <= now - 60:
            mine.popleft()
        if len(mine) >= self.limits.join_attempts:
            wait = max(1, round(mine[0] + 60 - now))
            raise TooManyAttempts(f"Too many wrong PINs. Try again in {wait} seconds.", details={"retryAfter": wait})
        return mine

    def join(self, address: str, body: dict[str, Any], key: str | None = None, *, remote: bool = False) -> tuple[Participant, str]:
        """Ask to enter a room with its PIN. Returns the participant and the session key to give to that browser. The host still has to admit them.

        From the internet the PIN alone is not enough: the 128-bit key in the host's link is needed too, and without it a PIN is not even looked at. So nobody can try
        PINs from afar, or use up everybody's attempts to keep the players out."""
        with self.cond:
            now = self.clock()
            if key is not None:
                known = self._find(key)
                if known is not None and known[1].status in ("waiting", "admitted"):
                    raise Conflict("This browser has already joined a match. Leave it first.")
            mine = self._throttle(address, now)
            pin = normalize_pin(body.get("pin"))
            name = clean_name(body.get("name"))
            role = _one_of(body, "role", "player", ("player", "spectator"))
            open_to = list(self.rooms.values())
            if remote:
                invite = body.get("invite")
                given = invite.encode("utf-8", "replace") if isinstance(invite, str) and len(invite) <= 64 else b""
                open_to = [r for r in open_to if secrets.compare_digest(r.invite.encode(), given)]
                if not open_to:
                    mine.append(now)
                    raise InviteRefused("That link is not valid any more.", hint="Ask the host for the current link and open all of it.")
            room = None
            for candidate in open_to:
                if secrets.compare_digest(candidate.pin, pin):
                    room = candidate
            if room is None:
                mine.append(now)
                self.all_failures.append(now)
                recent = sum(1 for t in self.all_failures if t > now - 600)
                if recent >= self.limits.room_attempts:
                    for r in self.rooms.values():
                        if not r.admission_closed:
                            r.admission_closed = True
                            r.note("admission_closed", now, host_only=True, attempts=recent)
                    self.cond.notify_all()
                raise PinRefused("No open room has that PIN.", hint="Check the PIN on the host's screen.")
            if room.admission_closed:
                raise AdmissionClosed("The host's room is not accepting players right now.", hint="Too many wrong PINs were entered. Ask the host for a new PIN.")
            if now >= room.pin_expires:
                raise PinExpired("That PIN has expired.", hint="Ask the host for a new PIN.")
            if role == "spectator" and not room.config["spectators"]:
                raise AdmissionClosed("The host does not allow spectators in this room.")
            waiting = [p for p in room.people.values() if p.status == "waiting"]
            if len(waiting) >= WAITING_MAX or len(room.people) >= PARTICIPANTS_MAX:
                raise AdmissionClosed("The room is full.", hint="Ask the host to make space.")
            if any(p.name.casefold() == name.casefold() for p in room.people.values() if p.status in ("waiting", "admitted")):
                raise Conflict("Somebody in the room already uses that name.", hint="Choose another commander name.")
            secret = secrets.token_urlsafe(32)
            p = Participant(id=uuid.uuid4().hex[:10], name=name, role=role, key=key_hash(secret), joined=now, expires=now + self.limits.session_hours * 3600, seen=now, connected=True, remote=remote)
            room.people[p.id] = p
            room.note("request", now, host_only=True, who=p.id, name=name, role=role)
            self._changed(room)
            self.sentinel.name(name, lambda verdict: self._warn(room, p, verdict["why"]))
            return p, secret

    def _warn(self, room: Room, p: Participant, why: list[str]) -> None:
        with self.cond:
            if room.people.get(p.id) is p and self.rooms.get(room.id) is room:
                p.warning = why
                room.note("name_warning", self.clock(), host_only=True, who=p.id, name=p.name)
                self.cond.notify_all()

    def admitted(self, key: str | None) -> bool:
        """Whether this session belongs to somebody the host has let in."""
        with self.cond:
            found = self._find(key) if key and len(key) <= 200 else None
            return found is not None and found[1].status == "admitted" and self.clock() < found[1].expires

    def internet(self, room_id: str, on: Any) -> None:
        """Open or close the way in from the internet (for every open room of this host)."""
        if type(on) is not bool:
            raise BadRequest("'open' is true or false.")
        with self.cond:
            self.get(room_id)
        if self.network is None:
            raise Conflict("The network is not available.")
        if on:
            self.network.open_internet()
        else:
            self.network.close_internet()
        self.network_changed()

    def _find(self, key: str) -> tuple[Room, Participant] | None:
        digest = key_hash(key)
        for room in self.rooms.values():
            for p in room.people.values():
                if p.key == digest:
                    return room, p
        return None

    def session(self, key: str | None) -> tuple[Room, Participant]:
        """Who a session key belongs to. An unknown, removed or expired one is nobody."""
        found = self._find(key) if key and len(key) <= 200 else None
        if found is None or found[1].status == "removed":
            raise NotJoined("You are not in a match on this host.", hint="Join with the PIN shown on the host's screen.")
        room, p = found
        if self.clock() >= p.expires:
            self._vacate(room, p, "expired")
            self._changed(room)
            raise NotJoined("Your session has expired.", hint="Join again with the PIN; the host can give you back your seat.")
        return room, p

    def _vacate(self, room: Room, p: Participant, how: str) -> None:
        """This person leaves the room for good: their key stops working and their seat, if any, is empty."""
        now = self.clock()
        seat, p.seat, p.status, p.ready, p.connected = p.seat, None, "removed", False, False
        room.note("left", now, host_only=seat is None, who=p.id, name=p.name, seat=seat, how=how)
        del room.people[p.id]
        if seat is not None and room.live:
            room.absent.setdefault(seat, now)
            self._pause(room, "vacant", now)

    # -------------------------------------------------------------------------------------------------------------- the host's administration
    def configure(self, room_id: str, body: dict[str, Any]) -> None:
        with self.cond:
            room = self.get(room_id)
            if room.stage != LOBBY:
                raise Conflict("The match settings are fixed once the match has started.")
            config = room_config(self.app, body, room.config)
            room.config = config
            for p in room.people.values():
                p.ready = False                                      # everybody agrees to the settings they see
                if p.seat is not None and config["seats"][p.seat]["kind"] != "player":
                    p.seat, p.role = None, "player"
            room.note("config", self.clock())
            self._changed(room)

    def manage(self, room_id: str, person_id: str, body: dict[str, Any]) -> None:
        """Admit, reject, seat, unseat or remove one person."""
        with self.cond:
            room = self.get(room_id)
            p = room.people.get(person_id)
            if p is None or p.status == "rejected":
                raise NotFound("That person is no longer in the room.")
            now = self.clock()
            action = body.get("action")
            if action == "reject":
                if p.status != "waiting":
                    raise Conflict("That person has already been admitted. Remove them instead.")
                p.status, p.joined = "rejected", now
                room.note("rejected", now, host_only=True, who=p.id, name=p.name)
            elif action == "remove":
                self._vacate(room, p, "removed")
            elif action == "release":
                if p.seat is None:
                    raise Conflict("That person has no seat.")
                if room.live and p.connected:
                    raise Conflict("A player who is connected keeps their seat while the match is on.", hint="Remove them if they must leave.")
                seat, p.seat, p.ready = p.seat, None, False
                room.note("released", now, who=p.id, name=p.name, seat=seat)
                if room.live:
                    room.absent.setdefault(seat, now)
                    self._pause(room, "vacant", now)
            elif action == "seat":
                self._seat(room, p, body.get("seat"), now)
            elif action == "spectate":
                if not room.config["spectators"]:
                    raise Conflict("Spectators are switched off for this room.")
                if p.seat is not None:
                    raise Conflict("Release that person's seat first.")
                p.status, p.role = "admitted", "spectator"
                room.note("admitted", now, who=p.id, name=p.name, role="spectator")
            else:
                raise BadRequest("'action' is seat, spectate, reject, release or remove.")
            self._changed(room)

    def _seat(self, room: Room, p: Participant, seat: Any, now: float) -> None:
        if type(seat) is not int or seat not in (0, 1):
            raise BadRequest("'seat' is 0 (Player 1) or 1 (Player 2).")
        if room.config["seats"][seat]["kind"] != "player":
            raise Conflict("That seat is played by the computer.")
        if p.seat == seat:
            return
        if room.stage != LOBBY and p.seat is not None:
            raise Conflict("Players cannot change sides during a match.")
        holder = room.seated(seat)
        if holder is not None:
            if room.stage != LOBBY and holder.connected:
                raise Conflict("That seat is taken by a connected player.")
            holder.seat, holder.ready = p.seat, False                # in the lobby two seated players simply swap
            if room.stage != LOBBY:                                  # a lost device: its session ends, so two browsers never share a seat
                self._vacate(room, holder, "replaced")
        p.seat, p.status, p.role, p.ready = seat, "admitted", "player", False
        room.note("seated", now, who=p.id, name=p.name, seat=seat)
        if room.live and p.connected:
            self._back(room, seat, now)

    def act(self, room_id: str, body: dict[str, Any]) -> None:
        """The host's other controls: start, pause, resume, forfeit (an absent player's seat), rematch."""
        with self.cond:
            room = self.get(room_id)
            now = self.clock()
            action = body.get("action")
            if action == "start":
                self._start(room, now)
            elif action == "pause":
                if not room.live:
                    raise Conflict("There is no match in progress to pause.")
                if room.paused is not None:
                    raise Conflict("The match is already paused.")
                self._pause(room, "host", now)
            elif action == "resume":
                if room.paused is None:
                    raise Conflict("The match is not paused.")
                empty = [s for s in room.person_seats() if room.seated(s) is None and not room.autopilot[s]]
                if empty:
                    raise Conflict(f"Player {empty[0] + 1}'s seat is empty.", hint="Give the seat to somebody, or end the match.")
                self._resume(room, now)
            elif action == "forfeit":
                seat = body.get("seat")
                if type(seat) is not int or seat not in room.person_seats():
                    raise BadRequest("'seat' is a player's seat.")
                holder = room.seated(seat)
                if not room.live or room.match is None:
                    raise Conflict("There is no match in progress.")
                if holder is not None and holder.connected:
                    raise Conflict("Only the seat of a player who is away can be declared forfeited.")
                self._forfeit(room, [seat], "abandoned", f"Player {seat + 1} left the match.", now)
            elif action == "rematch":
                if room.stage != COMPLETE:
                    raise Conflict("A rematch follows a finished match.")
                swap = _flag(body, "swap", False)
                room.to(LOBBY)
                room.match, room.paused, room.autopilot = None, None, [False, False]
                room.absent.clear()
                if swap:
                    room.config = {**room.config, "seats": list(reversed(room.config["seats"]))}
                for p in room.people.values():
                    p.ready, p.played, p.advice = False, 0, None
                    if swap and p.seat is not None:
                        p.seat = 1 - p.seat
                room.note("rematch", now, swap=swap)
            else:
                raise BadRequest("'action' is start, pause, resume, forfeit or rematch.")
            self._changed(room)

    def _start(self, room: Room, now: float) -> None:
        if room.stage != LOBBY:
            raise Conflict("The match has already started.")
        for s in room.person_seats():
            p = room.seated(s)
            if p is None:
                raise Conflict(f"Player {s + 1}'s seat is empty.")
            if not p.connected:
                raise Conflict(f"{p.name} is not connected.")
            if not p.ready:
                raise Conflict(f"{p.name} is not ready.")
        rules = self.app.match_rules(room.config["rules"])
        seats = [dict(seat) for seat in room.config["seats"]]
        for s in room.person_seats():
            seats[s]["name"] = room.seated(s).name                   # type: ignore[union-attr]
        m = Match(uuid.uuid4().hex[:12], hosted_mode([s["kind"] for s in seats]), rules, seats, self.app.settings.seed or secrets.randbelow(2**31))
        m.hosted = True
        m.begin_deployment()
        room.match, room.number, room.autopilot = m, room.number + 1, [False, False]
        room.notes.clear()
        for p in room.people.values():
            p.played, p.advice = 0, None
        room.to(DEPLOYMENT)
        room.note("started", now, number=room.number)
        self._clock_stage(room, now)
        self._schedule(room, now)

    # -------------------------------------------------------------------------------------------------------------- pausing
    def _clock_stage(self, room: Room, now: float) -> None:
        seconds = room.config["timers"][TIMED[room.stage]]
        room.deadline = now + seconds if seconds else None

    def _pause(self, room: Room, reason: str, now: float) -> None:
        if room.paused is not None:
            if reason == "vacant" and room.paused["reason"] != "host":
                room.paused["reason"] = reason
            return
        room.paused = {"reason": reason, "since": now, "left": None if room.deadline is None else max(5.0, room.deadline - now)}
        room.deadline = None
        room.note("paused", now, reason=reason)

    def _resume(self, room: Room, now: float) -> None:
        left = room.paused["left"] if room.paused else None
        reason = room.paused["reason"] if room.paused else None
        room.paused = None
        for s in list(room.absent):
            room.absent[s] = now                                     # whoever is still away gets the full grace period again
        room.note("resumed", now)
        if room.stage == PLAYBACK:
            room.playback_until = min(room.playback_until, now + 3) if room.playback_until else now
        elif room.stage in TIMED:
            if left is not None:
                room.deadline = now + left
            elif reason == "recovered":
                self._clock_stage(room, now)
        self._advance(room, now)

    def _back(self, room: Room, seat: int, now: float) -> None:
        """A seat's player is here (again)."""
        room.absent.pop(seat, None)
        if room.autopilot[seat]:
            room.autopilot[seat] = False
            room.jobs.pop(seat, None)
            room.note("autopilot", now, seat=seat, on=False)
        if room.paused is not None and room.paused["reason"] in ("disconnected", "recovered", "vacant") and not room.absent \
                and all(room.seated(s) is not None for s in room.person_seats()):
            self._resume(room, now)

    # -------------------------------------------------------------------------------------------------------------- the players' commands
    def _command(self, key: str | None, body: dict[str, Any], name: str, run: Callable[[Room, Participant, float], None]) -> dict[str, Any]:
        with self.cond:
            room, p = self.session(key)
            command = body.get("command")
            if not isinstance(command, str) or not COMMAND.match(command):
                raise BadRequest("Every command needs its own id.")
            done = p.commands.get(command)
            if done is not None:
                if done[0] != name:
                    raise Conflict("That command id was used for something else.")
                return {**done[1], "duplicate": True}
            now = self.clock()
            p.seen = now
            run(room, p, now)
            answer = {"accepted": name, "cursor": room.cursor, "duplicate": False}
            p.commands[command] = (name, answer)
            while len(p.commands) > COMMANDS_KEPT:
                p.commands.popitem(last=False)
            self._changed(room)
            return answer

    @staticmethod
    def _player(p: Participant) -> int:
        if p.status != "admitted" or p.seat is None:
            raise Forbidden("Only a seated player can do that.")
        return p.seat

    def _playing(self, room: Room, p: Participant, body: dict[str, Any], stage: str, *, turn: bool = True) -> tuple[Match, int]:
        """The match and the seat of this session, if the command is for exactly the match, stage and turn in progress."""
        seat = self._player(p)
        m = room.match
        if m is None or body.get("match") != m.id or room.stage != stage or (turn and body.get("turn") != m.turn):
            raise Stale("The match has moved on.", hint="Your screen will catch up in a moment.")
        if room.paused is not None:
            raise Paused("The match is paused.")
        return m, seat

    def ready(self, key: str | None, body: dict[str, Any]) -> dict[str, Any]:
        def run(room: Room, p: Participant, now: float) -> None:
            self._player(p)
            if room.stage != LOBBY:
                raise Stale("The match has already started.")
            p.ready = _flag(body, "ready", True)
            room.note("ready", now, seat=p.seat, ready=p.ready)
        return self._command(key, body, "ready", run)

    def deploy(self, key: str | None, body: dict[str, Any]) -> dict[str, Any]:
        def run(room: Room, p: Participant, now: float) -> None:
            m, seat = self._playing(room, p, body, DEPLOYMENT, turn=False)
            self.app.commit_deployment(m, seat, body)
            room.note("committed", now, seat=seat, stage=DEPLOYMENT)
            self._advance(room, now)
        return self._command(key, body, "deployment", run)

    def plan(self, key: str | None, body: dict[str, Any]) -> dict[str, Any]:
        def run(room: Room, p: Participant, now: float) -> None:
            m, seat = self._playing(room, p, body, PLANNING)
            try:
                m.submit_plan(seat, R.parse_plan(m.state, seat, body.get("plan")))
            except R.RuleError as exc:
                raise BadRequest(exc.message, details={"rule": exc.code}) from exc
            room.note("committed", now, seat=seat, stage=PLANNING)
            self._advance(room, now)
        return self._command(key, body, "plan", run)

    def choose(self, key: str | None, body: dict[str, Any]) -> dict[str, Any]:
        def run(room: Room, p: Participant, now: float) -> None:
            m, seat = self._playing(room, p, body, CHOICE)
            choice = body.get("choice")
            if not isinstance(choice, str):
                raise BadRequest("'choice' is 'continue' or 'stop'.")
            self._choice(room, m, seat, choice, now)
            self._advance(room, now)
        return self._command(key, body, "choice", run)

    def _choice(self, room: Room, m: Match, seat: int, choice: str, now: float) -> None:
        try:
            done = m.submit_choice(seat, choice)
        except R.RuleError as exc:
            raise BadRequest(exc.message, details={"rule": exc.code}) from exc
        room.note("committed", now, seat=seat, stage=CHOICE)
        if done is not None:
            self._resolved(room, done, now)

    def resign(self, key: str | None, body: dict[str, Any]) -> dict[str, Any]:
        def run(room: Room, p: Participant, now: float) -> None:
            seat = self._player(p)
            m = room.match
            if m is None or body.get("match") != m.id or not room.live or m.over:
                raise Stale("The match has moved on.")
            m.resign(seat)
            self._finish(room, now)
        return self._command(key, body, "resign", run)

    def played(self, key: str | None, body: dict[str, Any]) -> dict[str, Any]:
        """This client has shown the turns up to ``turns``. The next stage starts when every connected player has (or when the time for it is up)."""
        with self.cond:
            room, p = self.session(key)
            turns = body.get("turns")
            m = room.match
            if type(turns) is not int or m is None or body.get("match") != m.id or not 0 <= turns <= len(m.history):
                raise Stale("The match has moved on.")
            p.seen, p.played = self.clock(), max(p.played, turns)
            if self._advance(room, self.clock()):
                self._changed(room)
            return {"cursor": room.cursor}

    def leave(self, key: str | None) -> None:
        with self.cond:
            room, p = self.session(key)
            self._vacate(room, p, "left")
            self._changed(room)

    def advice(self, key: str | None, body: dict[str, Any]) -> dict[str, Any]:
        """What SLAI would play in this player's seat, from what this player may know. Only if the host allowed it; once per turn."""
        with self.cond:
            room, p = self.session(key)
            m, seat = self._playing(room, p, body, PLANNING)
            if not room.config["advice"]:
                raise Forbidden("The host has not allowed SLAI advice in this match.")
            if p.advice is not None and p.advice[0] == m.turn:
                return p.advice[1]
            if p.asking:
                raise Conflict("SLAI is already thinking about your turn.")
            p.asking = True
            view = m.observation(seat)
            view.plans = [None, None]
        try:
            out = self.thinker.submit(self.app.advice, view, seat).result(timeout=self.limits.ai_timeout_s)
        except FutureTimeout:
            raise DependencyMissing("SLAI did not answer in time. Plan this turn yourself, or ask again.") from None
        finally:
            with self.cond:
                p.asking = False
        with self.cond:
            if room.match is m and m.turn == view.turn:
                p.advice = (view.turn, out)
        return out

    # -------------------------------------------------------------------------------------------------------------- the course of a match
    def _advance(self, room: Room, now: float) -> bool:
        """Take every step that is due: reveal deployments, resolve a turn, end a playback, set computer seats thinking. True when something changed."""
        m = room.match
        if m is None or not room.live or room.paused is not None:
            return False
        before = room.cursor
        if room.stage == DEPLOYMENT and m.phase == PLANNING:
            room.to(PLANNING)
            room.note("deployed", now)
            self._clock_stage(room, now)
        elif room.stage == PLANNING and m.ready():
            record = m.resolve()
            if self._slai_seats(m):
                self.thinker.submit(self.app.hosted_observe, self._frozen(m), copy.deepcopy(record))
            self._resolved(room, record, now)
        elif room.stage == PLAYBACK and self._playback_over(room, m, now):
            room.to(COMPLETE if m.over else CHOICE if m.phase == CHOICE else PLANNING)
            room.note("over" if m.over else "turn", now, turn=m.turn)
            if not m.over:
                self._clock_stage(room, now)
        self._schedule(room, now)
        return room.cursor != before

    @staticmethod
    def _playback_over(room: Room, m: Match, now: float) -> bool:
        if now >= room.playback_until:
            return True
        watching = [p for p in (room.seated(s) for s in (0, 1)) if p is not None and p.connected]
        return bool(watching) and all(p.played >= len(m.history) for p in watching)

    def _resolved(self, room: Room, record: dict[str, Any], now: float) -> None:
        m = room.match
        assert m is not None
        room.to(RESOLVING)
        for side, note in sorted(room.notes.items()):
            m.decisions.append({"turn": record["turn"], "side": side, **note})
        room.notes.clear()
        room.to(PLAYBACK)
        room.playback_until = now + 6 + 2.6 * max(1, len(record["slots"]))
        for p in room.people.values():
            p.played = min(p.played, len(m.history) - 1)             # a turn that goes on after the secret choice is shown again from where it stopped
        room.note("resolved", now, turn=record["turn"])
        if m.over:
            self._after_match(room)

    def _finish(self, room: Room, now: float) -> None:
        """The match ended outside a turn (resignation or forfeit)."""
        room.to(COMPLETE)
        room.paused = None
        room.note("over", now, turn=room.match.turn if room.match else 0)
        self._after_match(room)

    def _forfeit(self, room: Room, seats: list[int], reason: str, detail: str, now: float) -> None:
        assert room.match is not None
        if room.match.over:                                          # the last turn is still being shown: the result stands
            return
        room.match.forfeit(seats, reason, detail)
        self._finish(room, now)

    def _frozen(self, m: Match) -> Match:
        """A private copy for the learning thread, so it never reads a match that is being changed."""
        frozen = Match(m.id, m.mode, m.rules, copy.deepcopy(m.seats), m.seed)
        frozen.state, frozen.phase, frozen.outcome, frozen.hosted = m.state.copy(), m.phase, m.outcome, True
        return frozen

    def _slai_seats(self, m: Match) -> bool:
        return self.app.brain is not None and "slai" in (m.kind(0), m.kind(1))

    def _after_match(self, room: Room, *, abandoned: bool = False) -> None:
        room.jobs.clear()
        if room.match is not None and self._slai_seats(room.match):
            self.thinker.submit(self.app.hosted_finish, self._frozen(room.match), abandoned)

    # -------------------------------------------------------------------------------------------------------------- computer seats
    def _controller(self, room: Room, seat: int) -> dict[str, Any] | None:
        kind = room.config["seats"][seat]
        if kind["kind"] != "player":
            return kind
        return {"kind": "npc", "level": "veteran"} if room.autopilot[seat] else None

    def _schedule(self, room: Room, now: float) -> None:
        m = room.match
        if m is None or room.stage not in TIMED or room.paused is not None:
            return
        for seat in (0, 1):
            controller = self._controller(room, seat)
            if controller is None or seat in room.jobs or room.committed(seat):
                continue
            job = room.jobs[seat] = Job(m.id, room.stage, m.turn, now)
            view = m.observation(seat)
            view.seats[seat] = dict(controller)
            job.future = self.thinker.submit(self._think, room.id, seat, job, view)

    def _think(self, room_id: str, seat: int, job: Job, view: Match) -> None:
        """Runs on the thinking thread, without the rooms' lock."""
        with self.cond:
            room = self.rooms.get(room_id)
            if room is None or room.jobs.get(seat) is not job:
                return                                               # cancelled while it waited its turn
            job.started = self.clock()
        try:
            decision, note, failure = *self.app.hosted_decision(view, seat), None
        except Exception as exc:                                     # noqa: BLE001 - any failure of the player falls back to the scripted one, and is reported
            decision, note, failure = None, None, type(exc).__name__
        with self.cond:
            room = self.rooms.get(room_id)
            if room is None or room.jobs.get(seat) is not job:
                return
            if failure is None:
                try:
                    self._hand_in(room, seat, decision, note)
                except (R.RuleError, AppError) as exc:               # the rules engine refused the computer's own decision
                    failure = type(exc).__name__
            if failure is not None:
                self._fall_back(room, seat, failure)
            self._changed(room)

    def _hand_in(self, room: Room, seat: int, decision: Any, note: dict[str, Any] | None) -> None:
        m, now = room.match, self.clock()
        assert m is not None
        room.jobs.pop(seat, None)
        if note is not None:
            room.notes[seat] = note
        if room.stage == CHOICE:
            self._choice(room, m, seat, decision, now)
        elif room.stage == DEPLOYMENT:
            m.submit_formation(seat, *decision)
            room.note("committed", now, seat=seat, stage=DEPLOYMENT)
        else:
            m.submit_plan(seat, decision)
            room.note("committed", now, seat=seat, stage=PLANNING)
        self._advance(room, now)

    def _scripted(self, room: Room, seat: int) -> Any:
        """What the scripted opponent does in this seat, from the seat's own point of view (milliseconds, no SLAI)."""
        assert room.match is not None
        view = room.match.observation(seat)
        view.seats[seat] = {"kind": "npc", "level": "veteran"}
        return self.app.hosted_decision(view, seat)[0]

    def _fall_back(self, room: Room, seat: int, why: str) -> None:
        room.note("fallback", self.clock(), seat=seat, why=why)
        self._hand_in(room, seat, self._scripted(room, seat), {"kind": "npc", "level": "veteran", "fallback": why})

    # -------------------------------------------------------------------------------------------------------------- time
    def _run(self) -> None:
        while not self._stop.wait(self.tick_s):
            with self.cond:
                for room in list(self.rooms.values()):
                    try:
                        self.tick(room)
                    except Exception:                                # noqa: BLE001 - one room's failure must not stop the clock of the others
                        import sys
                        import traceback
                        traceback.print_exc(file=sys.stderr)

    def tick(self, room: Room) -> None:
        """What time alone changes: presence, grace periods, deadlines, playback, slow computer seats, expiries. Called with the lock held."""
        now = self.clock()
        before = room.cursor
        for p in list(room.people.values()):
            if p.status == "rejected" or (p.status == "waiting" and not p.connected):
                if now - max(p.seen, p.joined) > (REJECTED_S if p.status == "rejected" else WAITING_S):
                    del room.people[p.id]
                    room.note("left", now, host_only=True, who=p.id, name=p.name, seat=None, how="gone")
                    continue
            if now >= p.expires:
                self._vacate(room, p, "expired")
                continue
            here = p.polls > 0 or now - p.seen <= PRESENCE_S
            if here != p.connected:
                p.connected = here
                room.note("connected" if here else "disconnected", now, host_only=p.seat is None, who=p.id, name=p.name, seat=p.seat)
                if p.seat is not None and room.live:
                    if here:
                        self._back(room, p.seat, now)
                    else:
                        room.absent[p.seat] = now
            elif here and p.seat in room.absent and room.live:       # after a recovery the seat is absent until its player shows up
                self._back(room, p.seat, now)
        if room.live and room.paused is None:
            self._grace(room, now)
        if room.live and room.paused is None and room.deadline is not None and now >= room.deadline and not room.overdue:
            self._timeout(room, now)
        for seat, job in list(room.jobs.items()):
            if now - job.started > self.limits.ai_timeout_s and room.jobs.get(seat) is job:
                if job.future is not None:
                    job.future.cancel()
                self._fall_back(room, seat, "timeout")
        if room.live:
            self._advance(room, now)
        if room.unsaved is not None and now >= room.retry_at:
            self._save(room)
        if now - room.active > self.limits.idle_hours * 3600 and not any(p.connected for p in room.people.values()):
            self.close_room(room.id)
            return
        if room.cursor != before:
            self._changed(room)

    def _grace(self, room: Room, now: float) -> None:
        if room.match is None or room.match.over:
            return
        gone = [s for s, since in room.absent.items() if now - since >= room.config["graceSeconds"] and not room.autopilot[s]]
        if not gone:
            return
        policy = room.config["onDisconnect"]
        if policy == "pause" or (policy == "forfeit" and len(gone) == 2):      # when everybody is gone the network is the likelier reason: nobody loses for that
            self._pause(room, "disconnected", now)
        elif policy == "forfeit":
            self._forfeit(room, gone, "abandoned", f"Player {gone[0] + 1} did not come back in time.", now)
        else:
            for s in gone:
                room.autopilot[s] = True
                room.note("autopilot", now, seat=s, on=True)

    def _timeout(self, room: Room, now: float) -> None:
        m = room.match
        assert m is not None
        late = [s for s in room.person_seats() if not room.committed(s) and not room.autopilot[s]]
        room.overdue = True
        if not late:
            return
        policy = room.config["onTimeout"]
        room.note("timeout", now, seats=late, policy=policy)
        if policy == "forfeit":
            names = " and ".join(f"Player {s + 1}" for s in late)
            self._forfeit(room, late, "timeout", f"{names} ran out of time.", now)
        elif policy == "assist":
            stage = room.stage
            for s in late:
                if room.stage != stage:
                    break
                if stage == DEPLOYMENT:
                    self._hand_in(room, s, (R.formation_tiles(m.rules, s, "classic", R.CLASSIC_ARMY), R.CLASSIC_ARMY), None)
                else:
                    self._hand_in(room, s, self._scripted(room, s), None)

    # -------------------------------------------------------------------------------------------------------------- what is sent
    def _seats(self, room: Room) -> list[dict[str, Any]]:
        out = []
        for s in (0, 1):
            p = room.seated(s)
            kind = room.config["seats"][s]
            computer = kind["kind"] != "player"
            out.append({**kind, "name": p.name if p else None, "taken": computer or p is not None, "ready": computer or bool(p and p.ready),
                        "connected": computer or bool(p and p.connected), "autopilot": room.autopilot[s], "committed": room.committed(s)})
        return out

    def _room_view(self, room: Room, now: float) -> dict[str, Any]:
        paused = room.paused
        return {"stage": room.stage, "number": room.number, "config": room.config, "seats": self._seats(room),
                "spectators": sum(1 for p in room.people.values() if p.status == "admitted" and p.seat is None),
                "paused": None if paused is None else {"reason": paused["reason"], "since": round(paused["since"] * 1000)},
                "deadline": None if room.deadline is None else round(room.deadline * 1000), "pin": room.pin, "pinExpires": round(room.pin_expires * 1000)}

    def _match_view(self, room: Room, viewer: int | None, turns: int) -> dict[str, Any] | None:
        m = room.match
        if m is None:
            return None
        start = turns if 0 <= turns <= len(m.history) else 0
        if start and m.history[start - 1]["choices"] is not None:
            start -= 1                                               # that turn went on after the secret choice, so what the client has of it may be incomplete
        view = m.table_view(viewer, history_from=start)
        view["history"] = [{k: v for k, v in rec.items() if k != "reads"} for rec in view["history"]]
        view["seats"] = [{**seat, "name": info["name"]} if info["name"] else dict(seat) for seat, info in zip(m.seats, self._seats(room))]
        view["log"] = [line for rec in view["history"] for line in describe_turn(rec, m.rules.size)]
        view["ownPlan"] = R.plan_view(m.rules, m.plans[viewer]) if viewer is not None and m.phase == PLANNING and m.plans[viewer] is not None else None
        return view

    def _wait(self, room: Room, after: int, wait: float, still: Callable[[], bool]) -> None:
        end = time.monotonic() + max(0.0, min(wait, SYNC_WAIT_MAX))
        while room.cursor <= after and still() and not self._stop.is_set():
            left = end - time.monotonic()
            if left <= 0:
                return
            self.cond.wait(left)

    def sync(self, key: str | None, after: int = 0, turns: int = 0, wait: float = 0.0, match: str = "") -> dict[str, Any]:
        """What changed for this person since ``after``; waits up to ``wait`` seconds for something to change. The answer is a consistent snapshot: the room, the match as this
        person may see it (with only the turns after ``turns``) and the events in order. ``resync`` says that the client's history does not fit and everything was sent."""
        with self.cond:
            room, p = self.session(key)
            fresh = after <= 0 or after > room.cursor
            p.polls += 1
            try:
                if not fresh:
                    self._wait(room, after, wait, lambda: room.stage != CLOSED and room.people.get(p.id) is p)
            finally:
                p.polls -= 1
                p.seen = self.clock()
            if room.stage == CLOSED:
                return {"schema": CONTRACT, "serverTime": round(self.clock() * 1000), "cursor": room.cursor, "you": None, "closed": True}
            self.session(key)                                        # removed or expired while it waited: refused like anybody else
            return self._snapshot(room, after, turns, match, fresh, p)

    def host_sync(self, room_id: str, after: int = 0, turns: int = 0, wait: float = 0.0, match: str = "") -> dict[str, Any]:
        """The same for the host's own screen: public state only (no deployment, plan or choice before it is revealed), plus the administration."""
        with self.cond:
            room = self.get(room_id)
            fresh = after <= 0 or after > room.cursor
            if not fresh:
                self._wait(room, after, wait, lambda: room.stage != CLOSED)
            if room.stage == CLOSED or self.rooms.get(room_id) is not room:
                return {"schema": CONTRACT, "serverTime": round(self.clock() * 1000), "cursor": room.cursor, "you": None, "closed": True}
            return self._snapshot(room, after, turns, match, fresh, None)

    def _snapshot(self, room: Room, after: int, turns: int, match: str, fresh: bool, p: Participant | None) -> dict[str, Any]:
        now = self.clock()
        out: dict[str, Any] = {"schema": CONTRACT, "serverTime": round(now * 1000), "cursor": room.cursor}
        if not fresh and room.cursor <= after:
            return {**out, "unchanged": True}
        if p is not None:
            out["you"] = {"id": p.id, "name": p.name, "role": p.role, "status": p.status, "seat": p.seat, "ready": p.ready}
            if p.status != "admitted":
                return out                                           # somebody who only knows the PIN learns nothing about the room
        same = room.match is not None and match == room.match.id
        lost = fresh or (bool(room.events) and room.events[0]["id"] > after + 1 and len(room.events) == EVENTS_KEPT)
        out["resync"] = lost or (room.match is not None and not same)
        out["room"] = self._room_view(room, now)
        out["match"] = self._match_view(room, p.seat if p is not None else None, 0 if out["resync"] else turns)
        out["events"] = [{k: v for k, v in e.items() if k != "host"} for e in room.events if e["id"] > after and (p is None or not e["host"])] if not fresh else []
        if p is None:
            out["admin"] = self._admin(room)
        return out

    def _admin(self, room: Room) -> dict[str, Any]:
        network = self.network.view() if self.network is not None else None
        far = network["internet"] if network else None
        if far and far["url"]:
            far["url"] += f"#i={room.invite}"                       # behind the '#': browsers do not send it to the relay, and it is in no server's log
            far["qr"] = qr.matrix(far["url"])
        return {"id": room.id, "admissionClosed": room.admission_closed, "unsaved": room.unsaved, "network": network,
                "qr": qr.matrix(network["url"]) if network and network["url"] else None,
                "absent": sorted(room.absent) if room.live else [],
                "thinking": sorted(room.jobs), "sentinel": self.sentinel.view(),
                "people": [{"id": p.id, "name": p.name, "role": p.role, "status": p.status, "seat": p.seat, "ready": p.ready, "connected": p.connected, "joined": round(p.joined * 1000),
                            "remote": p.remote, "warning": p.warning}
                           for p in room.people.values() if p.status != "rejected"]}

    def overview(self) -> dict[str, Any]:
        with self.cond:
            rooms = [{"id": r.id, "stage": r.stage, "size": r.config["rules"]["size"], "pin": r.pin, "names": [p.name for p in r.people.values() if p.seat is not None]}
                     for r in self.rooms.values()]
            return {"rooms": rooms, "recoverable": self.recoverable(), "roomsMax": self.limits.rooms_max, "network": self.network.view() if self.network is not None else None,
                    "defaults": room_config(self.app, {}), "policies": {"onTimeout": list(ON_TIMEOUT), "onDisconnect": list(ON_DISCONNECT)}}
