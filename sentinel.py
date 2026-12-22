"""SLAI's safety services watching the door of a hosted match: the extra layer on top of the fixed rules in ``lan.py`` and ``multiplayer.py``.

Two real SLAI modules are used, loaded through the shared ``AgentHub``; nothing of them is copied here:

* ``CyberSafetyModule.analyze_input`` (attack signatures and SLAI's HTTP risk model) judges requests the server has already *refused* and the names people choose.
* ``AdaptiveSecurity.monitor_traffic`` (binary and oversized payloads) judges the same refused requests.

What follows from a verdict:

* A device from afar whose refused requests keep looking like attacks is **shut out** for a while. Risk adds up per device and fades with time, so one odd request never does it.
* A strange name is **marked for the host**, who decides anyway.

The layer can only make things stricter. Every fixed protection works without it, a person who has a seat is never shut out by it, and when SLAI cannot be loaded or fails,
the host is told so. It works beside the game, not in its way: a verdict takes SLAI a third of a second or more, so requests never wait for one; a small queue is worked off
by one thread that rests longer than it works, and what does not fit is counted. Plans, deployments and choices are never given to it, only the *address* of refused requests.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque
from typing import Any, Callable

from ..tools.agents import AgentHub, AgentSpec

SPECS = (AgentSpec("cyber", "SLAI Cyber Safety", "safety.cyber_safety", "CyberSafetyModule", "Judges refused requests and names in hosted matches"),
         AgentSpec("adaptive", "SLAI Adaptive Security", "safety.adaptive_security", "AdaptiveSecurity", "Finds binary and oversized payloads in refused requests"))
QUEUE_MAX = 64
TEXT_MAX = 512
SHUT_OUT_AT, HALF_LIFE_S, SHUT_OUT_S = 1.5, 300.0, 900.0              # about three clear probes within minutes; then a quarter of an hour outside
PEERS_MAX, CACHE_MAX = 512, 256
REST = 2.0                                                            # after a verdict the thread rests this many times as long as the verdict took (at most 3 s)
FAILURES_MAX = 3
HARMLESS = ("/favicon.ico", "/robots.txt", "/apple-touch-icon", "/.well-known/")      # browsers ask for these by themselves


def private_memory(hub: AgentHub) -> Any:
    """SLAI's evidence store, for this use alone and in memory only (its checkpoints would be written into the SLAI source folder)."""
    memory = hub._importer("src.agents.safety.secure_memory").SecureMemory(namespace="chronos")      # noqa: SLF001 - the hub's own way to import from SLAI
    memory.memory_config["checkpoint_freq"] = 0
    return memory


class Sentinel:
    def __init__(self, hub: AgentHub | None = None, *, enabled: bool = True, clock: Callable[[], float] = time.monotonic, rest: float = REST) -> None:
        self.hub = hub or AgentHub(SPECS)
        self.clock, self.rest = clock, rest
        self.state = "idle" if enabled else "off"                     # idle -> loading -> ready | unavailable
        self.reason: str | None = None if enabled else "It is switched off."
        self.cond = threading.Condition()
        self.queue: deque[tuple[str, str, str, Callable[[dict[str, Any]], None] | None]] = deque()
        self.risks: dict[str, tuple[float, float]] = {}
        self.outside: dict[str, float] = {}
        self.cache: "OrderedDict[tuple[str, str], dict[str, Any]]" = OrderedDict()
        self.checked = self.flagged = self.dropped = self.shut_out = self.failures = 0
        self.changed: Callable[[], None] = lambda: None
        self.thread: threading.Thread | None = None
        self.stopping = False
        if enabled:
            for key in ("cyber", "adaptive"):
                self.hub.register_factory(key, self._build(key))

    def _build(self, key: str) -> Callable[[Any], Any]:
        cls = self.hub.specs[key].cls
        return lambda module: getattr(module, cls)(memory=private_memory(self.hub))

    # -------------------------------------------------------------------------------------------------------------- life
    def start(self) -> None:
        """Load SLAI's modules in the background (some seconds). Safe to call again; a failed load is tried again."""
        with self.cond:
            if self.state in ("off", "loading", "ready") or self.stopping:
                return
            self.state, self.reason, self.failures = "loading", None, 0
            self.thread = threading.Thread(target=self._run, name="chronos-sentinel", daemon=True)
            self.thread.start()

    def close(self) -> None:
        with self.cond:
            self.stopping = True
            self.queue.clear()
            self.cond.notify_all()

    # -------------------------------------------------------------------------------------------------------------- what the servers report
    def name(self, text: str, flag: Callable[[dict[str, Any]], None]) -> None:
        """Judge a name somebody chose. ``flag`` is called, later and only when it looks like an attack, with ``{"why": [...]}``."""
        self._put(("name", "", text[:TEXT_MAX], flag))

    def refused(self, peer: str, method: str, target: str) -> None:
        """A request the server refused because there is no such thing here or it makes no sense."""
        if not target.startswith(HARMLESS):
            self._put(("request", peer, f"{method[:10]} {target[:TEXT_MAX]}", None))

    def _put(self, item: tuple[str, str, str, Callable[[dict[str, Any]], None] | None]) -> None:
        with self.cond:
            if self.state not in ("loading", "ready"):
                return
            if len(self.queue) >= QUEUE_MAX:
                self.dropped += 1
                return
            self.queue.append(item)
            self.cond.notify_all()

    def barred(self, peer: str) -> bool:
        with self.cond:
            until = self.outside.get(peer)
            if until is not None and until <= self.clock():
                del self.outside[peer]
                until = None
            return until is not None

    def view(self) -> dict[str, Any]:
        with self.cond:
            now = self.clock()
            return {"state": self.state, "reason": self.reason, "checked": self.checked, "flagged": self.flagged, "shutOut": self.shut_out, "outside": sum(1 for t in self.outside.values() if t > now),
                    "dropped": self.dropped}

    # -------------------------------------------------------------------------------------------------------------- the thread
    def _run(self) -> None:
        cyber, adaptive = self.hub.load("cyber"), self.hub.load("adaptive")
        with self.cond:
            if cyber is None or adaptive is None:
                self.state, self.reason = "unavailable", self.hub.reason("cyber") or self.hub.reason("adaptive")
                self.queue.clear()
                for key in ("cyber", "adaptive"):
                    self.hub.reset(key)
            else:
                self.state = "ready"
        self.changed()
        while self.state == "ready":
            with self.cond:
                while not self.queue and not self.stopping:
                    self.cond.wait()
                if self.stopping:
                    return
                kind, peer, text, flag = self.queue.popleft()
            began = time.monotonic()
            try:
                known = (kind, text) in self.cache
                verdict = self._judge(cyber, adaptive, kind, text)
                self.failures = 0
            except Exception as exc:                                  # noqa: BLE001 - whatever SLAI raises: this layer goes, the fixed protections stay, and the host is told
                self.failures += 1
                if self.failures >= FAILURES_MAX:
                    with self.cond:
                        self.state, self.reason = "unavailable", f"{type(exc).__name__}: it failed {FAILURES_MAX} times in a row"
                        self.queue.clear()
                    self.changed()
                continue
            if self._act(kind, peer, verdict, flag):
                self.changed()
            if not known:
                with self.cond:
                    if not self.stopping:
                        self.cond.wait_for(lambda: self.stopping, timeout=min(3.0, self.rest * (time.monotonic() - began)))

    def _judge(self, cyber: Any, adaptive: Any, kind: str, text: str) -> dict[str, Any]:
        key = (kind, text)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        found = cyber.analyze_input(text, "api_request")
        names = sorted({str(f["name"]) for f in found["findings"]})
        verdict = {"risk": float(found["risk_score"]), "decision": str(found["decision"]), "why": names}
        if kind == "request" and adaptive.monitor_traffic({"source_ip": "refused-request", "payload": text})["anomalous"]:
            verdict = {"risk": max(verdict["risk"], 0.75), "decision": verdict["decision"], "why": [*names, "Binary or oversized payload"]}
        self.cache[key] = verdict
        while len(self.cache) > CACHE_MAX:
            self.cache.popitem(last=False)
        return verdict

    def _act(self, kind: str, peer: str, verdict: dict[str, Any], flag: Callable[[dict[str, Any]], None] | None) -> bool:
        """Draw the consequence of a verdict. True when the host's screen has something new."""
        if kind == "name":
            # One pattern is not enough for a name: SLAI's rules also match innocent ones (an apostrophe, the word "Union").
            strange = verdict["decision"] == "block" or (verdict["decision"] == "review" and len(verdict["why"]) >= 2)
            with self.cond:
                self.checked += 1
                self.flagged += strange
            if strange and flag is not None:
                flag({"why": verdict["why"]})
            return strange
        with self.cond:
            self.checked += 1
            now = self.clock()
            risk, at = self.risks.get(peer, (0.0, now))
            risk = risk * 0.5 ** ((now - at) / HALF_LIFE_S) + verdict["risk"]
            self.risks[peer] = (risk, now)
            if len(self.risks) > PEERS_MAX:
                self.risks = {p: r for p, r in self.risks.items() if now - r[1] < HALF_LIFE_S}
            if (verdict["decision"] != "block" and risk < SHUT_OUT_AT) or self.outside.get(peer, 0.0) > now:
                return False
            self.outside = {p: t for p, t in self.outside.items() if t > now}
            self.outside[peer] = now + SHUT_OUT_S
            self.risks.pop(peer, None)
            self.shut_out += 1
            return True
