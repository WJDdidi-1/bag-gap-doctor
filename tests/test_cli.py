"""CLI tests: exit codes, --json schema, --quiet, bad paths. Builds tiny real bags with rosbags."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from rosbags.rosbag2 import StoragePlugin, Writer
from rosbags.typesys import Stores, get_typestore

T0 = 1_000_000_000_000_000_000
MSG_TYPE = "std_msgs/msg/Empty"
RATES = {"/imu_100hz": 100.0, "/cam_30hz": 30.0, "/scan_10hz": 10.0, "/diag_2hz": 2.0}


def _timestamps(rate: float, duration_s: float):
    dt = 1.0 / rate
    return [T0 + int(k * dt * 1e9) for k in range(int(duration_s / dt))]


def write_bag(
    bag_dir: Path,
    plugin: StoragePlugin = StoragePlugin.SQLITE3,
    duration_s: float = 20.0,
    drop=None,
    empty: bool = False,
):
    """drop: (topic or None, start_s, end_s) deletes messages in the window for one topic or all."""
    # rosbags Writer only creates new bags: the target path must not exist yet
    if bag_dir.exists():
        shutil.rmtree(bag_dir)
    typestore = get_typestore(Stores.ROS2_HUMBLE)
    payload = typestore.serialize_cdr(typestore.types[MSG_TYPE](), MSG_TYPE)
    with Writer(bag_dir, version=9, storage_plugin=plugin) as w:
        conns = {tp: w.add_connection(tp, MSG_TYPE, typestore=typestore) for tp in RATES}
        if empty:
            return
        for tp, rate in RATES.items():
            for ts in _timestamps(rate, duration_s):
                if drop is not None:
                    topic, s, e = drop
                    in_window = T0 + int(s * 1e9) <= ts <= T0 + int(e * 1e9)
                    if in_window and topic in (None, tp):
                        continue
                w.write(conns[tp], ts, payload)


@pytest.fixture(scope="module")
def bags(tmp_path_factory):
    root = tmp_path_factory.mktemp("bags")
    out = {
        "normal": root / "normal",
        "loss": root / "loss",
        "bursty": root / "bursty",
        "loss_mcap": root / "loss_mcap",
        "empty": root / "empty",
        "not_a_bag": root / "not_a_bag",
        "bad_path": root / "does_not_exist",
    }
    write_bag(out["normal"])
    write_bag(out["loss"], drop=(None, 8.0, 13.0))
    write_bag(out["bursty"], drop=("/cam_30hz", 8.0, 13.0))
    write_bag(out["loss_mcap"], plugin=StoragePlugin.MCAP, drop=(None, 8.0, 13.0))
    write_bag(out["empty"], empty=True)
    out["not_a_bag"].mkdir()
    return out


def run(*args, env=None):
    cmd = [sys.executable, "-m", "bag_gap_doctor", *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=180, env=env)


def fresh_env(tmp_path: Path) -> dict:
    """A clean HOME and an empty MPLCONFIGDIR: Matplotlib has to build its font cache from scratch."""
    home = tmp_path / "home"
    mpl = tmp_path / "mplconfig"
    home.mkdir()
    mpl.mkdir()
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["MPLCONFIGDIR"] = str(mpl)
    return env


def test_exit_codes_are_fixed_constants():
    from bag_gap_doctor import cli

    assert (cli.EXIT_OK, cli.EXIT_FAIL, cli.EXIT_USAGE) == (0, 1, 2)


# --- exit code 0: nothing triggered -------------------------------------------------


def test_normal_exit0(bags):
    r = run("report", str(bags["normal"]))
    assert r.returncode == 0, r.stderr
    assert "Recorder-loss windows: 0 | Startup-quiet windows: 0 | Short-silence windows: 0 | Bursty-source gaps: 0" in r.stdout


def test_normal_exit0_with_fail_on(bags):
    for mode in ("loss", "any"):
        assert run("report", str(bags["normal"]), "--quiet", "--fail-on", mode).returncode == 0


def test_loss_without_fail_on_exits0(bags):
    assert run("report", str(bags["loss"]), "--quiet").returncode == 0


def test_empty_bag_is_readable_exit0(bags):
    r = run("report", str(bags["empty"]), "--json", "--quiet", "--fail-on", "any")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["summary"] == {
        "recorder_loss_windows": 0,
        "startup_quiet_windows": 0,
        "short_silence_windows": 0,
        "bursty_source_gaps": 0,
    }


# --- exit code 1: --fail-on condition met -------------------------------------------


def test_loss_exit1_with_fail_on_loss(bags):
    r = run("report", str(bags["loss"]), "--quiet", "--fail-on", "loss")
    assert r.returncode == 1, r.stderr


def test_loss_mcap_exit1_with_fail_on_loss(bags):
    assert run("report", str(bags["loss_mcap"]), "--quiet", "--fail-on", "loss").returncode == 1


def test_bursty_exit0_with_fail_on_loss_but_1_with_any(bags):
    assert run("report", str(bags["bursty"]), "--quiet", "--fail-on", "loss").returncode == 0
    assert run("report", str(bags["bursty"]), "--quiet", "--fail-on", "any").returncode == 1


def test_loss_exit1_with_fail_on_any(bags):
    assert run("report", str(bags["loss"]), "--quiet", "--fail-on", "any").returncode == 1


# --- exit code 2: usage error or unreadable bag --------------------------------------


def test_bad_path_exit2(bags):
    r = run("report", str(bags["bad_path"]), "--json")
    assert r.returncode == 2
    assert r.stdout == "" and "error" in r.stderr.lower()


def test_not_a_bag_exit2(bags):
    r = run("report", str(bags["not_a_bag"]))
    assert r.returncode == 2
    assert "error" in r.stderr.lower()


def test_bad_option_exit2(bags):
    assert run("report", str(bags["normal"]), "--fail-on", "everything").returncode == 2


def test_missing_subcommand_exit2():
    assert run().returncode == 2


def test_missing_bag_argument_exit2():
    assert run("report").returncode == 2


def test_fail_on_still_2_for_unreadable_bag(bags):
    assert run("report", str(bags["bad_path"]), "--fail-on", "any").returncode == 2


# --- --json structure ---------------------------------------------------------------


def test_json_schema_loss(bags):
    r = run("report", str(bags["loss"]), "--json", "--quiet")
    assert r.returncode == 0 and r.stderr == ""
    d = json.loads(r.stdout)  # stdout must be exactly one JSON document
    assert d["schema_version"] == 1
    assert d["summary"] == {
        "recorder_loss_windows": 1,
        "startup_quiet_windows": 0,
        "short_silence_windows": 0,
        "bursty_source_gaps": 0,
    }
    (w,) = d["windows"]
    for key in ("kind", "start_s", "end_s", "duration_s", "touches_split", "split_boundary_s", "topics"):
        assert key in w
    assert w["kind"] == "recorder_loss"
    assert sorted(w["topics"]) == sorted(RATES)
    assert w["start_s"] <= 8.0 and w["end_s"] >= 13.0
    assert w["touches_split"] is False
    assert d["active_topics"] == 4 and d["advertised_topics"] == 4 and d["message_count"] > 0
    assert d["thresholds"]["LOSS_QUIET_FRACTION"] == 0.8


def test_json_schema_bursty(bags):
    d = json.loads(run("report", str(bags["bursty"]), "--json", "--quiet").stdout)
    assert d["summary"] == {
        "recorder_loss_windows": 0,
        "startup_quiet_windows": 0,
        "short_silence_windows": 0,
        "bursty_source_gaps": 1,
    }
    (w,) = d["windows"]
    assert w["kind"] == "bursty_source" and w["topics"] == ["/cam_30hz"]
    assert w["touches_split"] is False


def test_json_storage_field(bags):
    assert json.loads(run("report", str(bags["loss"]), "--json", "--quiet").stdout)["storage"] == "sqlite3"
    assert json.loads(run("report", str(bags["loss_mcap"]), "--json", "--quiet").stdout)["storage"] == "mcap"


# --- --quiet ------------------------------------------------------------------------


def test_quiet_suppresses_table_and_status(bags, tmp_path):
    r = run("report", str(bags["loss"]), "--quiet", "--plot", str(tmp_path / "t.png"))
    assert r.returncode == 0
    assert r.stdout == "" and r.stderr == ""
    assert (tmp_path / "t.png").exists() and (tmp_path / "t.png").stat().st_size > 0


def test_not_quiet_prints_table_to_stdout(bags):
    r = run("report", str(bags["loss"]))
    assert "Recorder-loss windows: 1" in r.stdout and "Recorder-loss windows:" in r.stdout.splitlines()[-2]


def test_json_without_quiet_puts_table_on_stderr(bags):
    r = run("report", str(bags["loss"]), "--json")
    json.loads(r.stdout)  # stdout stays machine-readable
    assert "Recorder-loss windows: 1" in r.stderr


def test_console_script_entry_point(bags):
    exe = Path(sys.executable).with_name("bag-gap-doctor")
    if not exe.exists():  # pragma: no cover - only when the package is not installed
        pytest.skip("console script not installed")
    r = subprocess.run([str(exe), "report", str(bags["loss"]), "--quiet", "--fail-on", "loss"], capture_output=True, text=True)
    assert r.returncode == 1


# --- first run in a clean environment --------------------------------


def font_cache_built(mpl_dir: Path) -> bool:
    return any(p.name.startswith("fontlist-v") for p in mpl_dir.iterdir())


def test_quiet_plot_first_run_in_clean_env_has_empty_stderr(bags, tmp_path):
    """Matplotlib logs "building the font cache" on first use; --quiet must keep it off stderr."""
    env = fresh_env(tmp_path)
    png = tmp_path / "first.png"
    r = run("report", str(bags["loss"]), "--quiet", "--plot", str(png), env=env)
    assert r.returncode == 0, r.stderr
    assert r.stdout == "" and r.stderr == ""
    assert png.exists()
    assert font_cache_built(tmp_path / "mplconfig")  # the first-run path was really exercised


def test_json_plot_keeps_stdout_machine_readable(bags, tmp_path):
    # warm cache (session MPLCONFIGDIR): the cold-cache case is covered by the test above
    r = run("report", str(bags["loss"]), "--json", "--plot", str(tmp_path / "t.png"))
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["summary"]["recorder_loss_windows"] == 1  # stdout is one JSON document
    assert (tmp_path / "t.png").exists()


def test_quiet_still_reports_errors(bags):
    r = run("report", str(bags["bad_path"]), "--quiet", "--plot", "unused.png")
    assert r.returncode == 2
    assert "error" in r.stderr.lower()


def test_unwritable_plot_path_is_usage_error_not_fail_condition(bags, tmp_path):
    blocker = tmp_path / "not_a_directory"
    blocker.write_text("x")
    r = run("report", str(bags["loss"]), "--quiet", "--plot", str(blocker / "t.png"), "--fail-on", "loss")
    assert r.returncode == 2  # not 1: a PNG that could not be written is not a met fail-on condition
    assert "cannot write PNG" in r.stderr
