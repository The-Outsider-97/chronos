"""The Chronos application object, settings and start-up. The loopback server, token handshake, configuration, storage and SLAI lookup come from
``applications.tools``; the SLAI player comes from SLAI through ``bridge``, ``learner`` and ``knowledge``. What is specific to Chronos is the game
(``rules.py``, ``match.py``), its players (``npc.py``, ``brain.py``) and the operations offered on them (``routes.py``)."""
from __future__ import annotations

import argparse
import random
import secrets
import sys
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ..tools import slai
from ..tools.config import Field, load_section
from ..tools.desktop import announce_error
from ..tools.errors import AppError, BadRequest, Conflict, DependencyMissing, Forbidden, NotFound, StartupError
from ..tools.server import Identity, LocalServer, ServerOptions, add_server_arguments, listen, refuse_remote_host, serve
from ..tools.storage import Prefs, default_data_dir
from . import __version__
from . import model3d
from . import rules as R
from . import startup as ST
from .bridge import SlaiBridge
from .brain import BrainConfig, ModelBook, SlaiBrain
from .checkpoints import short_home
from .heur import STYLE_LABELS
from .knowledge import TacticStore, load_library
from .learner import ChronosLearner
from .match import DEPLOYMENT, CHOICE, MODE_LABELS, MODES, OVER, PLANNING, Match, describe_turn, seats_for
from .multiplayer import Hub, Limits
from .npc import LEVELS, Npc, public_levels
from .seeds import STREAM, decision_seed
from .preferences import DEFAULTS, PREF_SCHEMA, THINK_MS
from .store import Store
from .tuning import load_deployments, load_evaluation, load_matchups, load_promotion

SLUG, TITLE, DEFAULT_PORT = "chronos", "Chronos", 8772
HERE = Path(__file__).resolve().parent
FIELDS = {"port": Field(DEFAULT_PORT, 1024, 65535), "max_request_bytes": Field(1024 * 1024, 4096, 8 * 1024 * 1024), "games_kept": Field(40, 4, 400),
          "max_auto_turns": Field(60, 1, 400), "max_turns": Field(40, 4, 400), "moves_per_turn": Field(5, 3, 6), "win_points": Field(5, 1, 40), "backups_kept": Field(8, 1, 100),
          "tactical_delays": Field(False, kind=bool), "max_delays": Field(1, 0, 1), "npc_random_armies": Field(False, kind=bool),
          "seed": Field(0, 0, 2**31 - 1)}
SLAI_FIELDS = {"samples": Field(28, 4, 200), "per_style": Field(5, 1, 20), "lookahead_turns": Field(1, 1, 2), "balance": Field(1.0, -1.0, 1.0, float), "evaluation": Field("learned", kind=str),
               "deployment": Field("strongest", kind=str), "promotion_required": Field(True, kind=bool), "style_bonus": Field(0.07, 0.0, 1.0, float), "override_margin": Field(0.12, 0.0, 2.0, float),
               "learning_min_episodes": Field(4, 1, 100), "learning_max_episodes": Field(8, 1, 400), "governor": Field(True, kind=bool), "council": Field(True, kind=bool)}
MULTIPLAYER_FIELDS = {"port": Field(8790, 1024, 65535), "hostname": Field("", kind=str), "tls_certificate": Field("", kind=str), "tls_key": Field("", kind=str),
                      "allow_public": Field(False, kind=bool), "max_connections": Field(96, 8, 512), "tunnel_program": Field("", kind=str), "tunnel_sha256": Field("", kind=str), "rooms_max": Field(4, 1, 16), "pin_minutes": Field(30, 1, 1440),
                      "join_attempts": Field(8, 3, 60), "room_attempts": Field(40, 5, 1000), "session_hours": Field(12, 1, 72), "idle_hours": Field(12, 1, 168),
                      "ai_timeout_s": Field(20, 2, 120)}


@dataclass
class Settings:
    port: int
    max_request_bytes: int
    games_kept: int
    max_auto_turns: int
    max_turns: int
    moves_per_turn: int
    win_points: int
    backups_kept: int
    seed: int
    slai: dict[str, Any]
    data_dir: Path
    config_path: Path
    tactical_delays: bool = False
    max_delays: int = 1
    npc_random_armies: bool = False
    multiplayer: dict[str, Any] = field(default_factory=dict)
    note: str | None = None

    def checkpoint_home(self) -> Path | None:
        """Where checkpoints go if the path of the usual folder is too long for Windows."""
        return short_home(self.data_dir, default_data_dir(SLUG, TITLE))


def load_settings(config: str | None = None, data_dir: str | None = None, port: int | None = None) -> Settings:
    path = Path(config) if config else HERE / "configs" / "config.yaml"
    values, note = load_section(path, "app", FIELDS, label="Chronos configuration", overrides={"port": port})
    slai_values, _ = load_section(path, "slai", SLAI_FIELDS, label="Chronos SLAI configuration")
    multiplayer, _ = load_section(path, "multiplayer", MULTIPLAYER_FIELDS, label="Chronos multiplayer configuration")
    return Settings(slai=slai_values, multiplayer=multiplayer, data_dir=Path(data_dir) if data_dir else default_data_dir(SLUG, TITLE), config_path=path, note=note, **values)


def brain_config(values: dict[str, Any], *, think_ms: int, seed: int = 0) -> BrainConfig:
    """The SLAI player's settings from the ``slai`` section (a missing value means its default). ``training`` measures with the same function, so it measures this player."""
    v = {**{k: f.default for k, f in SLAI_FIELDS.items()}, **values}
    for name, allowed in (("evaluation", ("learned", "hand")), ("deployment", ("strongest", "estimated"))):
        if v[name] not in allowed:
            raise StartupError(f"Invalid Chronos SLAI configuration: {name} is {' or '.join(allowed)}.")
    return BrainConfig(think_ms=think_ms, samples=v["samples"], per_style=v["per_style"], style_bonus=v["style_bonus"], override_margin=v["override_margin"],
                       balance=None if v["balance"] < 0 else v["balance"], lookahead_turns=v["lookahead_turns"], policy_say=not v["promotion_required"],
                       weights=load_evaluation()[0] if v["evaluation"] == "learned" else None, deployments=load_deployments()[0] if v["deployment"] == "strongest" else {},
                       matchups=load_matchups(), council=bool(v["council"]),
                       governor=bool(v["governor"]) and not seed)             # a fixed seed asks for repeatable play: effort then never depends on timing


def rule_error(exc: R.RuleError) -> BadRequest:
    return BadRequest(exc.message, details={"rule": exc.code})


class ChronosApp:
    """What every request handler needs. One lock serialises every change of a game (and the SLAI player's thinking, which is brief)."""

    def __init__(self, settings: Settings, root: Path | None, *, bridge: SlaiBridge | None = None, start_agents: bool = True) -> None:
        self.settings, self.root = settings, root
        self.lock = threading.RLock()
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.store = Store(settings.data_dir)
        self.prefs = Prefs(settings.data_dir / "preferences.json", PREF_SCHEMA)
        p = {**DEFAULTS, **self.prefs.snapshot()}
        self.slai_ready = root is not None
        self.bridge = bridge or SlaiBridge()
        if bridge is None and start_agents and root is not None:
            self.bridge.start()
        self.learner = ChronosLearner("off", None)
        self.tactics: TacticStore | None = None
        self.brain: SlaiBrain | None = None
        if root is not None:
            seed = settings.seed or secrets.randbelow(2**31)
            self.learner = ChronosLearner(p["learning"], settings.data_dir / "learning", seed=seed, min_episodes=settings.slai["learning_min_episodes"],
                                          max_episodes=settings.slai["learning_max_episodes"], short_dir=settings.checkpoint_home())
            self.tactics = TacticStore(settings.data_dir / "knowledge.sqlite3", load_library(HERE / "data" / "tactics.json"))
            try:
                self.tactics.open()
            except Exception:                                                  # noqa: BLE001 - the brain falls back to reading the library, and says so
                pass
            cfg = brain_config(settings.slai, think_ms=THINK_MS[p["think"]], seed=settings.seed)
            self.brain = SlaiBrain(self.bridge, self.learner, self.tactics, ModelBook(self.store.load_model, self.store.save_model, self.store.quarantine_model), cfg, seed=seed)
            self.brain.set_promotion(load_promotion(settings.data_dir / "learning"))
        self.hub = Hub(self, Limits(**{k: v for k, v in settings.multiplayer.items() if k in Limits.__dataclass_fields__}))      # hosts nothing until the person opens a room
        self.matches: OrderedDict[str, Match] = OrderedDict()
        self.npcs: dict[tuple[str, int], Npc] = {}
        self.pending: dict[tuple[str, int], dict[str, Any]] = {}
        self.finished: set[str] = set()
        self.quarantined: list[dict[str, str]] = []                          # saved documents that failed validation and were moved aside (id, reason)
        self.current: str | None = self._restore_unfinished()
        notes = [f"Restored your unfinished game ({self.current})."] if self.current else []
        if self.quarantined:
            notes.append(f"{len(self.quarantined)} saved game(s) could not be restored and were moved aside, not deleted: "
                         + "; ".join(f"{q['id']}: {q['reason'][:90]}" for q in self.quarantined[:3]))
        self.restored = " ".join(notes) or None

    # ------------------------------------------------------------------------------------------------------------------ games
    def _remember(self, m: Match) -> None:
        self.matches[m.id] = m
        self.matches.move_to_end(m.id)
        while len(self.matches) > self.settings.games_kept:
            self.matches.popitem(last=False)

    def _restore_unfinished(self) -> str | None:
        """The newest unfinished game that can really be restored. A saved game that fails validation is quarantined (kept, with the reason) and the next one is tried."""
        skipped: list[str] = []
        for _ in range(50):
            candidate = self.store.latest_unfinished(tuple(skipped))
            if candidate is None:
                return None
            try:
                m = self.store.load_match(candidate)
            except R.RuleError as exc:
                if exc.code == "corrupt_save":
                    self._quarantine_match(candidate, exc.message)
                else:
                    skipped.append(candidate)
                continue
            if m is not None:
                self._remember(m)
                return candidate
            skipped.append(candidate)
        return None

    def _quarantine_match(self, match_id: str, reason: str) -> None:
        if self.store.quarantine_match(match_id, reason):
            self.quarantined.append({"id": match_id, "reason": reason})
        self.matches.pop(match_id, None)

    def get(self, match_id: str) -> Match:
        m = self.matches.get(match_id)
        if m is None:
            try:
                m = self.store.load_match(match_id)
            except R.RuleError as exc:
                if exc.code == "corrupt_save":
                    self._quarantine_match(match_id, exc.message)
                    exc = R.RuleError("corrupt_save", exc.message[:-1] + "; it was moved aside (not deleted) so it cannot be opened again by mistake.")
                raise rule_error(exc) from exc
            if m is None:
                raise NotFound("That game does not exist.", hint="Start a new game.")
            self._remember(m)
        return self.solo(m)

    @staticmethod
    def solo(m: Match) -> Match:
        """An unfinished multiplayer match is not a game of this computer: its secrets belong to the players, so only its room may show or change it."""
        if m.hosted and not m.over:
            raise Forbidden("That match is being played in a multiplayer room.", hint="Open Multiplayer to manage it.")
        return m

    def current_match(self) -> Match | None:
        if self.current is None:
            return None
        try:
            return self.get(self.current)
        except (NotFound, BadRequest, Forbidden):                                       # gone, or saved in a form that cannot be restored (quarantined by ``get``)
            self.current = None
            return None

    def match_rules(self, body: dict[str, Any]) -> R.Rules:
        """The rules a new match is played by: what ``body`` chooses, the configured defaults for the rest, validated by the rules engine (``RuleError``)."""
        cavalry = body.get("cavalry", False)
        if type(cavalry) is not bool:
            raise R.RuleError("cavalry", "The Cavalry option is true or false.")
        rules = R.Rules(size=body["size"], moves_per_turn=body.get("movesPerTurn", self.settings.moves_per_turn), win_points=body.get("winPoints", self.settings.win_points),
                        max_turns=body.get("maxTurns", self.settings.max_turns), tactical_delays=body.get("tacticalDelays", self.settings.tactical_delays),
                        max_delays=self.settings.max_delays, cavalry=cavalry)                  # a new match always fields the board's full capacity
        rules.validate_new_match()
        return rules

    def computer_deployment(self, m: Match, side: int) -> tuple[list[int], R.Army]:
        """The army and formation of a computer seat (from the match's seed and, for SLAI, what it has learned; never from the other side's deployment)."""
        if m.kind(side) == "slai" and self.brain is not None:
            foe = m.seats[1 - side]
            opponent = "player" if foe["kind"] == "player" else f"npc:{foe.get('level', 'veteran')}" if foe["kind"] == "npc" else "slai"
            army, key = self.brain.select_deployment(m.rules, side, opponent, m.seed, m.id)
        else:
            pick = random.Random(decision_seed(m.seed, "npc", 0, side, "formation"))
            key = pick.choice(R.FORMATION_NAMES[:-1])
            army = pick.choice(R.army_options(m.rules)) if self.settings.npc_random_armies else R.CLASSIC_ARMY     # the NPC plays six Scouts, no Cavalry, unless configured otherwise
        return R.formation_tiles(m.rules, side, key, army), army

    def new_match(self, body: dict[str, Any]) -> Match:
        p = {**DEFAULTS, **self.prefs.snapshot()}
        mode = body.get("mode", p["mode"])
        side = body.get("side", p["side"])
        level = body.get("npcLevel", p["npc_level"])
        size = body.get("size", p["size"])
        if isinstance(side, bool) or not isinstance(side, int) or isinstance(size, bool) or not isinstance(size, int):
            raise BadRequest("'side' and 'size' must be whole numbers.")
        try:
            seats = seats_for(mode, side, level)
            rules = self.match_rules({**{k: body[k] for k in ("movesPerTurn", "tacticalDelays", "cavalry") if k in body}, "size": size})
            if level not in LEVELS:
                raise R.RuleError("npc_level", f"NPC level is one of {', '.join(LEVELS)}.")
        except R.RuleError as exc:
            raise rule_error(exc) from exc
        if any(s["kind"] == "slai" for s in seats) and self.brain is None:
            raise DependencyMissing("The SLAI player is not available.", hint="Start Chronos from inside the SLAI folder (see --check).")
        with self.lock:
            if self.current:                                                  # the game being left is closed for learning, not counted
                old = self.matches.get(self.current)
                if old is not None and not old.over and self.brain is not None:
                    self.brain.abandon(old)
            seed = self.settings.seed or secrets.randbelow(2**31)
            m = Match(uuid.uuid4().hex[:12], mode, rules, seats, seed)
            m.begin_deployment()
            for s in (0, 1):
                if seats[s]["kind"] != "player":
                    m.submit_formation(s, *self.computer_deployment(m, s))
            self._remember(m)
            self.current = m.id
            self.store.save_match(m)
            return m

    def _npc(self, m: Match, side: int) -> Npc:
        """The NPC of a seat, rebuilt from the match when it is not in memory (after a restart): with the per-decision stream it continues exactly as before."""
        npc = self.npcs.get((m.id, side))
        if npc is None:
            npc = self.npcs[(m.id, side)] = Npc(m.seats[side].get("level", "veteran"), m.seed + side, stream=m.npc_stream)
        return npc

    def _ai_plan(self, m: Match, side: int) -> list[R.Move]:
        kind = m.kind(side)
        if kind == "npc":
            plan = self._npc(m, side).plan(m.state, side)
            self.pending[(m.id, side)] = {"kind": "npc", "level": m.seats[side].get("level")}
            return plan
        if kind == "slai" and self.brain is not None:
            if m.npc_stream == STREAM:                                            # the SLAI player's search is seeded by where in the game it is, not by how many decisions came before
                self.brain.rng.seed(decision_seed(m.seed, "slai", m.turn, side, "plan"))
            plan, explanation = self.brain.decide_plan(m, side)
            self.pending[(m.id, side)] = {"kind": "slai", "explanation": explanation}
            return plan
        raise Conflict("This seat is not played by the computer.")

    def _ai_choice(self, m: Match, side: int) -> str:
        if m.kind(side) == "slai" and self.brain is not None:
            return self.brain.decide_choice(m, side)[0]
        return self._npc(m, side).choose(m.state, side) if m.kind(side) == "npc" else R.CONTINUE

    def _resolve(self, m: Match) -> dict[str, Any]:
        record = m.resolve()
        for side in (0, 1):
            note = self.pending.pop((m.id, side), None)
            if note is not None:
                m.decisions.append({"turn": record["turn"], "side": side, **note})
        if self.brain is not None:
            self.brain.observe(m, record)
        return record

    def _after(self, m: Match) -> None:
        if m.over and m.id not in self.finished:
            self.finished.add(m.id)
            if self.brain is not None:
                learning = self.brain.finish(m)
                m.decisions.append({"turn": m.turn, "side": -1, "kind": "learning", "learning": learning})
        self.store.save_match(m)

    def advance(self, m: Match, *, turns: int = 1) -> list[dict[str, Any]]:
        """Play computer seats forward: choices first, then (once every person has planned) the computer plans and the turn resolves. At most ``turns`` turns, and
        never past a point that needs a person."""
        records: list[dict[str, Any]] = []
        with self.lock:
            while not m.over and len(records) < turns + 4:
                if m.phase == CHOICE:
                    waiting = False
                    for s in (0, 1):
                        if m.needs_choice(s):
                            if m.kind(s) == "player":
                                waiting = True
                            else:
                                done = m.submit_choice(s, self._ai_choice(m, s))
                                if done is not None:
                                    records.append(done)
                    if waiting or m.phase == CHOICE:
                        break
                    continue
                if m.phase != PLANNING:
                    break
                if any(m.kind(s) == "player" and m.plans[s] is None for s in (0, 1)):
                    break
                if len(records) >= turns:
                    break
                for s in (0, 1):
                    if m.plans[s] is None:
                        m.submit_plan(s, self._ai_plan(m, s))
                records.append(self._resolve(m))
            self._after(m)
        return records

    def human_plan(self, m: Match, side: int, raw: Any) -> list[dict[str, Any]]:
        with self.lock:
            if m.kind(side) != "player":
                raise Conflict("That seat is not played by a person.")
            try:
                plan = R.parse_plan(m.state, side, raw)
                m.submit_plan(side, plan)
            except R.RuleError as exc:
                raise rule_error(exc) from exc
            return self.advance(m)

    def human_deployment(self, m: Match, side: int, body: dict[str, Any]) -> None:
        self.commit_deployment(m, side, body)
        self.store.save_match(m)

    @staticmethod
    def commit_deployment(m: Match, side: int, body: dict[str, Any]) -> None:
        if m.kind(side) != "player":
            raise Conflict("That seat is not played by a person.")
        if body.get("confirmed") is not True:
            raise BadRequest("Explicitly confirm your final formation before deployment.")
        try:
            key = body.get("formation", "custom")
            army = R.validate_army(m.rules, (body.get("scouts", R.CLASSIC_SCOUTS), body.get("cavalry", 0)))
            tiles = R.parse_formation(m.rules, side, body.get("pieces")) if key == "custom" else R.formation_tiles(m.rules, side, key, army)
            m.submit_formation(side, tiles, army)
        except R.RuleError as exc:
            raise rule_error(exc) from exc

    def human_choice(self, m: Match, side: int, choice: str) -> list[dict[str, Any]]:
        with self.lock:
            if m.kind(side) != "player":
                raise Conflict("That seat is not played by a person.")
            try:
                done = m.submit_choice(side, choice)
            except R.RuleError as exc:
                raise rule_error(exc) from exc
            records = [done] if done is not None else []
            return records + self.advance(m)

    def resign(self, m: Match, side: int) -> dict[str, Any]:
        with self.lock:
            try:
                record = m.resign(side)
            except R.RuleError as exc:
                raise rule_error(exc) from exc
            self._after(m)
            return record

    def advice(self, m: Match, side: int) -> dict[str, Any]:
        """The SLAI player's view of the position for a person's seat. It reads only the public board, never trains and never opens a learning episode."""
        if self.brain is None:
            raise DependencyMissing("The SLAI player is not available.", hint="Start Chronos from inside the SLAI folder (see --check).")
        with self.lock:
            if m.phase != PLANNING or m.kind(side) != "player":
                raise Conflict("Advice is for a person's seat while a turn is being planned.")
            rng_state = self.brain.rng.getstate()
            try:
                plan, explanation = self.brain.decide_plan(m, side, advice=True)
            finally:
                self.brain.rng.setstate(rng_state)
            return {"plan": R.plan_view(m.rules, plan), "explanation": explanation}

    def remove(self, match_id: str) -> None:
        with self.lock:
            if self.store.in_room(match_id):
                raise Forbidden("That match is being played in a multiplayer room.", hint="End it from the room.")
            self.matches.pop(match_id, None)
            if not self.store.delete_match(match_id):
                raise NotFound("That game does not exist.")
            if self.current == match_id:
                self.current = None

    # ------------------------------------------------------------------------------------------------------------------ computer seats of multiplayer rooms
    def hosted_decision(self, view: Match, side: int) -> tuple[Any, dict[str, Any] | None]:
        """What the computer in ``side`` of a multiplayer match does now, and the note that explains it. ``view`` is ``Match.observation(side)``, so nothing hidden can be
        used. A scripted seat needs no shared state; only SLAI's thinking takes the application lock."""
        if view.kind(side) == "npc":
            level = view.seats[side].get("level", "veteran")
            npc = Npc(level, view.seed + side, stream=view.npc_stream)
            if view.phase == DEPLOYMENT:
                return self.computer_deployment(view, side), None
            if view.phase == CHOICE:
                return npc.choose(view.state, side), None
            return npc.plan(view.state, side), {"kind": "npc", "level": level}
        with self.lock:
            if view.phase == DEPLOYMENT:
                return self.computer_deployment(view, side), None
            if view.phase == CHOICE:
                return self._ai_choice(view, side), None
            plan = self._ai_plan(view, side)
            return plan, self.pending.pop((view.id, side), None)

    def hosted_observe(self, m: Match, record: dict[str, Any]) -> None:
        """Let the SLAI player learn from a resolved (so public) turn of a multiplayer match."""
        with self.lock:
            if self.brain is not None:
                self.brain.observe(m, record)

    def hosted_finish(self, m: Match, abandoned: bool) -> None:
        with self.lock:
            if self.brain is not None:
                if abandoned:
                    self.brain.abandon(m)
                else:
                    self.brain.finish(m)

    # ------------------------------------------------------------------------------------------------------------------ views
    def view(self, m: Match, viewer: int | None = None, history_from: int = 0) -> dict[str, Any]:
        v = m.view(viewer, history_from=history_from)
        v["decisions"] = [d for d in m.decisions if d.get("turn", 0) >= (m.history[history_from]["turn"] if history_from < len(m.history) else 10**9) or d.get("kind") == "learning"]
        v["log"] = [line for rec in m.history[history_from:] for line in describe_turn(rec, m.rules.size)]
        v["current"] = self.current == m.id
        return v

    def apply_prefs(self) -> None:
        p = {**DEFAULTS, **self.prefs.snapshot()}
        if self.brain is not None:
            self.brain.config.think_ms = THINK_MS[p["think"]]
            if p["learning"] != self.learner.mode:
                self.learner.set_mode(p["learning"])

    @staticmethod
    def formation_options(rules: R.Rules, side: int) -> dict[str, Any]:
        """Every army and predefined formation ``side`` may choose under ``rules`` (public knowledge; what a person chose is not in it)."""
        return {"armies": [{"scouts": s, "cavalry": c, "wardens": rules.capacity - 1 - s - c, "label": R.army_label(rules.capacity, (s, c)),
                            "kinds": [R.KIND_NAMES[k] for k in R.army_kinds(rules.capacity, s, c)],
                            "predefined": [{"key": key, "label": label, "pieces": R.formation_view(rules, side, R.formation_tiles(rules, side, key, (s, c)))}
                                           for key, label in zip(R.FORMATION_NAMES[:-1], R.FORMATION_LABELS[:-1])]} for s, c in R.army_options(rules)],
                "zone": list(R.deployment_zone(rules, side)), "capacity": rules.capacity, "rows": rules.rows, "cavalry": rules.cavalry}

    def public_boot(self) -> dict[str, Any]:
        """What any client needs to draw the game: no preferences, paths, agents or saved games (a multiplayer device gets exactly this)."""
        return {"app": {"name": TITLE, "version": __version__}, "npcLevels": public_levels(), "sizes": list(R.SIZES), "styles": [{"key": k, "label": v} for k, v in STYLE_LABELS.items()],
                "boards": [{"size": n, "capacity": R.army_capacity(n), "rows": R.deployment_rows(n), "cavalry": n in R.CAVALRY_SIZES} for n in R.SIZES],
                "rules": {"version": R.RULES_VERSION, "movesPerTurn": self.settings.moves_per_turn, "winPoints": self.settings.win_points, "maxTurns": self.settings.max_turns,
                          "values": list(R.VALUE), "scoreValues": list(R.SCORE_VALUE),
                          "movementLimits": list(R.MATCH_MOVE_LIMITS), "tacticalDelays": self.settings.tactical_delays, "maxDelays": self.settings.max_delays,
                          "formations": [{"key": key, "label": label} for key, label in zip(R.FORMATION_NAMES, R.FORMATION_LABELS)],
                          "kinds": list(R.KIND_NAMES), "armyLimits": {"scoutsMin": R.ARMY_SCOUTS[0], "scoutsMax": R.ARMY_SCOUTS[-1], "cavalryMax": R.CAVALRY_MAX},
                          "classicScouts": R.CLASSIC_SCOUTS, "classicArmy": list(R.CLASSIC_ARMY), "npcRandomArmies": self.settings.npc_random_armies},
                "models": {"styles": model3d.styles(), "available": model3d.available()}}

    def bootstrap(self) -> dict[str, Any]:
        p = {**DEFAULTS, **self.prefs.snapshot()}
        cur = self.current_match()
        return {**self.public_boot(), "app": {"name": TITLE, "version": __version__, "slai": slai.status(self.root)}, "prefs": p, "recovered": self.prefs.recovered, "restored": self.restored,
                "modes": [{"key": k, "label": MODE_LABELS[k]} for k in MODES],
                "slai": {"available": self.brain is not None, "learning": self.learner.status(), "agents": self.bridge.status() if self.brain is not None else None},
                "current": None if cur is None else cur.summary(), "storage": {"dataDir": str(self.settings.data_dir)}, "limits": {"maxAutoTurns": self.settings.max_auto_turns}}

    def close(self) -> None:
        self.hub.close()
        try:
            if self.brain is not None and self.learner.active():
                for m in list(self.matches.values()):
                    if not m.over:
                        self.brain.abandon(m)
                self.learner.flush()
            self.bridge.close()
        finally:
            self.learner.close()
            self.store.close()


def build_server(settings: Settings, token: str, *, root: Path | None, client_dir: Path | None = None, host: str = "127.0.0.1", port_fallback: bool = False,
                 bridge: SlaiBridge | None = None, start_agents: bool = True, addresses: Any = None, guard: bool | None = None) -> tuple[LocalServer, ChronosApp]:
    """The server and the application. ``bridge`` and ``addresses`` (this computer's network addresses) are seams for tests; the application itself always uses the real ones.
    ``guard``: whether SLAI watches hosted matches (as long as agents are started, unless said otherwise)."""
    from .lan import Network, NetworkSettings
    from .routes import router
    from .sentinel import Sentinel

    app = ChronosApp(settings, root, bridge=bridge, start_agents=start_agents)
    options = ServerOptions(token=token, client_dir=client_dir or HERE / "dist", host=host, port=settings.port, tools_web_dir=slai.applications_dir() / "tools" / "web",
                            asset_dirs=(HERE / "assets", slai.shared_assets_dir()), max_body_bytes=settings.max_request_bytes)
    app.hub.network = Network(app, options.client_dir, slai.applications_dir() / "tools" / "web", options.asset_dirs,
                              NetworkSettings(**{k: v for k, v in settings.multiplayer.items() if k in NetworkSettings.__dataclass_fields__}), addresses=addresses, folder=settings.data_dir)
    app.hub.sentinel = Sentinel(enabled=root is not None and (start_agents if guard is None else guard))
    app.hub.sentinel.changed = app.hub.network_changed
    try:
        server = listen(lambda port: LocalServer(app, Identity(SLUG, TITLE), router, replace(options, port=settings.port if port is None else port)), settings.port, fallback=port_fallback)
    except OSError:
        app.close()
        raise
    return server, app


def _fail(message: str, code: int, args: argparse.Namespace) -> int:
    print(message, file=sys.stderr)
    if args.ready_line:
        announce_error(SLUG, message)
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m applications.chronos", description=f"{TITLE}: the simultaneous-move strategy game, on SLAI.")
    add_server_arguments(parser, title=TITLE, default_port=DEFAULT_PORT)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="report whether this installation can run Chronos (Python, packages, SLAI services, agents, web client) and exit; 0 when it can")
    modes.add_argument("--build", action="store_true", help="build the web client (npm run build) and exit")
    modes.add_argument("--dev", action="store_true", help="development start: rebuild the web client first when it is missing or older than its sources")
    args = parser.parse_args(argv)
    if refuse_remote_host(args.host, TITLE, "your games"):
        return 2
    root = slai.activate(slai.find_slai_root(args.slai_root))
    client_dir = Path(args.client_dir) if args.client_dir else HERE / "dist"
    try:
        if args.check:
            try:
                checked = load_settings(args.config, args.data_dir, args.port)
                check_dir: Path | None = checked.data_dir
                check_home = checked.checkpoint_home()
            except (ValueError, OSError):
                check_dir = check_home = None                                                   # an unreadable configuration is its own problem; the other checks still run
            findings = ST.check_environment(root, client_dir, data_dir=check_dir, short_dir=check_home)
            print(f"{TITLE} {__version__} on this installation:\n{ST.render(findings)}")
            return 1 if ST.blocking(findings) else 0
        if args.build or (args.dev and ST.check_client(HERE, client_dir).status != "ok"):
            print(f"Building the web client in {HERE} ...", flush=True)
            ST.build_client(HERE)
            print("Built.", flush=True)
            if args.build:
                return 0
        problems = ST.blocking(ST.check_environment(root, client_dir))
        if problems:
            raise StartupError("; ".join(f"{p.name}: {p.detail}" for p in problems), hint=" ".join(p.fix for p in problems if p.fix) or None,
                               details={"check": "python -m applications.chronos --check"})
        settings = load_settings(args.config, args.data_dir, args.port)
        token = args.token or secrets.token_urlsafe(32)
        print("Starting the SLAI agents ...", flush=True)
        server, app = build_server(settings, token, root=root, client_dir=client_dir, host=args.host, port_fallback=args.port_fallback)
    except ValueError as exc:
        return _fail(str(exc), 2, args)
    except AppError as exc:
        return _fail(f"{exc.message} {exc.hint or ''}".strip(), 1, args)
    except OSError as exc:
        return _fail(f"{TITLE} could not start: {exc.strerror or exc}. Is another copy already running? Try --port.", 1, args)
    notes = [n for n in (settings.note, app.restored, app.prefs.recovered) if n]
    stale = ST.check_client(HERE, client_dir)
    if stale.status == "warn":
        notes.append(f"{stale.detail}. {stale.fix}")
    down = [f"{k}: {v['error']}" for k, v in app.bridge.status()["agents"].items() if v["state"] == "unavailable"]
    if down:
        notes.append("SLAI agents that did not load (their stages use the fallback and say so): " + "; ".join(x[:110] for x in down))
    details = [("Data", str(settings.data_dir)), ("SLAI", str(root) if root else "not found"), ("Config", str(settings.config_path)),
               ("Learning", app.learner.mode + ("" if app.learner.active() or app.learner.mode == "off" else f" (unavailable: {app.learner.error})"))]
    return serve(server, title=TITLE, version=__version__, url=f"http://127.0.0.1:{server.port}/?token={token}", details=details, notes=notes, open_browser=not args.no_browser,
                 on_close=app.close, slug=SLUG, token=token, ready_line=args.ready_line, exit_with_parent=args.exit_on_stdin_close)
