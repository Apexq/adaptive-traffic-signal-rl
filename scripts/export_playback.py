"""Exports real SUMO Cologne-3 road geometry, signal states, and vehicle trajectories
for six control modes side-by-side HTML5 Canvas playback on the showcase website.
"""
import csv
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BASE_DIR / "src"))

from corridor3_runner import ALL_MODES, GRAPH_MODEL, RealNetworkSimulation, SUMOCFG_C3

WEB_DATA_DIR = BASE_DIR / "web" / "data"
NET_XML = BASE_DIR / "nets" / "cologne3" / "cologne3.net.xml"

# Bounding box framing the 3 intersections cleanly
X_MIN, X_MAX = 10460.0, 11260.0
Y_MIN, Y_MAX = 12870.0, 13440.0


def to_norm(x: float, y: float) -> tuple[float, float]:
    nx = (x - X_MIN) / (X_MAX - X_MIN)
    # Invert Y for HTML5 Canvas (0 at top)
    ny = 1.0 - (y - Y_MIN) / (Y_MAX - Y_MIN)
    return round(nx * 1000.0, 1), round(ny * 700.0, 1)


def extract_road_geometry() -> list[dict]:
    tree = ET.parse(NET_XML)
    root = tree.getroot()
    lanes = []
    for edge in root.findall("edge"):
        eid = edge.get("id", "")
        if eid.startswith(":") or edge.get("function") == "internal":
            continue
        for lane in edge.findall("lane"):
            allow = lane.get("allow", "")
            disallow = lane.get("disallow", "")
            # Filter out pedestrian-only or rail lanes
            if allow == "pedestrian" or "passenger" in disallow and "all" in disallow:
                continue
            shape_str = lane.get("shape", "")
            if not shape_str:
                continue
            pts = []
            in_bounds = False
            for pair in shape_str.split():
                px, py = map(float, pair.split(","))
                if X_MIN - 150 <= px <= X_MAX + 150 and Y_MIN - 150 <= py <= Y_MAX + 150:
                    in_bounds = True
                pts.append(to_norm(px, py))
            if in_bounds and len(pts) >= 2:
                lanes.append({
                    "id": lane.get("id"),
                    "pts": pts,
                    "w": float(lane.get("width", 3.2)),
                })
    return lanes


def record_mode(mode: str, duration: int = 180, seed: int = 20001) -> dict:
    model_path = GRAPH_MODEL if mode == "graph-dqn" else BASE_DIR / "models/dqn_cologne3_trained.json"
    sim = RealNetworkSimulation(SUMOCFG_C3, mode=mode, seed=seed,
                                sim_duration=duration, model_path=model_path)
    frames = []
    stop_points = []

    def capture(engine, graph):
        conn = engine.conn
        if not frames:
            for tl in engine.tl_ids:
                for index, group in enumerate(engine.topology[tl]["links"]):
                    if group:
                        shape = conn.lane.getShape(group[0][0])
                        if shape:
                            x, y = to_norm(*shape[-1])
                            stop_points.append(dict(tl=tl, link=index, x=x, y=y))

        signals = {tl: conn.trafficlight.getRedYellowGreenState(tl) for tl in engine.tl_ids}
        lights = "".join(signals[p["tl"]][p["link"]].lower() for p in stop_points)
        vehicles = []
        for vid in conn.vehicle.getIDList():
            x, y = conn.vehicle.getPosition(vid)
            if X_MIN <= x <= X_MAX and Y_MIN <= y <= Y_MAX:
                angle = round(conn.vehicle.getAngle(vid), 1)
                stopped = int(round(conn.vehicle.getSpeed(vid), 1) < 0.2)
                vehicles.append([*to_norm(x, y), angle, stopped])

        frame = dict(t=len(frames) + 1, q=sum(engine.last_queues.values()),
                     qh=sum(v[3] for v in vehicles), co2=round(engine.stats["total_co2_kg"], 2),
                     arrived=engine.stats["completed_trips"], l=lights, v=vehicles)
        if graph:
            frame["departures"] = graph.sent
            if mode == "graph":
                frame["changes"] = graph.changes
        frames.append(frame)

    final_metrics = sim.run(verbose=False, on_step=capture)
    return {
        "mode": mode,
        "stop_points": [{"x": s["x"], "y": s["y"]} for s in stop_points],
        "frames": frames,
        "summary": {
            "queue_vehicle_seconds": final_metrics["queue_vehicle_seconds"],
            "completed_trips": final_metrics["completed_trips"],
            "total_co2_kg": round(final_metrics["total_co2_kg"], 2),
            "avg_queue": round(final_metrics["avg_corridor_queue_veh"], 2),
        },
    }


def read_summary(experiment):
    summary_csv = experiment / "benchmark_summary.csv"
    rows = []
    with summary_csv.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if int(r["seed_count"]) != 5:
                raise ValueError("The showcase requires five seeds per mode")
            rows.append({
                "mode": r["mode"],
                "wait_mean": round(float(r["observed_avg_waiting_time_s_mean"]), 2),
                "wait_std": round(float(r["observed_avg_waiting_time_s_std"]), 2),
                "queue_mean": round(float(r["avg_corridor_queue_veh_mean"]), 2),
                "queue_std": round(float(r["avg_corridor_queue_veh_std"]), 2),
                "travel_mean": round(float(r["completed_avg_travel_time_s_mean"]), 2),
                "co2_mean": round(float(r["total_co2_kg_mean"]), 2),
                "completed_mean": round(float(r["completed_trips_mean"]), 1),
                "collisions_mean": round(float(r["collisions_mean"]), 2),
                "teleports_mean": round(float(r["teleports_mean"]), 2),
            })
    if [row["mode"] for row in rows] != list(ALL_MODES):
        raise ValueError("Expected all six controllers in benchmark order")
    return rows


def export_benchmark_json(experiments, training_log):
    rows = read_summary(experiments / "all-1800")
    long_rows = read_summary(experiments / "all-3600")
    with training_log.open(encoding="utf-8") as stream:
        learning_curve = [
            dict(ep=int(row["episode"]),
                 completion=round(100 * float(row["validation_completion_rate"]), 2),
                 best=round(100 * float(row["best_validation_completion_rate"]), 2))
            for row in csv.DictReader(stream)
        ]

    WEB_DATA_DIR.mkdir(parents=True, exist_ok=True)
    out = WEB_DATA_DIR / "benchmark_data.json"
    out.write_text(json.dumps({"benchmark": rows, "hour": long_rows, "learning_curve": learning_curve}, indent=2), encoding="utf-8")
    print(f"Saved benchmark JSON: {out}")


def main():
    import argparse

    parser = argparse.ArgumentParser(description="Export Cologne-3 SUMO playback JSON")
    parser.add_argument("--duration", type=int, default=1800, help="Simulation duration in seconds (default: 1800)")
    parser.add_argument("--seed", type=int, default=20001, help="SUMO seed (default: 20001)")
    experiments = BASE_DIR / "artifacts/v2/cologne3"
    parser.add_argument("--training-log", type=Path, default=experiments / "graph-v3/training_log.csv")
    parser.add_argument("--experiments", type=Path, default=experiments)
    args = parser.parse_args()

    duration = args.duration
    seed = args.seed

    WEB_DATA_DIR.mkdir(parents=True, exist_ok=True)
    export_benchmark_json(args.experiments, args.training_log)
    print("Extracting Cologne-3 road geometry...")
    lanes = extract_road_geometry()
    print(f"Extracted {len(lanes)} road lanes.")

    modes = ALL_MODES
    stop_points = None

    for mode in modes:
        print(f"Recording {mode} ({duration}s, seed={seed})...")
        rec = record_mode(mode, duration=duration, seed=seed)
        if stop_points is None:
            stop_points = rec["stop_points"]
        mode_file = WEB_DATA_DIR / f"playback_{mode}.json"
        mode_file.write_text(json.dumps(rec["frames"], separators=(",", ":")), encoding="utf-8")
        print(
            f"Saved {mode_file.name} ({mode_file.stat().st_size / 1024:.1f} KB) "
            f"- arrived={rec['summary']['completed_trips']}, co2={rec['summary']['total_co2_kg']} kg"
        )

    map_payload = {
        "meta": {"width": 1000, "height": 700, "duration": duration, "seed": seed, "modes": list(modes)},
        "lanes": lanes,
        "stop_points": stop_points or [],
    }
    map_file = WEB_DATA_DIR / "cologne3_map.json"
    map_file.write_text(json.dumps(map_payload, separators=(",", ":")), encoding="utf-8")
    print(f"Saved map JSON ({map_file.stat().st_size / 1024:.1f} KB): {map_file}")

    legacy_file = WEB_DATA_DIR / "playback_cologne3.json"
    if legacy_file.exists():
        legacy_file.unlink()
        print(f"Removed superseded 2-mode file: {legacy_file.name}")


if __name__ == "__main__":
    main()
