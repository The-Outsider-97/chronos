"""The SLAI player under SLAI's Governance gate: every use of SLAI asks the gate, an emergency stop reaches all of it within seconds, and the player goes on by search.

The gate and its core are SLAI's own, with their records in a temporary folder (never SLAI's ``data/``); only the switch is thrown directly in the core's database,
because activating a stop takes the identity of an authorised person."""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from applications.chronos import bridge as B
from applications.chronos import startup as ST
from applications.chronos.match import Match, seats_for
from applications.chronos.npc import Npc
from applications.chronos.rules import Rules
from applications.chronos.tests.support import ROOT, make_brain
from applications.tools.agents import AgentHub


class Recorder:
    """Stands in for the Observability Agent."""
    name = "ObservabilityAgent"

    def __init__(self) -> None:
        self.batches = 0

    def perform_task(self, payload):
        self.batches += 1
        return {"status": "ok"}


@unittest.skipIf(ROOT is None, "needs the SLAI checkout")
class EmergencyStop(unittest.TestCase):
    def setUp(self) -> None:
        from src.agents.governance import agent_gate
        from src.agents.governance.core import GovernanceCore
        self.gates = agent_gate
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.before = agent_gate.installed_gate()
        self.core = GovernanceCore(Path(self.tmp.name) / "governance")
        agent_gate.install_gate(agent_gate.AgentGate(self.core, mode="observe"))
        self.bridge = B.SlaiBridge(AgentHub(B.SPECS), enabled=("observability",))
        self.agent = Recorder()
        self.bridge.inject("observability", self.agent)

    def tearDown(self) -> None:
        self.gates.install_gate(self.before)
        self.bridge.close()
        self.core.close()
        self.tmp.cleanup()

    def stop(self, active: int) -> None:
        db = self.core.oversight._db
        db.execute("INSERT INTO emergency(scope, active, actor, reason, at) VALUES ('global', ?, 'test', 'test', ?) ON CONFLICT(scope) DO UPDATE SET active=excluded.active",
                   (active, time.time()))
        if db.in_transaction:
            db.commit()

    def test_a_stop_reaches_agent_learner_and_knowledge_while_play_goes_on(self) -> None:
        brain, _ = make_brain(Path(self.tmp.name), learning="train", bridge=self.bridge, samples=6, per_style=2)
        m, npc = Match("stop", "player-slai", Rules(), seats_for("player-slai")), Npc("regular", 3)

        def turn() -> dict:
            plan, why = brain.decide_plan(m, 1)
            m.submit_plan(1, plan)
            m.submit_plan(0, npc.plan(m.state, 0))
            brain.observe(m, m.resolve())
            return why["stages"]

        with mock.patch.object(B.Governed, "EVERY_S", 0.0):
            stages = turn()
            self.assertTrue(stages["knowledge"].startswith("real") and stages["learner"].startswith("real"), stages)
            self.assertEqual(self.bridge.call("observability", lambda a: a.perform_task({}))["status"], "ok")
            authorised = self.bridge.status()["governance"]
            self.assertEqual((authorised["gate"], authorised["blocked"], authorised["refused"]), ("observe", 0, {}))
            self.stop(1)
            stages = turn()
            self.assertIn("GOV-EMG-15", stages["knowledge"])
            self.assertIn("GOV-EMG-15", stages["learner"])
            self.assertTrue(stages["search"].startswith("real"))                       # the game itself never stops
            self.assertEqual(len(brain.learner.live), 0)                               # what is left of this game is not learned from
            with self.assertRaises(B.StageBlocked):
                self.bridge.call("observability", lambda a: a.perform_task({}))
            self.assertEqual(self.agent.batches, 1)
            self.assertEqual(set(self.bridge.status()["governance"]["refused"]), {"learner", "knowledge"})
            self.stop(0)
            self.assertIsNone(self.bridge.allowed("knowledge"))

    def test_an_authorisation_is_reused_for_seconds_only(self) -> None:
        self.assertLessEqual(B.Governed.EVERY_S, 5.0)
        for _ in range(20):
            self.assertIsNone(self.bridge.allowed("learner"))
        self.assertEqual(self.bridge.governed.authorised, 1)
        self.stop(1)
        self.bridge.governed._until["learner"] = time.monotonic() - 1.0                # the seconds have passed
        self.assertIn("GOV-EMG-15", str(self.bridge.allowed("learner")))

    def test_background_work_asks_as_well(self) -> None:
        self.stop(1)
        self.assertTrue(self.bridge.background("observability", lambda a: a.perform_task({})))
        deadline = time.monotonic() + 5.0
        while self.bridge.stages["observability"].failures == 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.agent.batches, 0)
        self.assertIn("StageBlocked", str(self.bridge.stages["observability"].last_error))


def hub_without_agents() -> AgentHub:
    """A hub whose agents come from the factory alone, so that no package of a real agent is needed."""
    return AgentHub(B.SPECS, importer=lambda name: SimpleNamespace(SharedMemory=object))


@unittest.skipIf(ROOT is None, "needs the SLAI checkout")
class Building(unittest.TestCase):
    def test_the_check_builds_no_agent(self) -> None:
        """An agent built by ``--check``, which runs before the bridge, would be one without SLAI's factory and without the gate."""
        hub = AgentHub(B.SPECS)
        with mock.patch.object(ST, "HUB", hub):
            found = ST.check_agent_imports()
        self.assertEqual(len(found), len(hub.specs))
        self.assertLessEqual({f.status for f in found}, {"ok", "warn"}, [f.detail for f in found])      # a missing package is a warning, with its reason
        self.assertEqual(hub._agents, {})

    def test_every_agent_comes_from_one_factory(self) -> None:
        built = []

        class Factory:
            def __init__(self) -> None:
                built.append(self)

            def create(self, key, shared_memory=None, **options):
                return type("Agent", (), {"factory": self, "key": key})()

        with mock.patch.dict(sys.modules, {"src.agents.agent_factory": SimpleNamespace(AgentFactory=Factory)}):
            hub = hub_without_agents()
            bridge = B.SlaiBridge(hub, enabled=("observability", "evaluation")).start()
            agents = [hub.load(k) for k in ("observability", "evaluation")]
        self.assertEqual(len(built), 1)
        self.assertTrue(all(a.factory is built[0] for a in agents))
        bridge.close()

    def test_closing_shuts_the_agents_down(self) -> None:
        stopped = []

        class Factory:
            def create(self, key, shared_memory=None, **options):
                return type("Agent", (), {"shutdown": lambda self: stopped.append(key)})()

        with mock.patch.dict(sys.modules, {"src.agents.agent_factory": SimpleNamespace(AgentFactory=Factory)}):
            hub = hub_without_agents()
            B.SlaiBridge(hub, enabled=("observability",)).start().close()
        self.assertEqual(stopped, ["observability"])
        self.assertEqual(hub._agents, {})                                               # a stopped agent is not handed out again


if __name__ == "__main__":
    unittest.main()
