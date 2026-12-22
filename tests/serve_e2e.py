"""Isolated real server for browser verification; never opens or changes personal games."""
from __future__ import annotations

import argparse
import signal
import sys
import threading
from pathlib import Path

from applications.tools import slai
from applications.tools.storage import Prefs
from applications.chronos.app import build_server, load_settings
from applications.chronos.bridge import SlaiBridge
from applications.chronos.preferences import PREF_SCHEMA


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-dir', type=Path, required=True)
    parser.add_argument('--port', type=int, default=18793)
    parser.add_argument('--table-port', type=int, default=18794, help='port of the multiplayer server on the network address')
    parser.add_argument('--client-dir', type=Path, default=None, help='a built client other than dist/')
    parser.add_argument('--fake-tunnel', action='store_true', help='a stand-in for cloudflared that connects to nothing')
    parser.add_argument('--guard', action='store_true', help='let the real SLAI safety modules watch hosted matches')
    args = parser.parse_args()
    args.data_dir.mkdir(parents=True, exist_ok=True)
    Prefs(args.data_dir / 'preferences.json', PREF_SCHEMA).update({'learning': 'off', 'mode': 'player-npc', 'motion': 'reduce'})
    root = slai.activate(slai.find_slai_root())
    settings = load_settings(data_dir=str(args.data_dir), port=args.port)
    settings.multiplayer['port'] = args.table_port
    server, app = build_server(settings, 'chronos-browser-test-fixture-20261207', root=root, client_dir=args.client_dir, bridge=SlaiBridge(enabled=()), start_agents=False, guard=args.guard)
    if args.fake_tunnel:
        app.hub.network.command = [sys.executable, '-u', str(Path(__file__).with_name('fake_cloudflared.py'))]
        app.hub.network._look_from_outside = lambda tunnel: None
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
    print('CHRONOS_E2E_READY', flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        app.close()


if __name__ == '__main__':
    main()
