# Adaptive Traffic Signal RL

SUMO/TraCI adaptive traffic signal control on the real **RESCO Cologne-1** and **Cologne-3** arterial networks using a topology-agnostic **Phase-Competing Deep Q-Network (`8 or 10 -> 64 ReLU -> 64 ReLU -> 1`)**.

🌐 **Live Interactive Showcase & SUMO Playback:** [https://apexq.github.io/adaptive-traffic-signal-rl/](https://apexq.github.io/adaptive-traffic-signal-rl/)

The primary benchmark environment is the 3-intersection **Cologne-3** corridor. Both Cologne-1 and Cologne-3 share one unified simulation, safety, and learning pipeline with **no PyTorch or Gymnasium runtime dependency**. Original v1 baseline artifacts remain preserved under `models/` and `results/` as well as in Git (`backup-main-v1-50eps` and `v1-50eps-legacy`).

## Cologne-3 coordination experiment

The browser compares six controllers on a synchronized 1,800-second SUMO recording
(seed 20001). The results panel switches between independent 1,800 and 3,600 second
runs on seeds 20001–20005. Waiting includes unfinished departed vehicles and travel
time covers completed trips. Each horizon uses its own remaining-time feature.

| Controller | Wait, 30 min (s) | Wait, 60 min (s) | Queue, 60 min (veh) | Trips, 60 min |
| --- | ---: | ---: | ---: | ---: |
| Fixed time | 32.69 | 29.37 | 15.42 | 2805.2 |
| Actuated | 37.03 | 31.01 | 13.49 | 2811.0 |
| Max-pressure | 12.66 | 19.38 | 5.75 | 2783.2 |
| Local DQN | 13.44 | 11.14 | 5.04 | 2821.6 |
| Hybrid graph | 13.07 | 11.01 | 4.86 | 2821.4 |
| Graph-DQN | 39.42 | 13.29 | 5.73 | 2815.6 |

Graph-DQN trained for 50 one-hour episodes with three validation seeds per episode.
Episode 28 achieved the highest validation completion rate (98.75%). The packaged
weights come from this episode. The run used SUMO 1.27.1 via libsumo and NumPy
for accelerated double-precision updates. The standard TraCI and Python commands
below use the same controller logic. Numerical differences can affect retraining.

The hybrid slightly reduced average waiting relative to local DQN at both horizons.
Learned Graph-DQN underperformed local DQN. At 30 minutes, seed 20002 reached
130.95 seconds of waiting with 347 vehicles still on the road. A standard TraCI
rerun reproduced that result. Both graph modes recorded zero collisions and
teleports. SUMO emitted some emergency braking warnings. In each horizon
Max-pressure recorded two vehicles involved in a collision and one teleport.

## Setup

- Python 3.10 or newer (verified on Python 3.13/3.14 on Windows).
- Eclipse SUMO with `sumo` and `netconvert` available via `SUMO_HOME/bin` or `PATH`.
- Use TraCI bundled with the installed SUMO version (`SUMO_HOME/tools`), or install `requirements.txt`.

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
$env:RUN_SUMO_TESTS = "1"
python -m unittest discover -s tests -v
python src/validate_system.py
```

The `validate_system.py` acceptance command runs three 120-second learner checks in memory and full-horizon simulations with baseline/untrained controllers. It writes only a validation report under `artifacts/v2/` and does not overwrite production models.

## Quick Launchers (`bat/`) & Interactive Web Showcase (`web/`)

Windows `.bat` launchers live under `bat/`:

| Script | Purpose |
| --- | --- |
| `bat/1_Sabit_Sureli_Fixed_Izle.bat` | Open SUMO GUI running `Fixed-Time` on Cologne-3 |
| `bat/2_Sensorlu_Actuated_Izle.bat` | Open SUMO GUI running `Actuated` on Cologne-3 |
| `bat/3_Max_Pressure_Izle.bat` | Open SUMO GUI running `Max-Pressure` on Cologne-3 |
| `bat/4_Akilli_DQN_RL_Izle.bat` | Open SUMO GUI running trained `DQN RL` on Cologne-3 |
| `bat/5_Tum_Modlari_Karsilastir_Tablo.bat` | Run the original 4 modes across 5 seeds and print comparison table |
| `bat/6_Sistem_Testlerini_Calistir.bat` | Run unit tests and SUMO integration suite |

To preview the static web showcase locally over HTTP (required for browser `fetch()`):

```powershell
# Double-click web/siteyi_baslat.bat, or run:
python -m http.server 8080 --directory web
```

The website ships with ready-to-play data. To rebuild the site after training,
use the selected weights in `models/graph_dqn_cologne3.json` and the training
log in `artifacts/v2/cologne3/graph/`. Generate both benchmark summaries first.

```powershell
python src/corridor3_runner.py compare-all --duration 1800
python src/corridor3_runner.py compare-all --duration 3600
python web/scripts/export_playback.py --duration 1800
```

## Signal coordination on Cologne-3

Run `bat/7_Graph_DQN_Izle.bat` for the SUMO GUI. The console lists directed links
and each decision where neighbour information changes the selected phase.
Phase numbers refer to the controller's green candidates. Run
`bat/8_Graph_DQN_Egitilmis_Izle.bat` for the learned Graph-DQN policy.
The web display shows cumulative corridor entries for both graph modes
and the number of changed choices for the hybrid.

```powershell
python src/corridor3_runner.py graph --headless --duration 1800
python src/corridor3_runner.py compare-graph --duration 300 --seeds 20001 20002 20003 20004 20005
```

The paired comparison runs the same local weights with and without coordination.
Per-seed results go to `artifacts/v2/cologne3/coordination/graph_comparison.csv`.
`graph_action_changes` compares both choices on the same observed state along
the coordinated trajectory. The separate local run can follow a different trajectory.

- `src/signal_graph.py` follows SUMO edge connections through unsignalled nodes up
  to the next signal. Cologne-3 has four directed arcs linking 360082, 360086 and
  the GS cluster. A single isolated signal receives two zeros per phase.
- Each tick records vehicles entering a corridor from a controlled approach.
  At a decision, the receiver uses the next TLS movement and counts moving
  vehicles (at least 1 m/s) within 15 seconds at current speed. The second
  message is the maximum lane occupancy on the receiving approach, sent back
  to phases feeding that corridor. It is a congestion proxy. Messages use
  one pre-action snapshot, with no simulated communication delay.
- `graph` uses the existing eight-input policy. For each candidate, let
  a = min(1, predicted arrivals / 8) and o = receiving occupancy in [0,1].
  The queue input becomes (queue + 0.25 × a) × (1 − o). The competing queue
  is recomputed. The 15-second window and 0.25 weight are heuristic choices.
  All original legal-action masks and clearance rules apply.
- `train-graph` learns from the original eight inputs plus a and o. It uses
  a separate feature schema, checkpoint and model directory. The learning
  objective remains local queue reduction. Use matching durations for training
  and evaluation. The following example starts a full experiment.
  The graph-dqn command loads the local best checkpoint when present and otherwise
  uses the packaged Cologne-3 policy. The six-mode benchmark uses packaged weights.

```powershell
python src/corridor3_runner.py train-graph --duration 3600 --episodes 50
python src/corridor3_runner.py graph-dqn --duration 3600 --headless
```

## Explicit Training and Resume

Run explicit 50-episode training from CLI when needed:

```powershell
python -u src/corridor3_runner.py train --episodes 50 --duration 3600
```

Rerun that command to resume from the last completed episode. Each episode is followed by greedy evaluation on three fixed validation seeds (`10001..10003`). Checkpoint selection ranks mean validation trip completion rate first, then mean queue and insertion delay. Exploration decays once per completed episode.

To start an isolated new experiment without overwriting existing checkpoints, pass a fresh `--output-dir`:

```powershell
python -u src/corridor3_runner.py train --output-dir artifacts/v2/cologne3-run2
```

`--reset` refuses to overwrite an existing checkpoint. A `training.lock` file blocks concurrent writers. Best inference models, resumable checkpoints, CSV logs, and manifests are stored under `artifacts/v2/<scenario>/` (ignored by Git) using atomic replacement.

## Evaluation and CLI Demos

```powershell
python src/corridor3_runner.py compare --duration 1800
python src/corridor3_runner.py fixed --headless --duration 3600
python src/corridor3_runner.py dqn
python src/generate_charts.py --directory artifacts/v2/cologne3
```

Comparison requires a compatible trained model and **never starts training**. DQN inference also fails explicitly if the model is missing or incompatible. Held-out test seeds are `20001..20005`; validation uses `10001..10003`; training episode `e` uses `100 + 13*e` (seed overlap is rejected). Model metadata validates duration/control settings and hashes the network and demand routes.

For Cologne-1, pass `--scenario cologne1` to `src/corridor3_runner.py`. The retained `src/evaluate.py train|compare` and `src/demo_gui.py` entry points also use the shared pipeline. `SumoTrafficEnv` exposes a custom five-return single-intersection API with phase features and `info['action_mask']` (not a `gymnasium.Env` adapter).

## Control and Learning Contract

- Discovers the active traffic-light program and all green phases dynamically from the SUMO network (no synthetic IDs or fixed two-direction assumptions).
- Every phase switch transitions **all currently green movements to yellow** (holding at least the successor yellow duration, minimum `3s`), followed by `1s` all-red clearance before activating the target phase. Direct green-to-red skips are prohibited.
- Enforced bounds per tick: major phases `10s..45s`, turn phases `4s..10s` (short green phases `<= 10s` in RESCO networks are classified as turn phases).
- Phase demand counts vehicles by their next TLS link rather than shared-lane totals. Turn phases become selectable at `>= 2` halted vehicles or `>= 25s` accumulated waiting (hard timing constraints always take precedence).
- Each local DQN candidate phase produces an 8-dimensional feature vector (`K x 8` input, variable `K`): normalized queue, vehicle count, clipped waiting, maximum competing normalized queue, active-phase indicator, major-phase indicator, normalized phase clock (negative during clearance), and remaining horizon fraction.
- Policy network (`8 or 10 -> 64 ReLU -> 64 ReLU -> 1`) scores each phase independently.
- Replay transitions complete at the next real decision boundary (`elapsed_seconds`), accumulating negative halted-vehicle reward normalized by `8 * incoming_lane_count * 5` across clearance and green intervals with duration-aware discounting (`gamma ** (elapsed_seconds / 5)`).
- Bellman targets use the masked legal-action maximum and terminate bootstrapping on both horizon end and natural traffic exhaustion.

## Measurements

Every simulation tick integrates queue vehicle-seconds and CO₂ (`mg/s * seconds`). `total_co2_kg` covers **all network lanes** (including internal lanes); `incoming_co2_kg` covers only signal approaches.

Tripinfo accounts for completed trips, unfinished departed vehicles, pending insertions, and loaded-but-undeparted entries. Observed waiting time includes unfinished departed vehicles; completed travel time is reported separately. Teleporting is disabled, and collision/teleport counts are explicitly tracked—any training or validation episode containing a collision or teleport is rejected from checkpoint selection.

## Synthetic Examples

`python src/build_networks.py` writes synthetic 1-intersection and 3-intersection networks to `nets/synthetic1/` and `nets/synthetic3/` without touching the real Cologne benchmark networks. Synthetic scenarios require their own trained models and experiment identities.
