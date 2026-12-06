"""Saving Chronos: games (so one survives a restart and can be replayed), what the SLAI player has learned about each kind of opponent, and the scoreboard.

Everything goes through the shared :class:`~applications.tools.database.Database` (WAL, migrations, online backups). A game is saved as one document after every
change; the columns beside it are only what lists and the scoreboard need.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from ..tools.database import Database, Migration
from .match import Match
from .rules import RULES_VERSION

MIGRATIONS = (
    Migration(1, "games and opponent models", (
        "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
        "CREATE TABLE matches (id TEXT PRIMARY KEY, mode TEXT NOT NULL, seat0 TEXT NOT NULL, seat1 TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL, "
        "phase TEXT NOT NULL, winner INTEGER, reason TEXT, turns INTEGER NOT NULL, size INTEGER NOT NULL, points0 INTEGER NOT NULL, points1 INTEGER NOT NULL, doc TEXT NOT NULL)",
        "CREATE INDEX matches_updated ON matches (updated DESC)",
        "CREATE TABLE opponents (key TEXT PRIMARY KEY, doc TEXT NOT NULL, updated REAL NOT NULL)",
    )),
)


def seat_key(seat: dict[str, Any]) -> str:
    return f"npc:{seat.get('level', 'veteran')}" if seat["kind"] == "npc" else str(seat["kind"])


class Store:
    def __init__(self, data_dir: Path) -> None:
        self.db = Database(data_dir / "chronos.sqlite3", MIGRATIONS, backups_dir=data_dir / "backups")

    # ------------------------------------------------------------------------------------------------------------------ games
    def save_match(self, m: Match) -> None:
        o = m.outcome
        p = m.state.core_points()
        self.db.execute("INSERT OR REPLACE INTO matches (id, mode, seat0, seat1, created, updated, phase, winner, reason, turns, size, points0, points1, doc) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (m.id, m.mode, seat_key(m.seats[0]), seat_key(m.seats[1]), m.created, time.time(), m.phase, None if o is None else o.winner, None if o is None else o.reason,
                         len(m.history), m.rules.size, p[0], p[1], json.dumps(m.to_json(), separators=(",", ":"))))

    def load_match(self, match_id: str) -> Match | None:
        row = self.db.row("SELECT doc FROM matches WHERE id = ?", (match_id,))
        return None if row is None else Match.from_json(json.loads(row["doc"]))

    def delete_match(self, match_id: str) -> bool:
        cur = self.db.execute("DELETE FROM matches WHERE id = ?", (match_id,))
        return cur.rowcount > 0

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.db.rows("SELECT id, mode, seat0, seat1, created, updated, phase, winner, reason, turns, size, points0, points1 FROM matches ORDER BY updated DESC LIMIT ?", (limit,))
        return [{"id": r["id"], "mode": r["mode"], "seats": [r["seat0"], r["seat1"]], "created": r["created"], "updated": r["updated"], "phase": r["phase"], "winner": r["winner"],
                 "reason": r["reason"], "turns": r["turns"], "size": r["size"], "points": [r["points0"], r["points1"]]} for r in rows]

    def latest_unfinished(self) -> str | None:
        row = self.db.row("SELECT id FROM matches WHERE phase != 'over' AND json_extract(doc, '$.rulesVersion') = ? ORDER BY updated DESC LIMIT 1", (RULES_VERSION,))
        return None if row is None else str(row["id"])

    def scoreboard(self) -> dict[str, Any]:
        """Finished games grouped by who played whom: wins for each seat's kind, draws, and the average length."""
        rows = self.db.rows("SELECT mode, seat0, seat1, winner, reason, turns FROM matches WHERE phase = 'over'")
        groups: dict[str, dict[str, Any]] = {}
        for r in rows:
            a, b = sorted((r["seat0"], r["seat1"]))
            g = groups.setdefault(f"{a} v {b}", {"matchup": f"{a} v {b}", "a": a, "b": b, "games": 0, "winsA": 0, "winsB": 0, "draws": 0, "turns": 0, "reasons": {}})
            g["games"] += 1
            g["turns"] += r["turns"]
            if r["winner"] is None:
                g["draws"] += 1
            else:
                kind = r["seat0"] if r["winner"] == 0 else r["seat1"]
                g["winsA" if kind == a else "winsB"] += 1                  # two seats of the same kind: the win counts for "A"
            g["reasons"][r["reason"] or "?"] = g["reasons"].get(r["reason"] or "?", 0) + 1
        out = []
        for g in groups.values():
            g["avgTurns"] = round(g["turns"] / g["games"], 1)
            del g["turns"]
            out.append(g)
        out.sort(key=lambda g: -g["games"])
        return {"games": len(rows), "groups": out}

    # ------------------------------------------------------------------------------------------------------------------ opponent models
    def load_model(self, key: str) -> dict[str, Any] | None:
        row = self.db.row("SELECT doc FROM opponents WHERE key = ?", (key,))
        return None if row is None else json.loads(row["doc"])

    def save_model(self, key: str, doc: dict[str, Any]) -> None:
        self.db.execute("INSERT OR REPLACE INTO opponents (key, doc, updated) VALUES (?, ?, ?)", (key, json.dumps(doc, separators=(",", ":")), time.time()))

    def models(self) -> dict[str, dict[str, Any]]:
        return {r["key"]: json.loads(r["doc"]) for r in self.db.rows("SELECT key, doc FROM opponents")}

    def reset_models(self) -> None:
        self.db.execute("DELETE FROM opponents")

    def backup(self, label: str = "manual") -> Path:
        return self.db.backup(label)

    def close(self) -> None:
        self.db.close()
