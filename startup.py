"""Starting Chronos: what ``--check`` reports. The generic checks, the client build and the build record live in ``applications.tools.startup``; this module only says
which of them Chronos needs."""
from __future__ import annotations

from pathlib import Path

from ..tools import startup as T
from ..tools.startup import Finding, blocking, build_client, check_client, render      # noqa: F401  (re-exported for __main__)
from .bridge import HUB

TITLE = "Chronos"
HERE = Path(__file__).resolve().parent
REQUIRED = (("PyYAML", "yaml", "6.0", "SLAI's configuration repository"),)
OPTIONAL = (("numpy", "numpy", "1.24", "a faster equilibrium solve in the SLAI player's search (it works without)"),)


def check_slai_services(root: Path | None) -> list[Finding]:
    """The two SLAI services the SLAI player is built on, imported rather than assumed: the external learner and the governed knowledge repository."""
    out: list[Finding] = []
    if root is None:
        return [Finding("SLAI learner", "error", "no SLAI checkout", "Start Chronos from inside the SLAI folder or pass --slai-root."),
                Finding("SLAI knowledge repository", "error", "no SLAI checkout", "Start Chronos from inside the SLAI folder or pass --slai-root.")]
    for name, module, attr in (("SLAI learner", "src.agents.learning.external_dispatch", "dispatch"), ("SLAI knowledge repository", "src.agents.knowledge.assurance", "KnowledgeRepository")):
        try:
            mod = __import__(module, fromlist=[attr])
            getattr(mod, attr)
            out.append(Finding(name, "ok", module))
        except Exception as exc:                                                      # noqa: BLE001 - whatever stops the import is the reason
            out.append(Finding(name, "error", f"{type(exc).__name__}: {exc}", "Use the Python environment SLAI itself runs in."))
    return out


def check_environment(root: Path | None, client_dir: Path, *, app_dir: Path = HERE) -> list[Finding]:
    """Everything Chronos needs. The NPC modes need only Python; the SLAI player needs SLAI's learner and knowledge repository (errors if missing). The four
    guarded agents (planning, collaborative, evaluation, observability) are warnings: the decision falls back, and says so, when one does not import."""
    found = [T.check_python(root, TITLE), T.check_environment_marker(root, TITLE), T.check_slai(root, TITLE, required=True)]
    found += [T.check_dependency(r, TITLE, required=True) for r in REQUIRED]
    found += [T.check_dependency(r, TITLE, required=False) for r in OPTIONAL]
    found += check_slai_services(root)
    found.append(_check_tactics(app_dir))
    found += T.check_agents(HUB, list(HUB.specs), required=[])
    found.append(check_client(app_dir, client_dir))
    return found


def _check_tactics(app_dir: Path) -> Finding:
    path = app_dir / "data" / "tactics.json"
    if not path.is_file():
        return Finding("Tactics library", "error", f"{path} is missing", "Restore data/tactics.json.")
    try:
        from .knowledge import load_library
        n = len(load_library(path))
    except Exception as exc:                                                          # noqa: BLE001
        return Finding("Tactics library", "error", f"{type(exc).__name__}: {exc}", "Restore data/tactics.json.")
    return Finding("Tactics library", "ok", f"{n} validated tactics")
