"""Correctness-first RESCO runner. Training is always explicitly requested."""
import argparse
import csv
import json
import math
from pathlib import Path
import statistics
import tempfile
import time
import uuid

from baselines import select_baseline
from env import TrafficSimulation, tripinfo_metrics
from rl_agent import DQNAgent
from runtime import atomic_json, FEATURE_DIM
from signal_graph import GRAPH_SCHEMA, SignalGraph, coordinated_action

BASE_DIR = Path(__file__).resolve().parent.parent
SUMOCFG_C3 = BASE_DIR / "nets" / "cologne3" / "cologne3.sumocfg"
ARTIFACT_DIR = BASE_DIR / "artifacts" / "v2"
MODEL_PATH = ARTIFACT_DIR / "cologne3" / "best_model.json"
CKPT_PATH = ARTIFACT_DIR / "cologne3" / "training_checkpoint.json"
RESULTS_DIR = ARTIFACT_DIR / "cologne3"
VALIDATION_SEEDS = (10001, 10002, 10003)
TEST_SEEDS = (20001, 20002, 20003, 20004, 20005)
LOCAL_MODES = ("fixed", "actuated", "maxpressure", "dqn")
ALL_MODES = LOCAL_MODES + ("graph", "graph-dqn")
GRAPH_MODEL = BASE_DIR / "models" / "graph_dqn_cologne3.json"


def write_csv(path, rows):
    if not rows:
        return
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


class RealNetworkSimulation:
    def __init__(self, sumocfg_path=SUMOCFG_C3, mode="dqn", use_gui=False,
                 seed=42, sim_duration=3600, agent=None, train_mode=False,
                 model_path=None):
        if mode not in ALL_MODES:
            raise ValueError(f"Unknown controller: {mode}")
        if train_mode and mode not in ("dqn", "graph-dqn"):
            raise ValueError("Only DQN supports training")
        self.engine = TrafficSimulation(sumocfg_path, use_gui, seed, sim_duration, finite_horizon=True)
        self.mode, self.train_mode = mode, train_mode
        self.engine.baseline_mode = mode
        self.agent = agent
        self.learned_graph = mode == "graph-dqn"
        if self.learned_graph:
            self.engine.graph_protection = True
            self.engine.identity["feature_schema"] = GRAPH_SCHEMA
        if mode in ("dqn", "graph", "graph-dqn"):
            if agent is None:
                self.agent = DQNAgent(seed=seed, in_dim=FEATURE_DIM + (2 if self.learned_graph else 0))
                self.agent.metadata = self.engine.identity
                if not train_mode:
                    if model_path:
                        path = Path(model_path)
                        if not path.exists():
                            raise FileNotFoundError(f"Specified model not found at {path}")
                    else:
                        default_v2 = ARTIFACT_DIR / Path(sumocfg_path).stem / "best_model.json"
                        fallback = BASE_DIR / "models" / "dqn_cologne3_trained.json"
                        if self.learned_graph:
                            path = default_v2.parent / "graph-v3" / "best_model.json"
                            if not path.exists() and Path(sumocfg_path).resolve() == SUMOCFG_C3.resolve():
                                path = GRAPH_MODEL
                        elif default_v2.exists():
                            path = default_v2
                        elif fallback.exists():
                            path = fallback
                        else:
                            raise FileNotFoundError(f"No v2 model at {default_v2}; training must be started explicitly")
                    self.agent.load(path)
            elif agent.metadata and agent.metadata != self.engine.identity:
                raise ValueError("Agent scenario/control metadata mismatch")
            else:
                self.agent.metadata = self.engine.identity
        self.transition_count = 0

    def run(self, tripinfo_path=None, verbose=True, on_step=None, **progress):
        pending = {}
        loss_sum, updates, ep_reward = 0.0, 0, 0.0
        # Unique per-run path even when the caller does not need tripinfo files.
        with tempfile.TemporaryDirectory(prefix="traffic-rl-") as temp:
            output = Path(tripinfo_path) if tripinfo_path else Path(temp) / "trips.xml"
            try:
                self.engine.reset(tripinfo_path=output)
                graph = SignalGraph(self.engine) if self.mode in ("graph", "graph-dqn") else None
                if graph and verbose:
                    for source, target, first in sorted(graph.paths):
                        print(f"{source} -> {target} via {first}", flush=True)
                self.transition_count = 0
                last_report = -60.0
                while not (self.engine.terminated or self.engine.truncated):
                    ready = [tl for tl in self.engine.tl_ids if self.engine.ready(tl)]
                    if graph and ready:
                        messages = graph.snapshot(self.engine)
                    for tl in ready:
                        features, mask = self.engine.observe(tl)
                        if self.learned_graph:
                            features = [row + list(msg) for row, msg in zip(features, messages[tl], strict=True)]
                        if tl in pending:
                            old = pending.pop(tl)
                            self.agent.store_transition(old["features"], old["action"], old["reward"],
                                features, False, mask, False, old["duration"])
                            loss_sum += self.agent.update()
                            updates += 1
                            self.transition_count += 1
                        if self.mode == "graph":
                            action = coordinated_action(self.agent, features, mask, messages[tl])
                            local = self.agent.select_action(features, mask, evaluate=True)
                            if action != local:
                                graph.changes += 1
                                if verbose:
                                    now = self.engine.conn.simulation.getTime() - self.engine.start_time
                                    print(f"t={now:.1f}s TLS={tl} local={local} graph={action} "
                                          f"phase signals (arrivals, occupancy)={messages[tl]}", flush=True)
                        elif self.mode in ("dqn", "graph-dqn"):
                            action = self.agent.select_action(features, mask, evaluate=not self.train_mode)
                        else:
                            # Sequential baselines must serve their next phase even if empty.
                            state = self.engine.state[tl]
                            lower, upper = self.engine.bounds(tl)
                            mask = [True] * len(features)
                            if state["elapsed"] < lower - 1e-9:
                                mask = [i == state["active"] for i in range(len(features))]
                            elif state["elapsed"] >= upper - 1e-9:
                                mask[state["active"]] = False
                            action = select_baseline(self.engine, tl, self.mode, features, mask)
                        self.engine.apply(tl, action, demand_mask=self.mode in ("dqn", "graph", "graph-dqn"))
                        if self.train_mode:
                            pending[tl] = dict(features=features, action=action, reward=0.0, duration=0.0)
                    self.engine.tick()
                    if graph:
                        graph.track(self.engine.conn)
                    if on_step is not None:
                        on_step(self.engine, graph)
                    for tl, old in pending.items():
                        lanes = max(1, len(self.engine.topology[tl]["lanes"]))
                        reward = -self.engine.last_queues[tl] * self.engine.dt / (8 * lanes * 5)
                        old["reward"] += self.agent.gamma ** (old["duration"] / 5) * reward
                        old["duration"] += self.engine.dt
                        ep_reward += reward
                    elapsed = self.engine.conn.simulation.getTime() - self.engine.start_time
                    if verbose and elapsed - last_report >= 60:
                        print(f"{self.mode}: {elapsed:.0f}/{self.engine.sim_duration:.0f}s, "
                              f"queue={sum(self.engine.last_queues.values())}", flush=True)
                        last_report = elapsed
                if pending and self.learned_graph:
                    messages = graph.snapshot(self.engine)
                for tl, old in pending.items():
                    features, mask = self.engine.observe(tl)
                    if self.learned_graph:
                        features = [row + list(msg) for row, msg in zip(features, messages[tl], strict=True)]
                    self.agent.store_transition(old["features"], old["action"], old["reward"],
                        features, self.engine.terminated, mask, self.engine.truncated, old["duration"])
                    loss_sum += self.agent.update()
                    updates += 1
                    self.transition_count += 1
                metrics = self.engine.metrics()
                if graph:
                    metrics["graph_departures"] = graph.sent
                    if self.mode == "graph":
                        metrics["graph_action_changes"] = graph.changes
            finally:
                self.engine.close()
            metrics.update(tripinfo_metrics(output))
            metrics.update(mode=self.mode, seed=self.engine.seed,
                           ep_reward=ep_reward, avg_loss=loss_sum / max(1, updates),
                           transitions=self.transition_count)
            return metrics


def validation_score(agent, config, duration, seeds=VALIDATION_SEEDS):
    mode = "graph-dqn" if agent.metadata.get("feature_schema") == GRAPH_SCHEMA else "dqn"
    rows = [RealNetworkSimulation(config, agent=agent, seed=seed, mode=mode,
                                 sim_duration=duration).run(verbose=False) for seed in seeds]
    if mode != "graph-dqn" and any(r["collisions"] or r["teleports"] for r in rows):
        raise RuntimeError("Validation contains collisions/teleports; inspect the scenario")
    for row in rows:
        demand = row["completed_trips"] + row["unfinished_trips"] + row["undeparted_trips"]
        row["completion_rate"] = row["completed_trips"] / demand if demand else 0.0
    score = (-statistics.mean(r["completion_rate"] for r in rows),
             statistics.mean(r["selection_cost"] for r in rows))
    return score, rows


def train_dqn_checkpointed(total_episodes=50, sim_duration=3600, reset_ckpt=False,
                          sumocfg_path=SUMOCFG_C3, output_dir=None,
                          validation_seeds=VALIDATION_SEEDS, graph=False):
    if total_episodes <= 0 or not validation_seeds:
        raise ValueError("Positive episode count and validation seeds required")
    training_seeds = {100 + ep * 13 for ep in range(1, total_episodes + 1)}
    if (training_seeds.intersection(validation_seeds) or training_seeds.intersection(TEST_SEEDS)
            or set(validation_seeds).intersection(TEST_SEEDS)):
        raise ValueError("Training, validation and test seeds must be disjoint")
    directory = Path(output_dir) if output_dir else ARTIFACT_DIR / Path(sumocfg_path).stem
    if graph and not output_dir:
        directory = directory / "graph-v3"
    directory.mkdir(parents=True, exist_ok=True)
    checkpoint, model = directory / "training_checkpoint.json", directory / "best_model.json"
    # Fail rather than allow two writers to race on the same experiment.
    lock_path = directory / "training.lock"
    with lock_path.open("x") as lock:
        lock.write("Training in progress. Remove only after confirming no training process is running.\n")
    try:
        agent = DQNAgent(seed=42, in_dim=FEATURE_DIM + (2 if graph else 0))
        agent.metadata = TrafficSimulation(sumocfg_path, sim_duration=sim_duration, finite_horizon=True).identity
        if graph:
            agent.metadata["feature_schema"] = GRAPH_SCHEMA
        start_ep, best_score, rows = 1, (math.inf, math.inf), []
        manifest_path = directory / "experiment.json"
        manifest = {"metadata": agent.metadata, "validation_seeds": list(validation_seeds),
                    "test_seeds": list(TEST_SEEDS), "training_seed_rule": "100 + episode * 13"}
        if reset_ckpt and checkpoint.exists():
            raise FileExistsError("Fresh training needs a new --output-dir; existing artifacts are preserved")
        if checkpoint.exists():
            if not manifest_path.exists() or json.loads(manifest_path.read_text()) != manifest:
                raise ValueError("Resume experiment/seed configuration mismatch")
            last, best_score, rows = agent.load_checkpoint(checkpoint)
            if last > total_episodes:
                raise ValueError("Requested episode total precedes the saved checkpoint")
            start_ep = last + 1
            if graph:
                # Checkpoints predating these columns stopped at the first incident.
                for row in rows:
                    row.setdefault("validation_collisions", 0)
                    row.setdefault("validation_teleports", 0)
            write_csv(directory / "training_log.csv", rows)
            # Recover a best model even if interruption occurred after checkpoint replacement.
            agent.save(model, best=True)
        atomic_json(manifest_path, manifest)
        try:
            for ep in range(start_ep, total_episodes + 1):
                started = time.perf_counter()
                metrics = RealNetworkSimulation(sumocfg_path, agent=agent, train_mode=True,
                    mode="graph-dqn" if graph else "dqn",
                    seed=100 + ep * 13, sim_duration=sim_duration).run(verbose=False)
                if metrics["collisions"] or metrics["teleports"]:
                    raise RuntimeError("Training contains collisions/teleports")
                score, validation_rows = validation_score(agent, sumocfg_path, sim_duration, validation_seeds)
                # For Graph-DQN rank queue and blocked insertions across the whole run
                # before using end-of-run throughput to break ties.
                improved = score[::-1] < best_score[::-1] if graph else score < best_score
                collisions = sum(r["collisions"] for r in validation_rows)
                teleports = sum(r["teleports"] for r in validation_rows)
                if collisions or teleports:
                    if not graph or not rows:
                        write_csv(directory / f"validation_ep{ep:03d}.csv", validation_rows)
                        raise RuntimeError("No safe validation checkpoint available")
                    print(f"Rejected episode {ep}: {collisions} colliding vehicles, "
                          f"{teleports} teleports", flush=True)
                elif improved:
                    best_score = score
                    agent.best_net.copy_from(agent.q_net)
                previous_completion = rows[-1]["best_validation_completion_rate"] if rows else 0.
                rows.append(dict(episode=ep, epsilon=agent.epsilon, ep_reward=metrics["ep_reward"],
                    avg_loss=metrics["avg_loss"], training_cost=metrics["selection_cost"],
                    validation_cost=score[1], best_validation_cost=best_score[1],
                    validation_completion_rate=-score[0],
                    best_validation_completion_rate=max(-score[0], previous_completion),
                    wall_seconds=time.perf_counter() - started))
                if graph:
                    rows[-1].update(validation_collisions=collisions, validation_teleports=teleports)
                agent.decay_epsilon_episode()
                agent.save_checkpoint(checkpoint, ep, total_episodes, best_score, rows)
                agent.save(model, best=True)
                write_csv(directory / "training_log.csv", rows)
                write_csv(directory / f"validation_ep{ep:03d}.csv", validation_rows)
                print(f"Episode {ep}/{total_episodes}: validation={score[1]:.1f}, completion={-score[0]:.2%}, "
                      f"selected completion={-best_score[0]:.2%}, epsilon={agent.epsilon:.3f}", flush=True)
        except KeyboardInterrupt:
            print("Interrupted. Only the last fully completed episode is resumable.")
            return None
        agent.q_net.copy_from(agent.best_net)
        agent.save(model)
        return agent
    finally:
        lock_path.unlink(missing_ok=True)


def improvement_pct(baseline, candidate):
    if baseline is None or candidate is None or baseline == 0:
        return None
    return 100 * (baseline - candidate) / baseline


def write_benchmark(directory, rows, modes):
    write_csv(directory / "benchmark_detailed.csv", rows)
    summary = []
    for mode in modes:
        subset = [r for r in rows if r["mode"] == mode]
        result = {"mode": mode, "seed_count": len(subset)}
        for metric in ("selection_cost", "observed_avg_waiting_time_s", "completed_avg_travel_time_s",
                       "avg_corridor_queue_veh", "total_co2_kg", "completed_trips", "remaining_vehicles",
                       "pending_vehicles", "teleports", "collisions"):
            values = [r[metric] for r in subset if r[metric] is not None]
            result[metric + "_mean"] = statistics.mean(values) if values else None
            result[metric + "_std"] = statistics.stdev(values) if len(values) > 1 else (0.0 if values else None)
        summary.append(result)
    write_csv(directory / "benchmark_summary.csv", summary)
    return summary


def run_benchmark_comparison(sim_duration=3600, sumocfg_path=SUMOCFG_C3,
                             output_dir=None, seeds=TEST_SEEDS, model_path=None, graph_model=None):
    if not seeds or len(set(seeds)) != len(seeds) or set(seeds).intersection(VALIDATION_SEEDS):
        raise ValueError("Use nonempty held-out test seeds")
    directory = Path(output_dir) if output_dir else ARTIFACT_DIR / Path(sumocfg_path).stem
    if model_path:
        model = Path(model_path)
        if not model.exists():
            raise FileNotFoundError(f"Missing model at {model}")
    else:
        default_v2 = directory / "best_model.json"
        fallback = BASE_DIR / "models" / "dqn_cologne3_trained.json"
        if default_v2.exists():
            model = default_v2
        elif fallback.exists():
            model = fallback
        else:
            raise FileNotFoundError(f"Missing trained model at {default_v2} or {fallback}")
    manifest_path = model.parent / "experiment.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text())
        forbidden = set(manifest["validation_seeds"])
        training_log = model.parent / "training_log.csv"
        checkpoint = model.parent / "training_checkpoint.json"
        if checkpoint.exists():
            last_episode = json.loads(checkpoint.read_text())["last_episode"]
            forbidden.update(100 + ep * 13 for ep in range(1, last_episode + 1))
        elif training_log.exists():
            with training_log.open(encoding="utf-8") as stream:
                forbidden.update(100 + int(r["episode"]) * 13 for r in csv.DictReader(stream))
        if forbidden.intersection(seeds):
            raise ValueError("Test seeds overlap this experiment's training/validation seeds")
    # Validate the model before spending time on baselines; never auto-train.
    RealNetworkSimulation(sumocfg_path, sim_duration=sim_duration, model_path=model)
    modes = ALL_MODES if graph_model else LOCAL_MODES
    if graph_model:
        if set(seeds).intersection(100 + ep * 13 for ep in range(1, 51)):
            raise ValueError("Test seeds overlap the packaged Graph-DQN training run")
        RealNetworkSimulation(sumocfg_path, mode="graph-dqn", sim_duration=sim_duration,
                              model_path=graph_model)
    rows = []
    for mode in modes:
        weights = graph_model if mode == "graph-dqn" else model
        for seed in seeds:
            result = RealNetworkSimulation(sumocfg_path, mode=mode, seed=seed,
                sim_duration=sim_duration, model_path=weights).run(verbose=False)
            if graph_model:
                result.setdefault("graph_departures", 0)
                result.setdefault("graph_action_changes", None)
            rows.append(result)
            print(f"{mode}, seed={seed}: cost={result['selection_cost']:.1f}, "
                  f"completed={result['completed_trips']}, remaining={result['remaining_vehicles']}")
    summary = write_benchmark(directory, rows, modes)
    if graph_model:
        for row in summary:
            print(f"{row['mode']}: mean wait={row['observed_avg_waiting_time_s_mean']} s, "
                  f"queue={row['avg_corridor_queue_veh_mean']:.2f}, trips={row['completed_trips_mean']}")
        print(f"Six-mode results: {directory / 'benchmark_summary.csv'}")
        return rows
    legacy_results_csv = BASE_DIR / "results" / "cologne3_corridor_summary.csv"
    legacy_results_csv.parent.mkdir(parents=True, exist_ok=True)
    write_csv(legacy_results_csv, summary)

    labels = {
        "fixed": "1. Fixed-Time (Sabit Sureli)",
        "actuated": "2. Actuated (Klasik Sensorlu)",
        "maxpressure": "3. Max-Pressure (Adaptif)",
        "dqn": "4. DQN RL (Akilli Derin RL)",
    }

    print("\n==========================================================================================================")
    print("   GERCEK KOLN KORIDORU (RESCO COLOGNE-3: 3 KAVSAK) - 4 MOD KARSILASTIRMA TABLOSU")
    print(f"   (Test Sure: {sim_duration}s | Tohum Sayisi: {len(seeds)} Bagimsiz Test Tohumu: {list(seeds)})")
    print("==========================================================================================================")
    print(f"  {'Kontrol Modu':<32} | {'Ort. Bekleme':<16} | {'Ort. Kuyruk':<14} | {'Seyahat Suresi':<16} | {'Tamamlanan':<12}")
    print("  " + "-" * 100)
    for s in summary:
        name = labels.get(s["mode"], s["mode"].upper())
        w_m, w_s = s.get("observed_avg_waiting_time_s_mean"), s.get("observed_avg_waiting_time_s_std")
        q_m, q_s = s.get("avg_corridor_queue_veh_mean"), s.get("avg_corridor_queue_veh_std")
        t_m = s.get("completed_avg_travel_time_s_mean")
        trips_m = s.get("completed_trips_mean", 0)

        wait_str = f"{w_m:.2f} ± {w_s:.2f}s" if (w_m is not None and w_s is not None) else (f"{w_m:.2f}s" if w_m is not None else "N/A")
        queue_str = f"{q_m:.2f} ± {q_s:.2f}" if (q_m is not None and q_s is not None) else (f"{q_m:.2f}" if q_m is not None else "N/A")
        travel_str = f"{t_m:.2f}s" if t_m is not None else "N/A"
        trips_str = f"{trips_m:.0f} arac" if trips_m is not None else "N/A"

        print(f"  {name:<32} | {wait_str:<16} | {queue_str:<14} | {travel_str:<16} | {trips_str:<12}")
    print("----------------------------------------------------------------------------------------------------------")

    fixed_wait = next((s["observed_avg_waiting_time_s_mean"] for s in summary if s["mode"] == "fixed"), None)
    act_wait = next((s["observed_avg_waiting_time_s_mean"] for s in summary if s["mode"] == "actuated"), None)
    dqn_wait = next((s["observed_avg_waiting_time_s_mean"] for s in summary if s["mode"] == "dqn"), None)

    if fixed_wait and dqn_wait and fixed_wait > 0:
        imp_fixed = ((fixed_wait - dqn_wait) / fixed_wait) * 100
        print(f"  -> 4. DQN RL (Akilli Model), Sabit Isiga (Fixed-Time) Gore Beklemeyi %{imp_fixed:.1f} AZALTTI!")
    if act_wait and dqn_wait and act_wait > 0:
        imp_act = ((act_wait - dqn_wait) / act_wait) * 100
        sign = "AZALTTI" if imp_act >= 0 else "ARTTIRDI"
        print(f"  -> 4. DQN RL, Klasik Sensorlu (Actuated) Sisteme Gore Beklemeyi %{abs(imp_act):.1f} DAHA FAZLA {sign}!")
    print(f"\n  [BILGI] Detayli CSV tablosu kaydedildi: {directory / 'benchmark_summary.csv'}")
    print("==========================================================================================================\n")
    return rows


def compare_graph(config, duration, seeds, output_dir=None):
    if not seeds or len(set(seeds)) != len(seeds) or set(seeds).intersection(VALIDATION_SEEDS):
        raise ValueError("Use distinct held-out seeds outside the validation set")
    directory = Path(output_dir) if output_dir else ARTIFACT_DIR / config.stem / "coordination"
    rows = []
    for seed in seeds:
        for mode in ("dqn", "graph"):
            simulation = RealNetworkSimulation(config, mode=mode, seed=seed, sim_duration=duration)
            result = simulation.run(verbose=False)
            result.setdefault("graph_action_changes", 0)
            result.setdefault("graph_departures", 0)
            rows.append(result)
            print(mode, seed, "wait", result["observed_avg_waiting_time_s"],
                  "changes", result["graph_action_changes"], flush=True)
    write_csv(directory / "graph_comparison.csv", rows)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=ALL_MODES + ("train", "compare", "train-graph", "compare-graph", "compare-all"),
                        nargs="?", default="compare")
    parser.add_argument("--scenario", choices=("cologne1", "cologne3"), default="cologne3")
    parser.add_argument("--duration", type=int, default=3600)
    parser.add_argument("--episodes", type=int, default=50)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--seeds", type=int, nargs="+", default=None)
    parser.add_argument("--reset", action="store_true")
    parser.add_argument("--headless", action="store_true")
    args = parser.parse_args()
    config = BASE_DIR / "nets" / args.scenario / (args.scenario + ".sumocfg")
    if args.mode in ("train", "train-graph"):
        train_dqn_checkpointed(args.episodes, args.duration, args.reset, config, args.output_dir,
                               graph=args.mode == "train-graph")
    elif args.mode == "compare-graph":
        compare_graph(config, args.duration, args.seeds or TEST_SEEDS, args.output_dir)
    elif args.mode == "compare-all":
        if config != SUMOCFG_C3:
            parser.error("The packaged six-mode experiment requires Cologne-3")
        directory = args.output_dir or ARTIFACT_DIR / config.stem / f"all-{args.duration}"
        run_benchmark_comparison(args.duration, config, directory, args.seeds or TEST_SEEDS,
                                 BASE_DIR / "models" / "dqn_cologne3_trained.json", GRAPH_MODEL)
    elif args.mode == "compare":
        kw = {"seeds": args.seeds} if args.seeds else {}
        run_benchmark_comparison(args.duration, config, args.output_dir, **kw)
    else:
        default_model = BASE_DIR / "models" / "dqn_cologne3_trained.json"
        model = args.output_dir / "best_model.json" if args.output_dir else (default_model if default_model.exists() else None)
        if args.mode == "graph-dqn" and not args.output_dir:
            model = None
        result = RealNetworkSimulation(config, mode=args.mode, use_gui=not args.headless,
            sim_duration=args.duration, model_path=model).run()
        print(result)


if __name__ == "__main__":
    main()
