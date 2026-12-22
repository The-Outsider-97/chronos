"""Stands in for Cloudflare's program in tests: the same output, no connection to anywhere. ``FAKE_TUNNEL`` = ok | silent | dies.
``FAKE_TUNNEL_PORT_FILE``: where to write the port that the tunnel should lead to."""
import os
import sys
import time

mode = os.environ.get("FAKE_TUNNEL", "ok")
print(f"2026-12-22T00:00:00Z INF args {sys.argv[1:]}", flush=True)
print("2026-12-22T00:00:00Z INF Requesting new quick Tunnel on trycloudflare.com... https://api.trycloudflare.com", flush=True)
if mode == "dies":
    print("2026-12-22T00:00:01Z ERR failed to request quick Tunnel: no such host", flush=True)
    sys.exit(1)
if mode == "ok":
    if os.environ.get("FAKE_TUNNEL_PORT_FILE"):
        with open(os.environ["FAKE_TUNNEL_PORT_FILE"], "w", encoding="utf-8") as f:
            f.write(sys.argv[sys.argv.index("--url") + 1].rsplit(":", 1)[1])
    print("2026-12-22T00:00:01Z INF |  https://calm-river-chronos-test.trycloudflare.com  |", flush=True)
    print("2026-12-22T00:00:02Z INF Registered tunnel connection connIndex=0 protocol=quic", flush=True)
time.sleep(120)
