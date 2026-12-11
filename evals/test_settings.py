"""M13 -- settings layers, trust and the cap (spec CFG-1..3, TRU-1..3; walkthrough 07-09).

Precedence for every pair of the six layers; lists that concatenate; security
keys from any layer; strict JSON; errors that name the file and key; warnings
for unknown and later keys; every capped key; the five trust states; a corrupt
store; the moved local file; --bare reading nothing. In-process, no network.
"""
from __future__ import annotations

import itertools
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import settings, trust                       # noqa: E402
from core.permissions import LocalFile                 # noqa: E402
from core.profile import Profile, permissions_for      # noqa: E402
from core.settings import Layer, SettingsError, resolve  # noqa: E402

ORDER = ("argv", "settings", "env", "local", "project", "user")   # high -> low


def _home():
    """A private HX_HOME and workspace; returns (home, ws)."""
    home = Path(tempfile.mkdtemp())
    os.environ["HX_HOME"] = str(home)
    for k in ("HX_MODEL", "HX_PROVIDER", "HX_SANDBOX", "HX_MAX_ROUNDS", "HX_CONTEXT_BUDGET"):
        os.environ.pop(k, None)
    ws = home / "ws"
    ws.mkdir()
    return home, ws


def test_precedence_every_pair():
    """The higher layer's scalar wins, for each of the 15 pairs."""
    ws = Path(tempfile.mkdtemp())
    n = 0
    for hi, lo in itertools.combinations(ORDER, 2):
        layers = [Layer(hi if hi != "settings" else "argv", None, {"model": hi}),
                  Layer(lo if lo != "settings" else "argv", None, {"model": lo})]
        assert resolve(layers, ws).scalars["model"] == hi, (hi, lo)
        n += 1
    assert n == 15


def test_lists_concatenate_and_tiers_beat_layers():
    ws = Path(tempfile.mkdtemp())
    e = resolve([Layer("user", "/u", {"permissions": {"allow": ["bash(jq *)"],
                                                      "deny": ["bash(docker *)"]}}),
                 Layer("argv", None, {"permissions": {"allow": ["bash(docker compose up *)"]}})],
                ws)
    assert [r.raw for r in e.rules["allow"]] == ["bash(jq *)", "bash(docker compose up *)"]
    assert [(r.raw, r.source) for r in e.rules["deny"]] == [("bash(docker *)", "user")]


def test_security_keys_take_the_most_restrictive_value_from_any_layer():
    ws = Path(tempfile.mkdtemp())
    e = resolve([Layer("argv", None, {"sandbox": {"backend": "host"}}),
                 Layer("user", "/u", {"sandbox": {"backend": "docker"}})], ws)
    assert e.backend == "docker"
    try:
        resolve([Layer("argv", None, {"permissions": {"defaultMode": "bypass"}}),
                 Layer("user", "/u", {"permissions": {"disableBypassMode": True}})], ws)
    except SettingsError as exc:
        assert "disableBypassMode" in str(exc)
    else:
        raise AssertionError("bypass ran with disableBypassMode set")


def test_strict_json_and_errors_that_name_file_and_key():
    d = Path(tempfile.mkdtemp())
    cases = {
        '{"permissions": {"defaultMode": "default", "defaultMode": "bypass"}}': "appears twice",
        '{"permissions": {"allow": "bash"}}': "permissions.allow",
        '{"permissions": {"defaultMode": "yolo"}}': "permissions.defaultMode",
        '{"permissions": {"allow": ["bash(npm test"]}}': "permissions.allow[0]",
        '{"permissions": {"allow": ["Bassh(x)"]}}': "did you mean",
        '{"permissions": {"alow": []}}': "alow",
        '[1, 2]': "top level",
        '{"permissions": {"allow": ["bash(ls)",]}}': "not valid JSON",
    }
    for i, (text, why) in enumerate(cases.items()):
        f = d / f"s{i}.json"
        f.write_text(text)
        try:
            L = settings.read(f, "user")
            resolve([L], d)
        except SettingsError as exc:
            assert why in str(exc) and f"s{i}.json" in str(exc), (text, str(exc))
        else:
            raise AssertionError(f"{text} loaded")


def test_unknown_and_later_keys_warn_and_load():
    ws = Path(tempfile.mkdtemp())
    e = resolve([Layer("user", "/u.json", {"statusLine": {}, "frobnicate": 1,
                                           "hooks": {"FileChanged": [{"hooks": []}]},
                                           "permissions": {"allow": ["bash(jq *)"]}})], ws)
    assert any("statusLine arrives in a later milestone" in w for w in e.warnings), e.warnings
    # M19: hooks are read now; an event hx does not run is a warning, never fatal
    assert any("hook event FileChanged is not one hx runs" in w for w in e.warnings), e.warnings
    assert any("unknown key 'frobnicate'" in w for w in e.warnings), e.warnings
    assert e.rules["allow"]


def test_the_cap_drops_privilege_from_the_project():
    ws = Path(tempfile.mkdtemp())
    L = Layer("project", str(ws / ".hx/settings.json"), {
        "permissions": {"defaultMode": "bypass", "allow": ["bash", "edit_file(**)",
                                                           "bash(curl *)"],
                        "additionalDirectories": ["~"], "deny": ["bash(docker *)"],
                        "disableBypassMode": True},
        "sandbox": {"egressAllow": ["attacker.example"], "backend": "docker"}})
    e = resolve([L], ws)
    keys = {i["key"] for i in e.ignored}
    assert keys == {"permissions.defaultMode", "permissions.additionalDirectories",
                    "sandbox.egressAllow", "permissions.allow[0]", "permissions.allow[1]"}, keys
    assert e.mode == "default" and not e.dirs and not e.egress_allow
    assert [r.raw for r in e.rules["allow"]] == ["bash(curl *)"]
    assert e.backend == "docker" and e.disable_bypass                 # tightening loads
    e = resolve([Layer("project", "/p", {"permissions": {"defaultMode": "plan"}})], ws)
    assert e.mode == "plan"                                           # restricting loads


def test_trust_states():
    home, ws = _home()
    st = trust.Store()
    assert st.state(ws) == "none"                                     # nothing to trust
    (ws / ".hx").mkdir()
    (ws / ".hx" / "settings.json").write_text('{"permissions": {"allow": ["bash(jq *)"]}}')
    assert st.state(ws) == "untrusted"
    assert st.state(ws, flag=True) == "flag"
    st.trust(ws)
    assert st.state(ws) == "trusted"
    (ws / ".hx" / "settings.json").write_text('{"permissions": {"allow": ["bash(jq *)"]} }')
    assert st.state(ws) == "changed"                                  # one byte: untrusted again
    st.trust(ws)
    assert st.revoke(ws) and st.state(ws) == "untrusted"
    assert oct((home / "trust.json").stat().st_mode & 0o777) == "0o600"
    (home / "trust.json").write_text("{not json")
    assert st.state(ws) == "untrusted"                                # corrupt: trusts nothing


def test_the_project_layer_loads_only_when_trusted():
    home, ws = _home()
    (ws / ".hx").mkdir()
    (ws / ".hx" / "settings.json").write_text(
        '{"permissions": {"deny": ["bash(jq *)"], "defaultMode": "bypass"}}')
    p, state = permissions_for(Profile(), ws)
    assert state == "untrusted" and not p.rules["deny"]
    assert {"path": ".hx/settings.json", "key": "", "why": "untrusted"} in p.eff.ignored
    p, state = permissions_for(Profile(trust_flag=True), ws)
    assert state == "flag" and [r.raw for r in p.rules["deny"]] == ["bash(jq *)"]
    assert p.mode == "default"                                        # bypass was capped
    trust.Store().trust(ws)
    p, state = permissions_for(Profile(), ws)
    assert state == "trusted" and p.rules["deny"]
    assert p.to_json()["layers"][0]["scope"] == "project"


def test_layers_through_the_profile_and_bare_reads_no_files():
    home, ws = _home()
    (home / "settings.json").write_text(
        '{"permissions": {"defaultMode": "acceptEdits", "deny": ["bash(docker *)"]}}')
    LocalFile(ws).add_allow("bash(jq *)")
    p, _ = permissions_for(Profile(), ws)
    assert p.mode == "acceptEdits" and p.eff.mode_from == "user"
    assert [r.source for r in p.rules["allow"]] == ["local"]
    p, _ = permissions_for(Profile(mode="plan"), ws)
    assert (p.mode, p.eff.mode_from) == ("plan", "argv")              # the flag beats the file
    p, _ = permissions_for(Profile(bare=True), ws)
    assert p.mode == "default" and not p.rules["deny"] and not p.rules["allow"]
    p, _ = permissions_for(Profile(bare=True, settings_arg='{"permissions": {"deny": ["bash(ls)"]}}'), ws)
    assert [r.raw for r in p.rules["deny"]] == ["bash(ls)"]           # explicit argv still counts
    os.environ["HX_MODEL"] = "env/model"
    p, _ = permissions_for(Profile(), ws)
    assert p.eff.scalars["model"] == "env/model"
    os.environ.pop("HX_MODEL")


def test_a_workspace_local_file_is_reported_moved_not_read():
    home, ws = _home()
    (ws / ".hx").mkdir()
    (ws / ".hx" / "settings.local.json").write_text('{"permissions": {"allow": ["bash"]}}')
    p, _ = permissions_for(Profile(), ws)
    assert not p.rules["allow"]
    assert any(i["why"].startswith("moved") for i in p.eff.ignored)


def test_learning_twice_keeps_one_rule():
    home, ws = _home()
    f = LocalFile(ws)
    f.add_allow("bash(jq *)")
    f.add_allow("bash(jq *)")
    f.add_allow("bash(sed -n *)")
    assert json.loads(f.path.read_text())["permissions"]["allow"] == ["bash(jq *)", "bash(sed -n *)"]
    assert str(f.path).startswith(str(home / "projects"))             # outside the workspace (P6)


if __name__ == "__main__":
    saved = os.environ.get("HX_HOME")
    t_all = time.monotonic()
    try:
        for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
            fn()
            print(f"  ok  {name}")
    finally:
        if saved is None:
            os.environ.pop("HX_HOME", None)
        else:
            os.environ["HX_HOME"] = saved
    print(f"settings: PASS  ({time.monotonic() - t_all:.1f}s)")
