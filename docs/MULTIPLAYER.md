# Multiplayer

One computer runs Chronos and hosts. Everybody else plays in the browser of their own phone, tablet or computer on the same network: no installation, no account, no internet. Players who are somewhere else can join too when the host opens a way in from the internet.

## Hosting

1. Start Chronos and press **Multiplayer**. Choose the match settings, who sits where (a player, SLAI or a scripted opponent) and the address other devices should use. The recommended one is preselected.
2. Press **Open the lobby**. The lobby shows a QR code, the address and a four-character **PIN**.
3. People who enter the PIN appear under *People*. Give each a seat, let them watch, or reject them. Knowing the PIN never gives a seat by itself.
4. When both players have pressed *I am ready*, press **Start the match**. The settings are fixed from then on.

Your screen is now the shared battlefield, with Player 1 on the left and Player 2 on the right in 2D and in 3D. It shows only what both sides have revealed: while the players deploy or plan you see who is ready, not what they chose. Beside the board are the host controls: pause and resume, remove somebody, give an empty seat to somebody else, declare an absent player beaten, make a new PIN, end the match, and after it a rematch (also with the sides swapped).

On a phone or tablet **Lock in plan** stays at the bottom of the screen, wherever the player has scrolled to.

| Setting | Choices |
| --- | --- |
| Board, slots, delays, Cavalry, core points, turn limit | What the rules allow; the rules engine checks the combination (Cavalry only on 13 × 13 and 15 × 15) |
| Time limits for deployment, planning and the secret choice | None, or 15 seconds to an hour, by the host's clock |
| When time is up | Keep waiting; the computer makes that one decision (default); the late player loses |
| A player may be away for … | The seat is kept for this long before the next setting applies |
| After that | Pause (default); the absent player loses; the computer plays until they return. The computer never takes over unless you choose this |
| Spectators | Allowed or not; they see what is public |
| SLAI advice for players | Off by default |

If Chronos or the computer stops in the middle of a match, start it again: it offers to continue. Seats, confirmed deployments and locked-in plans are kept, and the players' pages reconnect by themselves if the computer still has the same address.

## Players from afar

In the lobby press **Let players join from afar**. Chronos starts Cloudflare's program `cloudflared`, which opens an encrypted way from the internet to this room (a [quick tunnel](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)): no account, no cost, no change to your router. After some seconds the lobby shows a link and a QR code. Send the link to your players and tell them the PIN separately. They open the link, enter PIN and name, and you give them a seat as usual; people from afar are marked. **Close it** ends it at once; so does closing the room.

**Getting `cloudflared`.** Chronos never downloads it. Get it from [Cloudflare](https://developers.cloudflare.com/tunnel/downloads/) and either install it, so that it is on the PATH, or put the file as `tools/cloudflared.exe` into the Chronos data folder. A file there runs only if its SHA-256 is listed in `tunnel_sha256` in `configs/config.yaml`; the release 2026.12.2 for Windows (64 bit) is listed already.

What to know:

* Cloudflare passes the traffic on. It is encrypted on both parts of the way, but Cloudflare itself could technically read it. It describes quick tunnels as meant for testing and gives no guarantee that they stay up.
* The link is new each time. After Chronos restarts, or a new PIN, send the new link. Players who had a seat ask to join again, and you give them the seat back; plans already locked in are kept.
* Your own certificate and domain (see *Encryption* below) avoid the relay, but need an open port in your router.

## Joining

Scan the QR code, or type the address (from afar: open the complete link the host sent), then enter the PIN (upper or lower case) and a name. After the host gives you a seat you see your colour, the settings and **I am ready**.

Your own army is always at the bottom of your board. Tap a piece and then a tile, or drag it. *Deployment*: pick an army and a formation or arrange your own; you can save arrangements on your device. *Planning*: order your moves, reorder or remove them under the board, insert a delay if the host allows it, then **Lock in plan**. A locked plan cannot be changed. The first turn is blind: you see only your own pieces. From the second turn you see the board and everything that was played, never what the other player is planning now.

If you reload the page or lose the connection you come back to your own seat, and an unfinished plan or arrangement is still on your device.

## When a device cannot connect

* Is it on the same Wi-Fi or network? A guest network or mobile data does not work.
* Type the address exactly as shown, with `http://` and the number after the colon.
* **Firewall.** Windows asks once whether Python may be reached on the network: allow it for *private* networks. If you refused, allow incoming TCP on the port shown (8790 unless it was taken) for private networks in the Windows firewall settings.
* Some routers keep wireless devices apart ("client isolation"). Switch that off, or use another network.
* A VPN on either device can hide the local network.
* If this computer has several addresses, choose the one of the network the players use. Addresses marked *virtual* (WSL, virtual machines) are normally not reachable.
* The name ending in `.local` works only where the network supports it; the numeric address always does.

The lobby says whether the address answers on this computer and whether any other device has reached it, which tells a firewall problem from a wrong address.

## Security

Every browser is treated as hostile; the server decides everything.

* **Separate server.** The administrative server stays on 127.0.0.1, unchanged. Hosting opens a second listener on the one address you chose. It has its own short list of routes (the joining page, the client's scripts and artwork, and the table API) and closes with the last room. Settings, saved games, SLAI, backups and hosting itself do not exist there.
* **PIN.** Random, four characters without look-alikes, unique among open rooms, valid for 30 minutes, void when it is replaced or the room closes. It only lets somebody *ask*. Wrong PINs are limited per device, and after 40 in ten minutes joining closes until the host makes a new PIN.
* **Seat.** A random 256-bit key in an `HttpOnly`, `SameSite=Strict` cookie identifies a person; the room stores only its hash. The seat is always looked up from it. A seat number in a request is ignored.
* **Secrecy.** The server builds a different answer for each recipient. Before a stage is resolved the other side's army, positions, plan and choice are not in it, and neither is anything calculated from them. The host's screen gets the same treatment as a spectator.
* **Commands** carry an id (a repeat runs once), and the match and turn they are for (anything else is refused). A commitment is saved before it is acknowledged.
* **Requests** need the right `Host`, a matching `Origin` and a marker header, are small, and are limited per device.

**From the internet** there is more:

* A third listener, bound to 127.0.0.1, takes only what the tunnel brings, and answers only for the tunnel's current name. It has the same short list of routes. Visitors are counted by the address Cloudflare reports (IPv6: by /64 network).
* The link carries a random 128-bit key behind the `#`, where browsers keep it to themselves. Without it a PIN is not even looked at, so nobody can try PINs from afar or use up the attempts of your players. A new PIN makes a new key.
* The session cookie is `Secure`. `cloudflared` runs with an empty configuration of its own and, on Windows, is ended together with Chronos even if Chronos crashes.

**SLAI's extra layer** (`sentinel.py`) uses two modules of SLAI's safety system: *Cyber Safety* (attack signatures and SLAI's HTTP risk model) and *Adaptive Security* (binary and oversized data).

* They judge requests from the internet that the server has already refused. Risk adds up per device and halves every five minutes; at 1.5, about three clear attack attempts, the device is shut out for 15 minutes. One verdict of *block* is enough. A player you have admitted is never shut out, even at the same internet connection.
* They judge the names people choose. A name that matches at least two attack patterns is marked for you; one is not enough, because SLAI's rules also match "O'Brien" or "Union".
* It can only make things stricter, and never sees plans, deployments or choices. The lobby shows what it did. If SLAI cannot be loaded or fails, the lobby says so and all fixed protections still work.
* A verdict takes SLAI a third of a second or more, so it works beside the game: one thread, a queue of 64 and rests in between. What does not fit is counted and shown.

It recognises known kinds of attack. It is not a proof of safety, and it does not replace keeping the link among the people you invite.

**A SLAI seat keeps its secrets from the host too.** The host reads SLAI's state in the SLAI panel (`/api/slai`) while playing against it. It shows SLAI's army and formation only once the first, blind turn has been resolved, and what SLAI thought about a turn only once that turn is over (`tests/test_player_secrets.py` asks in every phase). A plan that SLAI delivers too late is replaced by the scripted opponent's; it is not shown as SLAI's, and SLAI is not taught that it played it.

**What it does not protect against.** Without a certificate the local connection is **not encrypted**: somebody who can record traffic on the same network could read plans and copy a session cookie. Play on a network you trust. The person at the hosting computer controls the program and its files, so secrecy from the *host* is a matter of what the screen shows, not a cryptographic guarantee.

**Encryption.** Set `tls_certificate` and `tls_key` (PEM files) and `hostname` under `multiplayer:` in `configs/config.yaml`; players then connect with `https`. Devices outside private networks are refused unless `allow_public: true` is set, which has no effect without a certificate.

## How it works

| Part | What it does |
| --- | --- |
| `rules.py`, `match.py` | Unchanged authority: validation and resolution. `Match.table_view` is what a player, spectator or host may see; `Match.observation` is what a computer seat may know |
| `multiplayer.py` | Rooms, PINs, people and seats, stages and their allowed transitions, timers, commands, recovery |
| `lan.py` | The network listener, its routes and limits, and the choice of address |
| `tunnel.py` | Finds, checks, starts and ends `cloudflared` |
| `sentinel.py` | SLAI's watch over names and refused requests |
| `routes.py` (`/api/rooms…`) | The host's administration, on 127.0.0.1 only |
| `store.py` | The `rooms` table beside the existing games; a damaged room is moved aside and reported |
| `qr.py` | The QR code, without extra packages |
| `src/client/table.ts`, `join.ts`, `lobby.ts`, `table-panels.ts`, `shell.ts` | The same board, timeline and editors as the local game, fed by a room |
| `src/client/colors.ts` | The only definition of the players' colours, per board style and page theme |

Stages: `lobby → deployment → planning → resolving → playback → (choice | planning | complete)`, and `complete → lobby` for a rematch. A page asks "what is new after number N" and the server answers when something is, or after ten seconds (contract `chronos.table.v1`). Every answer is a complete snapshot plus the turns the page lacks, so a lost or repeated answer does no harm. When the connection fails the page retries after 0.5 s, doubling to 8 s.

Computer seats think outside the room's lock, one at a time, with a time limit (`ai_timeout_s`). If SLAI does not answer in time the scripted opponent plays that decision and everybody is told.

Rotating the board is only a picture: tiles keep their numbers and names, and nothing about it reaches the server.

## Evidence

Run on 2026-12-21, Windows 11, Python 3.12, Chromium 156.

* `tests/test_multiplayer.py` (54), `tests/test_lan.py` (23, over real connections), `tests/test_qr.py` (4), `tests_ts/colors`, `orientation` and `table-logic`.
* `tests/e2e_multiplayer.mjs`: a host, a computer, an emulated phone with touch and an emulated tablet in separate browser contexts, joined over the computer's network address. It covers the QR code read back by OpenCV, joining, deployment, the blind turn with a check of every answer the browsers received, dragging by mouse and finger, orientation, colours, a lost connection, a killed server, pause, resignation, rematch, a 15 × 15 match with Cavalry, a timer and a computer seat, and the secret choice.
* `python -m applications.chronos.tests.measure_multiplayer`, seven connected devices on one machine (so without Wi-Fi delay):

| | 9 × 9, 5 slots | 15 × 15, 6 slots |
| --- | --- | --- |
| A commitment appears on the other devices (median / slowest) | 28 / 34 ms | 11 / 31 ms |
| A resolved turn appears everywhere (median / slowest) | 26 / 34 ms | 17 / 35 ms |
| Data per turn and device | 13 KB | 21 KB |
| Server processor time per turn | 33 ms | 25 ms |
| While everybody waits | 0.13 % of one core, 5 requests per minute and device | the same |
| Server memory (without SLAI) | 53 MB | 54 MB |

Players from afar and SLAI's layer, 2026-12-22, same computer:

* `tests/test_internet.py` (28): the listener's boundary, the link's key, limits per visitor, starting, failing and ending the program, the consequences of SLAI's verdicts, and one test with the real SLAI modules. Another program stands in for `cloudflared`.
* `tests/e2e_internet.mjs`: an emulated phone "from afar" over `https` against a browser on the local network, with the real SLAI modules watching: the link and its QR code, secret turns, an attacker at the player's own internet connection, a lost connection, and closing the way in. The test plays Cloudflare's part itself.
* SLAI's layer on this computer: ready 3 seconds after the first room opens, about 190 MB more memory, and one third of one processor core while a flood of refused requests is being judged. Without refused requests it does nothing.

**Not shown:** a match through Cloudflare's real service; play between two physical devices on a real Wi-Fi network (the devices above were separate browsers on the hosting computer), and Safari or Firefox.
