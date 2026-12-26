"""Chronos's connection to the real SLAI agents (``src/agents``), built through SLAI's own ``AgentFactory`` and the shared ``applications.tools.agents.AgentHub``.

Every call into an agent is *guarded*: time-boxed, one at a time per agent (the real agents are not promised to be re-entrant) and behind a circuit breaker that
opens after repeated failures and closes again after a cool-down. While an agent is bypassed the decision uses the documented plain-Python fallback for that
stage and *reports it as such*: a stage is only ever called ``real`` when the real agent answered.

What the SLAI player uses while it plays (``council`` says what each of them decides)
    prediction     what the opponent will do next, and which deployment it will choose
    planning       the campaign: what the next turns are for
    evaluation     an independent score of the forecasts, which sets how far they are relied on; from ``training.py`` also the re-check of a measured claim
    collaborative  who leads this turn, and which plans risk the Strategos too much
    adaptive       how fast the player adapts to this opponent
    observability  batches of decision latencies, throughput and events, in the background
The knowledge agent's governed repository is used by ``knowledge.TacticStore``; the learner by ``learner.ChronosLearner``.

Every call runs inside SLAI's own task scope and under the Governance gate (:class:`Governed`), as a call through ``BaseAgent.execute`` would. An emergency stop or a
severe violation blocks the agents, the learner and the governed repository within ``Governed.EVERY_S`` seconds; the player goes on by plain search and says so.
"""
from __future__ import annotations

import sys
import threading
import time
import traceback
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime, timezone
from typing import Any, Callable

from ..tools.agents import AgentHub, AgentSpec

SPECS = (
    AgentSpec("prediction", "Prediction Agent", "prediction_agent", "PredictionAgent", "Forecasts the opponent's next style of play and its deployment"),
    AgentSpec("planning", "Planning Agent", "planning_agent", "PlanningAgent", "Chooses the campaign: a sequence of steps over several turns"),
    AgentSpec("evaluation", "Evaluation Agent", "evaluation_agent", "EvaluationAgent", "Scores the forecasts independently, which sets how far they are trusted"),
    AgentSpec("collaborative", "Collaborative Agent", "collaborative_agent", "CollaborativeAgent", "Appoints the adviser that leads the turn and stops plans that risk the Strategos too much"),
    AgentSpec("adaptive", "Adaptive Agent", "adaptive_agent", "AdaptiveAgent", "Tunes how fast the player adapts to this opponent"),
    AgentSpec("observability", "Observability Agent", "observability_agent", "ObservabilityAgent", "Latency, throughput and event telemetry of the decisions"),
)
STAGES = tuple(s.key for s in SPECS)
PLAYING = tuple(k for k in STAGES if k != "observability")      # the agents that take part in a decision (``council``)
OPTIONS: dict[str, dict[str, Any]] = {"prediction": {"config": {"journal_path": None}}}        # no journal: a forecast about a player is kept in Chronos's own data only
HUB = AgentHub(SPECS)                              # the shared hub (``--check`` probes it); a bridge built without one uses it
PENDING_MAX = 256                                     # telemetry waiting for the observability agent: never more than this, whatever the agent does
HEALTH_WINDOW = 60                                    # decisions the fallback rate looks at
FLUSH_AT = 20                                         # a batch goes out when this many records are waiting
CLOSE_WAIT_S = 3.0                                    # how long closing waits for one agent
SERVICES = {"learner": "learning", "knowledge": "knowledge"}      # SLAI services the player uses without an agent -> the agent whose permission they need


class Stage:
    """One agent's state, counters and circuit breaker."""

    def __init__(self, key: str) -> None:
        self.key = key
        self.state = "pending"                      # pending -> ready | unavailable | disabled
        self.error: str | None = None
        self.cls = ""
        self.load_ms = 0.0
        self.calls = self.ok = self.failures = self.timeouts = self.skipped = self.consecutive = 0
        self.cooldown, self.open_until = 15.0, 0.0
        self.last_error: str | None = None
        self.last_trace: str | None = None
        self.lat: deque[float] = deque(maxlen=200)
        self.run_lock = threading.Lock()

    def breaker_open(self) -> bool:
        return time.monotonic() < self.open_until

    def view(self) -> dict[str, Any]:
        lat = sorted(self.lat)
        q = lambda p: round(lat[min(len(lat) - 1, int(p * len(lat)))], 2) if lat else 0.0      # noqa: E731
        return {"state": self.state, "class": self.cls, "loadMs": round(self.load_ms), "error": self.error, "calls": self.calls, "ok": self.ok, "failures": self.failures,
                "timeouts": self.timeouts, "skipped": self.skipped, "breakerOpen": self.breaker_open(), "lastError": self.last_error,
                "ladder": {"initialized": self.state == "ready", "healthy": self.state == "ready" and not self.breaker_open() and self.consecutive == 0,
                           "called": self.calls > 0, "executed": self.ok > 0}, "latencyMs": {"p50": q(0.5), "p95": q(0.95), "max": round(lat[-1], 2) if lat else 0.0}}


class StageUnavailable(RuntimeError):
    pass


class StageBusy(RuntimeError):
    pass


class StageTimeout(TimeoutError):
    pass


class StageBlocked(PermissionError):
    """Governance or the task rules refused the call. It is reported, never worked around."""


class Governed:
    """Runs a direct call into an agent under the same two guards as ``BaseAgent.execute``: SLAI's task scope and the Governance gate.

    Chronos calls single capabilities of the agents, not ``execute``; without this they would pass the gate by. The gate records every authorisation durably, so an
    agent is authorised anew at most every ``EVERY_S`` seconds: an emergency stop takes effect within that time."""

    EVERY_S = 5.0

    def __init__(self, application: str) -> None:
        self.application = application
        self._until: dict[str, float] = {}
        self.authorised = self.blocked = 0

    def run(self, key: str, name: str, fn: Callable[[], Any], budget_s: float | None = None) -> Any:
        try:
            from src.agents.base.modules import task_envelope as tasks                           # type: ignore
            from src.agents.governance.agent_gate import governed_execution                      # type: ignore
        except ImportError:                                                                        # an SLAI without these guards has nothing to ask
            return fn()
        request = {"task_type": f"{self.application}.{key}"}
        envelope = tasks.new_envelope(tasks.agent_key(name), f"{self.application}.{key}", caller=self.application,
                                      deadline_at=None if budget_s is None else time.time() + budget_s)
        try:
            with tasks.task_scope(name, request, envelope):
                if time.monotonic() < self._until.get(key, 0.0):
                    return fn()
                with governed_execution(name, request):
                    self.authorised += 1
                    self._until[key] = time.monotonic() + self.EVERY_S
                    return fn()
        except PermissionError as exc:                                                             # GovernanceDenied and every task refusal
            self._until.pop(key, None)
            self.blocked += 1
            rules = getattr(getattr(exc, "decision", None), "blocking_rules", ())
            raise StageBlocked("blocked by Governance (" + ", ".join(r.rule_id for r in rules) + ")" if rules else f"refused: {getattr(exc, 'code', type(exc).__name__)}") from exc


class SlaiBridge:
    TRIP_AFTER = 3
    MAX_COOLDOWN = 240.0

    def __init__(self, hub: AgentHub | None = None, enabled: tuple[str, ...] = STAGES, log: Callable[[str], None] | None = None) -> None:
        self.hub = hub or HUB
        self.enabled = tuple(enabled)
        self.log = log or (lambda msg: None)
        self.stages = {k: Stage(k) for k in STAGES}
        for k, st in self.stages.items():
            if k not in self.enabled:
                st.state = "disabled"
        self._agent_factory: Any = None
        self.governed = Governed("chronos")
        for spec in SPECS:
            self.hub.register_factory(spec.key, self._factory(spec.key))
        self.executor = ThreadPoolExecutor(max_workers=6, thread_name_prefix="chronos-slai")
        self.dropped_background = 0
        self.pending: deque[dict[str, Any]] = deque()                 # transport only: bounded by PENDING_MAX, overflow is counted in ``telemetry_dropped``
        self.health: deque[bool] = deque(maxlen=HEALTH_WINDOW)        # one flag per decision (degraded or not), independent of whether telemetry was delivered
        self.telemetry_dropped = 0
        self.sent = 0
        self.last_report: dict[str, Any] = {}
        self.checks: dict[str, dict[str, Any]] = {}                    # profile -> the Evaluation Agent's last independent verdict (or why there is none)
        self.refused: dict[str, str] = {}                              # service -> why Governance refuses it now
        self._decisions = 0

    def _factory(self, key: str) -> Callable[[Any], Any]:
        def build(module: Any) -> Any:
            if self._agent_factory is None:                                    # one factory for all: its first agent brings up Governance, which installs the gate
                from src.agents.agent_factory import AgentFactory                                # type: ignore  (imported here: a broken factory is the agent's reason)
                self._agent_factory = AgentFactory()
            return self._agent_factory.create(key, shared_memory=self.hub.shared_memory(), **OPTIONS.get(key, {}))
        return build

    # ------------------------------------------------------------------------------------------------------------------ loading
    def start(self) -> "SlaiBridge":
        """Load every enabled agent now (each isolated): a failure is that agent's ``error``, never the application's."""
        for key, st in self.stages.items():
            if st.state == "disabled":
                continue
            t0 = time.perf_counter()
            agent = self.hub.load(key)
            st.load_ms = (time.perf_counter() - t0) * 1000.0
            if agent is None:
                st.state, st.error = "unavailable", self.hub.reason(key)
                self.log(f"  FAIL {key:<13} {st.error}")
            else:
                st.state, st.cls = "ready", type(agent).__name__
                self.log(f"  ok   {key:<13} {st.cls} ({st.load_ms / 1000:.1f}s)")
        return self

    def inject(self, key: str, agent: Any) -> None:
        """Install an already-built agent (tests, or an embedding application that owns its own factory)."""
        st = self.stages[key]
        st.state, st.cls, st.error = "ready", type(agent).__name__, None
        self.hub._agents[key] = agent                                         # noqa: SLF001 - the hub has no public setter; this is the one seam for tests

    def usable(self, key: str) -> bool:
        st = self.stages[key]
        return st.state == "ready" and not st.breaker_open()

    # ------------------------------------------------------------------------------------------------------------------ guarded calls
    def _trip(self, st: Stage) -> None:
        st.consecutive += 1
        if st.consecutive >= self.TRIP_AFTER:
            st.open_until = time.monotonic() + st.cooldown
            st.cooldown = min(self.MAX_COOLDOWN, st.cooldown * 2)
            st.consecutive = 0

    def call(self, key: str, fn: Callable[[Any], Any], budget_s: float | None = None) -> Any:
        st = self.stages[key]
        if st.state != "ready":
            raise StageUnavailable(f"{key}: {st.state}")
        if st.breaker_open():
            raise StageUnavailable(f"{key}: circuit open")
        if not st.run_lock.acquire(blocking=False):
            st.skipped += 1
            raise StageBusy(f"{key}: busy (a previous call is still running)")
        t0 = time.perf_counter()
        st.calls += 1
        agent = self.hub.load(key)
        try:
            fut: Future[Any] = self.executor.submit(self._run, st, fn, agent, budget_s)
        except Exception:                                                       # pragma: no cover - executor shut down
            st.run_lock.release()
            raise
        try:
            out = fut.result(timeout=budget_s)
        except FutureTimeout:
            st.timeouts += 1
            st.last_error = f"timeout after {int((budget_s or 0) * 1000)} ms"
            self._trip(st)
            raise StageTimeout(f"{key}: {st.last_error}") from None
        except Exception as exc:                                               # noqa: BLE001
            st.failures += 1
            st.last_error = f"{type(exc).__name__}: {str(exc)[:300]}"
            st.last_trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-2000:]
            self._trip(st)
            raise
        st.consecutive, st.ok, st.cooldown = 0, st.ok + 1, max(15.0, st.cooldown / 2)
        st.lat.append((time.perf_counter() - t0) * 1000.0)
        return out

    def _run(self, st: Stage, fn: Callable[[Any], Any], agent: Any, budget_s: float | None) -> Any:
        try:
            return self.governed.run(st.key, str(getattr(agent, "name", "") or st.key), lambda: fn(agent), budget_s)
        finally:
            st.run_lock.release()

    def background(self, key: str, fn: Callable[[Any], Any]) -> bool:
        """Fire and forget (telemetry): never delays a decision and never queues behind a running call."""
        st = self.stages[key]
        if st.state != "ready" or st.breaker_open() or not st.run_lock.acquire(blocking=False):
            self.dropped_background += 1
            return False
        st.calls += 1
        agent = self.hub.load(key)

        def job() -> None:
            t0 = time.perf_counter()
            try:
                self.governed.run(key, str(getattr(agent, "name", "") or key), lambda: fn(agent))
                st.consecutive, st.ok = 0, st.ok + 1
                st.lat.append((time.perf_counter() - t0) * 1000.0)
            except Exception as exc:                                           # noqa: BLE001
                st.failures += 1
                st.last_error = f"{type(exc).__name__}: {str(exc)[:300]}"
                self._trip(st)
            finally:
                st.run_lock.release()

        try:
            self.executor.submit(job)
        except Exception:                                                       # pragma: no cover
            st.run_lock.release()
            return False
        return True

    def allowed(self, service: str) -> str | None:
        """Whether Governance lets the player use one of SLAI's services now (``SERVICES``): ``None`` when it does, otherwise why not."""
        try:
            self.governed.run(service, SERVICES[service], lambda: None)
            self.refused.pop(service, None)
        except StageBlocked as exc:
            self.refused[service] = str(exc)
        return self.refused.get(service)

    # ------------------------------------------------------------------------------------------------------------------ independent check
    @staticmethod
    def _verdict(agent: Any, profile: str, records: list[dict[str, Any]], claims: dict[str, Any] | None) -> dict[str, Any]:
        out = agent.evaluate_independently(records, profile=profile, claims=claims)
        report = out.get("report") if isinstance(out, dict) else None
        if report is None and isinstance(out, dict):
            report = (out.get("data") or {}).get("report")
        if not isinstance(report, dict):
            return {"status": "not checked", "reason": "the Evaluation Agent returned no report"}
        m = report.get("metrics", {})
        return {"status": "checked", "profile": profile, "verdict": report.get("verdict"), "cases": m.get("cases"), "games": m.get("blocks"), "errorRatio": m.get("error_ratio"),
                "errorRatioInterval": m.get("error_ratio_interval"), "coverage": m.get("coverage"), "violations": m.get("violations"),
                "gates": [{"gate": g.get("gate"), "value": g.get("value"), "limit": g.get("limit"), "passed": g.get("passed")} for g in report.get("gates", [])],
                "scope": report.get("scope"), "digest": str(report.get("data_digest", ""))[:16], "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}

    def independent_check(self, profile: str, records: list[dict[str, Any]], claims: dict[str, Any] | None = None, budget_s: float = 8.0) -> dict[str, Any]:
        """Have the Evaluation Agent recompute a candidate-versus-baseline comparison from raw cases. When it cannot, the answer is ``not checked`` and says why:
        the result is never recomputed locally and presented as the agent's."""
        if not self.usable("evaluation"):
            return {"status": "not checked", "reason": f"the Evaluation Agent is {self.stages['evaluation'].state}"}
        try:
            res = self.call("evaluation", lambda agent: self._verdict(agent, profile, records, claims), budget_s)
        except Exception as exc:                                                 # noqa: BLE001
            res = {"status": "not checked", "reason": f"{type(exc).__name__}: {str(exc)[:120]}"}
        self.checks[profile] = res
        return res

    # ------------------------------------------------------------------------------------------------------------------ telemetry
    def _enqueue(self, decisions: list[dict[str, Any]]) -> None:
        """Append to the bounded transport queue; the oldest records are dropped and counted when it is full."""
        for d in decisions:
            if len(self.pending) >= PENDING_MAX:
                self.pending.popleft()
                self.telemetry_dropped += 1
            self.pending.append(d)

    def fallback_rate(self) -> float | None:
        """Share of the last ``HEALTH_WINDOW`` decisions (or all of them while fewer have been made) that used a fallback; ``None`` before any decision."""
        return None if not self.health else sum(self.health) / len(self.health)

    def record(self, decision: dict[str, Any]) -> None:
        self._decisions += 1
        self.health.append(bool(decision.get("degraded")))          # health first: sending, dropping or failing to send telemetry cannot change it
        self._enqueue([decision])
        if len(self.pending) >= FLUSH_AT:
            self.flush()

    def flush(self) -> None:
        if not self.pending or not self.usable("observability"):
            return
        batch = list(self.pending)
        self.pending.clear()
        payload = {"task_name": "chronos.decide", "agent_name": "chronos.slai", "operation_name": "decide", "service": "chronos-slai",
                   "latencies": [{"subject": "chronos.decision", "duration_ms": b["ms"], "status": "ok" if not b.get("error") else "error"} for b in batch],
                   "throughput": [{"subject": "chronos.plans", "count": len(batch), "success_count": sum(1 for b in batch if not b.get("error")),
                                   "failure_count": sum(1 for b in batch if b.get("error"))}],
                   "events": [{"event_type": "chronos.decision.batch", "message": f"{len(batch)} decisions, last turn {batch[-1].get('turn')}", "severity": "info",
                               "payload": {"degradedStages": sorted({k for b in batch for k, v in b.get("stages", {}).items() if not str(v).startswith('real')})}}]}

        def job(agent: Any) -> Any:
            out = agent.perform_task(payload)
            if isinstance(out, dict):
                self.last_report = {k: out.get(k) for k in ("status", "health", "alerts", "summary") if k in out} or {"keys": sorted(out)[:8]}
            return out

        if self.background("observability", job):
            self.sent += 1
        else:                                                                         # the agent was busy: keep the batch (bounded) for the next flush
            self._enqueue(batch)

    # ------------------------------------------------------------------------------------------------------------------ reporting
    def status(self) -> dict[str, Any]:
        specs = {sp.key: sp for sp in SPECS}
        return {"ready": sum(1 for s in self.stages.values() if s.state == "ready"), "total": len(self.enabled), "droppedBackground": self.dropped_background,
                "agents": {k: {**s.view(), "label": specs[k].label, "purpose": specs[k].purpose} for k, s in self.stages.items()},
                "checks": dict(self.checks), "governance": {"gate": self.gate(), "authorised": self.governed.authorised, "blocked": self.governed.blocked, "refused": dict(self.refused)},
                "telemetry": {"batchesSent": self.sent, "pending": len(self.pending), "pendingMax": PENDING_MAX, "dropped": self.telemetry_dropped,
                              "fallbackRate": self.fallback_rate(), "healthWindow": len(self.health), "lastReport": self.last_report}}

    @staticmethod
    def gate() -> str:
        """The mode of SLAI's Governance gate, or ``not installed`` (no agent has been built in this process, so nothing stands guard and nothing needs to)."""
        module = sys.modules.get("src.agents.governance.agent_gate")
        gate = module.installed_gate() if module is not None else None
        return "not installed" if gate is None else str(gate.mode)

    def close(self) -> None:
        """Send what is left, then let every agent this bridge built release what it holds (each isolated and time-boxed)."""
        self.flush()
        for key, st in self.stages.items():
            if st.state != "ready" or not st.run_lock.acquire(timeout=CLOSE_WAIT_S):
                continue
            st.state = "closed"
            stop = getattr(self.hub.load(key), "shutdown", None)
            try:
                if callable(stop) and self._agent_factory is not None:           # Governance stays: its gate belongs to the whole process, not to this bridge
                    self.executor.submit(stop).result(timeout=CLOSE_WAIT_S)
                    self.hub._agents.pop(key, None)                               # noqa: SLF001 - a stopped agent is never handed out again
            except Exception as exc:                                             # noqa: BLE001 - closing goes on
                st.last_error = f"shutdown: {type(exc).__name__}: {str(exc)[:200]}"
            finally:
                st.run_lock.release()
        self.executor.shutdown(wait=False, cancel_futures=True)
