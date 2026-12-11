# The sandbox

hx runs every command the agent asks for in a sandbox, whatever the permission
mode. Two backends:

- **host** (the default): the OS sandbox. On macOS, `sandbox-exec`: the
  workspace is writable, your credentials (`~/.ssh`, `~/.aws`, cloud configs,
  `.env` files) are unreadable, and the network is closed except through hx's
  own proxy, which allows only the hosts you name.
- **docker** (`--sandbox docker`, or `hx config set sandbox.backend docker`):
  one container per session from a pinned image (`python:3.12-slim` by
  default), with no network, no capabilities, a memory and process limit, and
  the workspace mounted at `/ws`. A command runs in its own process group;
  when it ends, anything it left running (a server started with `&`, a
  `setsid` child) is removed before the next one. Esc kills the command
  inside the container. The container is removed when the session closes.

A command takes about 5 ms of overhead in the warm container (measured at M22;
a container per command took ~370 ms). `HX_WARM=0` restores a container per
command.

<!-- run -->
```bash
hx doctor --json | python3 -c "import json,sys; d=json.load(sys.stdin); print([c['name'] for c in d['checks'] if c['name'] in ('host sandbox','docker')])"
```
<!-- expect: host sandbox -->

## What the host backend cannot promise

Named, not hidden; the escape suite reports each backend separately.

<!-- generated:host-gaps -->
- with HX_EGRESS=off: no network isolation -- policy can deny network COMMANDS, only a sandbox denies the CAPABILITY (M9: core/egress.py)
- with HX_EGRESS=off: bash runs with your uid and can reach any path the shell can reach; path scoping applies to the structured tools only
- on macOS RLIMIT_AS is unreliable and RLIMIT_NPROC is per-USER, so neither is set there -- a memory hog is bounded only by wall clock
<!-- /generated -->

Network for programs: `sandbox.egressAllow` lists hosts a command may reach
through hx's proxy (a project cannot add to it). Without it, `pip install`
and `curl` fail inside the sandbox, by design.
