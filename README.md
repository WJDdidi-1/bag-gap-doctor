# bag-gap-doctor

Check a ROS 2 bag for missing data after recording, without a ROS 2 install.

`bag-gap-doctor report <bag>` reads a rosbag2 directory (sqlite3 `.db3` or `.mcap`, single- or
multi-file) and classifies every inter-message gap and multi-topic quiet window as:

- **`recorder_loss`** — several independent topics are silent over the same time window
  (at least 1 s by default and outside the startup period, see `startup_quiet`). The quiet
  window is at least three expected periods long for the topics that
  should have been publishing, and at least 80 % of those topics have no message inside it.
  This is the signature of the recorder dropping data (for example around a bag split), not
  of one noisy publisher.
- **`startup_quiet`** — a multi-topic quiet window during recording startup where at least
  80 % (`LOSS_QUIET_FRACTION`) of the window's expected-active topics have not yet emitted
  their first message by the end of the window.
- **`short_silence`** — a multi-topic quiet window after startup that is shorter than
  `--min-loss-duration` (1.0 s by default).
- **`bursty_source`** — a gap on one topic only, or a quiet window that does not meet the
  conditions above. Normal for event-driven or latched topics.

The output is a terminal table, a JSON document (`schema_version` 1) and an optional timeline
PNG. The exit code makes it usable in CI.

> **Status: early prototype.** The classifier is a heuristic whose thresholds were tuned on one
> 75-second bag and then frozen. It has been evaluated on synthetic bags and run on two small
> public recordings that have no ground truth. A `recorder_loss` label means "several topics are
> silent at the same time", which is consistent with the recorder dropping messages but does not
> prove it. Read *Limitations* before acting on a verdict.

## Install

Python 3.10 or newer. Bags are read with the pure-Python `rosbags` library, so no ROS 2
installation is needed.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install bag-gap-doctor
bag-gap-doctor --help
```

To run the tests or reproduce the evaluation below you need a checkout (the wheel does not ship
`tests/` or `bench/`; the source distribution includes `tests/`):

```bash
git clone https://github.com/WJDdidi-1/bag-gap-doctor && cd bag-gap-doctor
pip install -e ".[test]"
pytest    # 62 tests, about 25 s, because two of them build Matplotlib's font cache from scratch
```

From a source checkout you can also install the package directly with `pip install .`.

## Usage

```
bag-gap-doctor report <bag> [--json] [--plot out.png] [--quiet] [--min-loss-duration S] [--fail-on loss|any]
python -m bag_gap_doctor report <bag> ...   # same entry point
```

`<bag>` is a rosbag2 directory (with `metadata.yaml`) or a single `.db3` / `.mcap` file.

| Option | Effect |
|---|---|
| `--json` | Print the JSON report to stdout (nothing else is written to stdout) |
| `--plot OUT.png` | Write a timeline PNG: one row per topic, multi-topic windows shaded (`recorder_loss` red, `startup_quiet` slate, `short_silence` amber), split boundaries as dashed lines |
| `--quiet` | No table and no status lines. Matplotlib's one-time "building the font cache" notice is suppressed too; other warnings and all errors are still printed to stderr |
| `--min-loss-duration S` | Minimum duration in seconds (`> 0`, default `1.0`) for a post-startup multi-topic quiet window to be labelled `recorder_loss`; shorter ones are labelled `short_silence` |
| `--fail-on loss` | Exit 1 when at least one `recorder_loss` window is found |
| `--fail-on any` | Exit 1 when at least one `recorder_loss`, `startup_quiet`, `short_silence`, or `bursty_source` window is found |

Exit codes are fixed:

| Code | Meaning |
|---:|---|
| 0 | Nothing triggered: the bag was read and the `--fail-on` condition (if any) is not met |
| 1 | The `--fail-on` condition is met |
| 2 | Usage error, the bag cannot be read (missing path, not a rosbag2, corrupt storage), or the `--plot` PNG cannot be written |

An empty bag (readable, no messages) is not an error: it exits 0 with zero windows and
`duration_s` 0.

The first `--plot` run in a new HOME or `MPLCONFIGDIR` builds Matplotlib's font cache, which
takes a few seconds. Without `--quiet` Matplotlib prints a one-line notice about it on stderr.

Without `--json` the table goes to stdout. With `--json` the table goes to stderr, so that
`bag-gap-doctor report bag --json | jq .summary` works; add `--quiet` to silence it.

### JSON

Excerpt of a real report. The full document also has `tool` (`name`, `version`), `bag_dir`,
`storage` (`sqlite3` or `mcap`), `duration_s`, `message_count`, `advertised_topics`,
`active_topics`, `min_loss_duration_s` and `thresholds` (the detection constants listed under
*How it works*, except `CORE_EDGE_DT_MULT`); `windows` and `topics` are cut here:

```json
{
  "schema_version": 1,
  "min_loss_duration_s": 1.0,
  "summary": {"recorder_loss_windows": 1, "startup_quiet_windows": 0, "short_silence_windows": 0, "bursty_source_gaps": 5},
  "split_boundaries_s": [],
  "windows": [
    {"kind": "recorder_loss", "start_s": 57.059299, "end_s": 59.0836, "duration_s": 2.024302,
     "touches_split": false, "split_boundary_s": null,
     "topics": ["/audio/signals_f", "/crazyflie/motors", "/geometry/pose_raw"],
     "expected_active_topics": 2, "quiet_expected_active_topics": 2,
     "in_startup": false, "below_min_loss_duration": false},
    {"kind": "bursty_source", "start_s": 4.512397, "end_s": 5.052357, "duration_s": 0.53996,
     "touches_split": false, "split_boundary_s": null, "topics": ["/crazyflie/motors"]}
  ],
  "topics": [{"topic": "/crazyflie/motors", "msg_count": 626, "expected_dt_s": 0.103004,
              "gap_threshold_s": 0.309011, "raw_gap_count": 2, "recorder_loss_count": 1,
              "startup_quiet_count": 0, "short_silence_count": 0, "bursty_gap_count": 1}]
}
```

Every entry in `windows` has `kind` (`recorder_loss`, `startup_quiet`, `short_silence`, or
`bursty_source`), `start_s`, `end_s`, `touches_split`, `split_boundary_s` and `topics`. Times
are seconds since the first message in the bag. `recorder_loss`, `startup_quiet`, and
`short_silence` entries add `expected_active_topics`, `quiet_expected_active_topics`,
`in_startup` and `below_min_loss_duration`. Per-topic raw gaps overlapping `startup_quiet` or
`short_silence` windows are counted in `startup_quiet_count` / `short_silence_count` rather
than `bursty_gap_count`.

## Sample: a public recording

The `hover6` bag is a 64-second Crazyflie hover recording from the public
[`LCAV/audio-localization-dataset`](https://github.com/LCAV/audio-localization-dataset) (CC0-1.0).
A sparse checkout takes a few seconds:

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/LCAV/audio-localization-dataset
cd audio-localization-dataset && git sparse-checkout set 2021_11_23_demo/hover6
bag-gap-doctor report 2021_11_23_demo/hover6
```

```
Bag: 2021_11_23_demo/hover6 (duration=64.48s, topics=4/4 active, splits=0)
Recorder-loss windows: 1 | Bursty-source gaps: 5

Topic                                Msgs    ExpDt   Thresh  Raw Loss Bursty
----------------------------------------------------------------------------
/audio/signals_f                       72   0.896s   2.687s    1    1      0
/crazyflie/motors                     626   0.103s   0.309s    2    1      1
/crazyflie/status                      64   1.008s   3.023s    0    0      0
/geometry/pose_raw                   6197   0.013s   0.080s    5    1      4

Recorder-loss windows:
  [57.059s .. 59.084s] dur=2.024s quiet=2/2 topics=['/audio/signals_f', '/crazyflie/motors', '/geometry/pose_raw']
```

Three topics have no message for about two seconds, 5.4 s before the end of the bag. From the
bag alone this cannot be told apart from the motors and pose stream genuinely stopping.
`quiet=2/2` counts only the topics that were expected to be active in the window: the audio
topic publishes about once per 0.9 s, longer than a third of the window, so it is not counted
(see *How it works*, step 4).

### Reading the result

A `recorder_loss` window is a pointer, not a verdict. To check it, look at the bag around that
time in a plot tool, see whether the window touches a file split (`touches_split` in the JSON;
the table marks such a window with `[SPLIT@…]`), and compare with whatever the recorder itself
logged for that period.

A synthetic example: a 3-minute, 6-topic, 3-file bag with a 10-second window removed from all
topics across the second split, run with `--fail-on loss` (exit code 1). The same bag as a
timeline (`--plot`): gaps in red on every affected topic row, the two file boundaries as dashed
vertical lines.

![timeline of a synthetic bag with a 10 s recorder-loss window across a split](https://raw.githubusercontent.com/WJDdidi-1/bag-gap-doctor/main/docs/synth_sqlite3_10s_split.png)

## How it works

Per topic, using receive timestamps:

1. Inter-message intervals `dts`; `med = median(dts)`, `mad = median(|dts - med|)`,
   `count_dt = duration / count`.
2. `expected_dt = max(med + 3 * mad, count_dt)`; a raw gap is an interval longer than
   `max(0.08 s, 3 * expected_dt)`.
3. The gap start/end events of all topics are swept; every interval in which at least 2 topics
   are in a raw gap at the same time is a candidate quiet window (shorter than 0.08 s:
   dropped; touching the previous one: merged).
4. For a merged window `[s, e]` of duration `dur`: `exp_active` = topics with at least 10
   messages and `dur >= 3 * expected_dt`; `quiet_exp` = those with no message inside `(s, e)`.
5. A candidate window `[win_s, win_e]` passes the multi-topic silence predicate iff at least 2
   topics are in a raw gap over it, `len(exp_active) >= 2`, `quiet_exp >= 2` and
   `quiet_exp / len(exp_active) >= 0.8`. If a merged window `[s, e]` fails that predicate, its
   unmerged constant-active-set sub-windows (`>= 0.08 s`) are checked with the same predicate
   (longest first), provided both trimmed edges `(cs - s)` and `(e - ce)` lie within
   `CORE_EDGE_DT_MULT * max(expected_dt)` (`1.5 * max(expected_dt)` over the merged
   window's quiet topics); only the longest passing core is taken. The reported window is
   the passing core sub-window, so its start and end may differ from any individual
   topic's raw gap. Passing windows are then split into three classes:
   - **`startup_quiet`**: at least 80 % (`LOSS_QUIET_FRACTION`) of `exp_active` topics have
     their first message at `first_rel_ts >= win_e` (an exact timestamp check, not a
     fixed-second cutoff).
   - **`short_silence`**: not in startup, and `win_e - win_s < --min-loss-duration` (`1.0 s`
     by default; windows shorter than 1 s are not labelled `recorder_loss` by default).
   - **`recorder_loss`**: not in startup and `win_e - win_s >= --min-loss-duration`.
   Otherwise every raw gap in it is **`bursty_source`** (per-topic raw gaps overlapping
   `recorder_loss`, `short_silence`, or `startup_quiet` are counted once in that priority
   order rather than in `bursty_gap_count`).
6. Multi-topic windows are marked `touches_split` when a file boundary from `metadata.yaml`
   lies within 0.5 s of the merged candidate window `[s, e]`.

The seven detection constants (`MIN_GAP_S = 0.08`, `RATE_MULT = 3.0`, `MAD_MULT = 3.0`,
`EXP_ACTIVE_MIN_COUNT = 10`, `EXP_ACTIVE_MULT = 3.0`, `LOSS_QUIET_FRACTION = 0.8`,
`SPLIT_TOLERANCE_S = 0.5`) were set on one bag in the first round and have not been changed
since. `CORE_EDGE_DT_MULT = 1.5` guards the sub-window check, and `MIN_LOSS_DURATION_S = 1.0`
sets the default minimum duration for `recorder_loss` (overridable via `--min-loss-duration`).
`MIN_LOSS_DURATION_S` is reported under `thresholds` in the JSON output; `CORE_EDGE_DT_MULT`
is not.

## Evaluation

**Synthetic regression set (49 bags).** 36 bags have an injected gap across several topics, 8 a
pause on a single topic, and 5 are untouched. Because the single 3-topic miss in the earlier
evaluation was used to design the sub-window check, this 49-bag set is now a regression set
rather than a held-out set:

- 30 of the 30 injected cross-topic gaps of 1 s or longer were labelled `recorder_loss`,
  and all six 0.5-second gaps were labelled `short_silence` (`0/6` `recorder_loss` under the
  default `1.0 s` threshold, vs `6/6` in 0.3.0).
- None of the 5 untouched bags and none of the 8 single-topic-pause bags produced a
  `recorder_loss`. In those 13 bags the generator did not overlap the natural pauses of
  different topics.
- 17 of the 49 bags were also written as MCAP and gave identical results.

To reproduce the 49-bag regression numbers, run from a checkout (writes 49 bags into
`work/heldout`; the ground-truth manifest is written before any bag is generated):

```bash
python bench/heldout_gen.py work/heldout 3
python bench/heldout_eval.py work/heldout out.json
```

**Adversarial synthetic set (36 bags).** A second generator (`bench/heldout_gen2.py`) adds
overlapping natural pauses (`>= 1 s`), slow+fast topic mixes, 2/3/4+ topic counts, and
`0.3–0.9 s` short gaps:

- `>= 1 s` cross-topic recall: 20/20 (3/3 on 2-topic bags, 9/9 on 3-topic bags including
  split-spanning and slow+fast cases, 8/8 on 4+ topic bags; baseline before the fix was
  18/20, with 7/9 on 3-topic bags). Short `0.3–0.9 s` gaps labelled `recorder_loss`: 1/4
  (0.25, vs 3/4 in 0.3.0 — only the 0.9 s case whose actual inter-message silence spans
  `>= 1.0 s` stays `recorder_loss`; the others are labelled `short_silence`).
- False positives (`recorder_loss` on negative bags): 0/4 on 2-of-N overlapping natural
  pauses, 2/4 on `>= 3`-of-N overlapping natural pauses (both 3-of-3 simultaneous pauses,
  vs 1/4 before the fix; 0/2 on 3-of-5), and 0/4 on single-topic pauses.

```bash
python bench/heldout_gen2.py work/heldout2 6
python bench/heldout_eval2.py work/heldout2 out2.json
```

**Extra negative group (9 bags in `bench/heldout_gen2.py`, reported separately under
`extra_negatives`).** Tests edge cases of overlapping natural pauses:

| Scenario | Cases | Baseline (`e686acc`) FP | Current FP | Notes |
|---|---:|---:|---:|---|
| 2-of-3 natural pause + `< 1.2 Hz` slow topic | 3 | 3/3 | 3/3 | Slow topic has `dur < 3 * expected_dt`, excluded from `exp_active` (2/2 = 1.0) |
| 2-of-N natural pause staggered `0.5–1.0 s` | 2 | 0/2 | 0/2 | Active topic keeps publishing |
| 3-of-3 natural pause staggered `< 0.08 s` | 2 | 2/2 | 2/2 | All expected-active topics simultaneously quiet |
| 4-of-5 natural pause | 2 | 2/2 | 2/2 | `4/5 = 0.8 >= LOSS_QUIET_FRACTION` |

**Real recordings.** Untouched bags have no ground truth, so only the labels are reported;
injected losses have known truth. 28 public ROS 2 sqlite3 bags from four Zenodo records
(CC-BY-4.0) were used in three groups: drone-swarm recordings with about 200 advertised
topics, a Segway robot with 17 topics, a vineyard lidar run with 8–10 topics and two small
mobile-robot bags. On 0.3.0, 12 of the 13 drone bags reported a `recorder_loss` window of
about 2–10.5 s that starts within the first second, when only about 1–4 % of the expected-active
topics had published anything, and several bags reported ~0.1 s two-topic windows.

| Group | Bags | Untouched bags, default parameters | Injected all-topic losses reported as `recorder_loss` |
|---|---:|---|---|
| Design set (regression) | 8 | 0 `recorder_loss` (0.3.0: 23), 6 `startup_quiet`, 17 `short_silence` | 48/48 (16 each at 10 s, 3 s, 1 s) |
| Bags inspected while the rule was designed (regression) | 14 | 0 (0.3.0: 11), 10 `startup_quiet`, 1 `short_silence` | 36/36 on 6 bags (12 per duration) |
| Held out: not opened before the rule was frozen | 6 | 0 (0.3.0: 1), 1 `startup_quiet` | 36/36 (12 per duration) |

- Sources: Zenodo records [17649537](https://zenodo.org/records/17649537)
  (`Experiment_1.zip`), [23243295](https://zenodo.org/records/23243295)
  (`real_3drone_panel_failure_rosbags.zip`, `real_3drone_coverage_rosbags.zip`,
  `real_3drone_compound_failure_rosbags.zip`), [7850045](https://zenodo.org/records/7850045)
  (`Qta_seixo_Lidar_bags.zip`) and [17451699](https://zenodo.org/records/17451699)
  (`rosbag2_20_08_2025-1.zip`).
- Injections: in a copy of the bag, every message of every topic inside one window (10 s, 3 s
  or 1 s; the middle of the recording and 20 % from its start) is deleted. The loss counts as
  reported when a `recorder_loss` window covers at least half of the injected window and is at
  most three times as long.
- The startup rule was revised after the design set showed that the first wording ("any
  expected-active topic not yet started") also hid real losses: under that wording only 29 of
  the 48 injected losses were still reported, because event-driven topics in these recordings
  first publish tens of seconds in. The design set and the 14 inspected bags are therefore
  regression sets, not held-out sets; the 6 held-out bags were run once, after the rule was
  frozen.
- To reproduce, download the archives and run `python bench/real_untouched.py <executable>
  <bag>...` and `python bench/real_inject.py <bag> <tmp_dir> <executable>`.

**Speed.** A bag with 71,200 messages was analysed in about 0.1 s on the developer's machine
(Apple Silicon).

## Limitations

- **Tuned on a small sample.** The thresholds were set on one 75-second public bag and then
  frozen; they were not derived from a corpus.
- **Synthetic validation follows the detector's assumptions.** The synthetic bags are built
  from periodic timers with Gaussian jitter and from holes cut out of them, which is exactly
  the pattern the rules look for. Scores on them are optimistic for real recordings.
- **`recorder_loss` is a heuristic.** Simultaneous silence of several topics is consistent with
  the recorder dropping messages, but it cannot prove that the loss happened on the recording
  side. A driver that stops several sensors at once, a robot powering down, or a source clock
  jump produces the same signature.
- **Overlapping natural pauses look like recorder loss.** When all (or >= 80% of)
  expected-active topics genuinely stop publishing over the same window (for example 3-of-3
  simultaneous pauses, 4-of-5 pauses where `4/5 = 0.8`, or 2-of-3 pauses where a slow
  `< 1.2 Hz` third topic has `dur < 3 * expected_dt` and is excluded from `exp_active`),
  the bag holds the same trace as a recorder drop and one `recorder_loss` window is
  reported. In `heldout_gen2.py`, 2-of-N with a fast active topic (0/4 main, 0/2 staggered
  `0.5–1.0 s`) and 3-of-5 (0/2) produced 0 false positives, while the `>= 80%`
  `exp_active` cases above still trigger by design.
- **At most one core sub-window per merged window.** If two separate true losses lie inside
  a single merged candidate window separated by only a few messages, the sub-window check
  reports only the longest passing core and does not split out a second shorter one.
- **Startup quiet periods and brief (~0.1 s) coincidental silences.** On real recordings,
  two false-positive paths appeared: quiet periods at the start of a recording before all
  topics begin publishing, and brief ~0.1 s coincidental silences across two topics. They are
  now separated as `startup_quiet` and `short_silence` (`< 1.0 s` by default). Two startup
  limitations remain: (a) when `>= 80%` of expected-active topics have not yet started, a
  true loss during that period is also labelled `startup_quiet` (which cannot distinguish
  recorder loss from drivers not yet publishing); and (b) a quiet window in which fewer than
  80 % of the expected-active topics are unstarted is still a `recorder_loss` candidate,
  however early it is in the recording. So in recordings with fewer than 10 expected-active
  topics and at least 2 topics already publishing, the startup quiet stretch always stays
  `recorder_loss`.
- **A 4-topic loss with only three topics lined up is still missed** when all four topics are
  expected-active. The core sub-window must be quiet on `>= 80%` of the expected-active
  topics, and `3/4 = 0.75` falls short; the drop is then not reported as `recorder_loss`.
- **Core sub-windows trimmed more than `1.5 * max(expected_dt)` from a merged edge are missed.**
  If a true loss's core lies more than `1.5 *` the slowest merged-window quiet topic's period
  away from either end of the merged candidate window, it is not reported. Observed cases
  include a ~1 s fast-topic true loss nested inside two slow topics' longer natural pauses,
  and two adjacent ~1 s fast-topic true losses inside one merged window with slow topics
  (neither loss is reported).
- **2-topic natural pause + 3rd-topic long inter-arrival is narrowed, not eliminated.**
  When two fast topics pause naturally and a third slower topic happens to have a single
  long inter-arrival inside that pause, the sub-window check still reports `recorder_loss`
  if that long inter-arrival starts within `1.5 *` the slow topic's period of the merged
  window edge (e.g. a ~5.8 s reported window when a 1 Hz topic's gap starts within 1.5 s
  of the edge), while starting further inside is not reported.
- **Single-topic pauses are never `recorder_loss`** by design; a quiet topic is reported as
  `bursty_source` whether the source or the recorder is at fault.
- **Not tested on long real recordings**, on compressed bags, on ROS 1 bags, or on
  serialization formats other than CDR.
- **Heavy topics are not handled.** Images, point clouds and other high-payload topics are
  read like any other topic (only timestamps are used), but their bursty, lossy publishing is
  not modelled, and no `rosbag2` cache or queue statistics are available after the fact.
- **Timestamps only.** No message content, no header stamps, no publish-time comparison.

## Related tools

Checked on 2026-12-24:

Among post-recording tools, three recent (December 2026) repositories also inspect timing gaps:

- **`bagwatch`** ([`subhapradeep/bagwatch`](https://github.com/subhapradeep/bagwatch), MIT):
  streams an MCAP once and merges 3+ simultaneous `sensor_freeze` alerts within 150 ms into one
  `system_hitch` ("likely CPU/sim/recorder pause"); MCAP only, not on PyPI.
- **`robot_bagcheck`** ([`PhysicalFleet/robot_bagcheck`](https://github.com/PhysicalFleet/robot_bagcheck),
  Apache-2.0): checks sqlite3 and MCAP bags and separates whole-recording silences of 2 s or
  more ("The recorder or the whole system stalled") from per-topic "sensor dropouts"; not on PyPI.
- **`bagstrata`** ([`hemalnakum011-lang/bagstrata`](https://github.com/hemalnakum011-lang/bagstrata),
  MIT): checks sqlite3 and uncompressed MCAP against a declarative timing profile, reporting
  `shared_gap` where two or more topics' gaps overlap and explicitly declining to name a cause;
  not on PyPI.

The four tools originally checked (2026-12-22) do not attribute gaps after recording:

- **Foxglove**'s Plot panel draws topic fields over time; where an array index is absent from a
  message, the line breaks ([Plot panel docs](https://docs.foxglove.dev/docs/visualization/panels/plot)).
- **PlotJuggler** has a `Samples Counter` filter that shows gaps in a series as notches; a
  "drop detector" request ([#1113](https://github.com/facontidavide/PlotJuggler/issues/1113))
  was closed after that suggestion.
- **rosbag2** reports message loss only at record time, through the writer callbacks added in
  [PR #2039](https://github.com/ros2/rosbag2/pull/2039); the reporting of loss in metadata or
  the CLI asked for in [#2007](https://github.com/ros2/rosbag2/issues/2007) is still open, and
  so is [#2108](https://github.com/ros2/rosbag2/issues/2108) (data silently skipped around large
  splits). `ros2 bag info` prints metadata only.
- **[`MOLAorg/rosbag_timing_inspector`](https://github.com/MOLAorg/rosbag_timing_inspector)**
  plots per-topic timing and interval statistics but needs ROS 2.

`bag-gap-doctor` adds the install-free classification step: one cross-topic pass that labels
each gap `recorder_loss` or `bursty_source`, with an exit code for CI. It does not replace the
plot tools for exploring a bag.

## Contributing

Issues and pull requests are welcome. Bug reports are most useful with the `--json` output of
the bag (it contains topic names and timestamps only, no message content).

The code was written by AI coding agents under the direction of the repository owner, with
implementation and review split between different agents.

## License

[MIT](https://github.com/WJDdidi-1/bag-gap-doctor/blob/main/LICENSE)
