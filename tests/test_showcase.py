"""Check the data contract shared by the website and the simulation."""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from corridor3_runner import ALL_MODES, GRAPH_MODEL, RealNetworkSimulation

DATA = ROOT / "web" / "data"


class ShowcaseTests(unittest.TestCase):
    def test_packaged_graph_policy(self):
        simulation = RealNetworkSimulation(mode="graph-dqn", model_path=GRAPH_MODEL)
        self.assertEqual(simulation.agent.in_dim, 10)
        self.assertEqual(simulation.agent.metadata["control"]["duration"], 3600)

    def test_results_and_learning_curve(self):
        results = json.loads((DATA / "benchmark_data.json").read_text())
        for key in ("benchmark", "hour"):
            self.assertEqual([row["mode"] for row in results[key]], list(ALL_MODES))
        curve = results["learning_curve"]
        self.assertEqual([item["ep"] for item in curve], list(range(1, 51)))
        best = 0
        for item in curve:
            self.assertTrue(0 <= item["completion"] <= 100)
            best = max(best, item["completion"])
            self.assertEqual(item["best"], best)

    def test_synchronized_playback(self):
        network = json.loads((DATA / "cologne3_map.json").read_text())
        self.assertEqual(network["meta"]["modes"], list(ALL_MODES))
        count = len(network["stop_points"])
        html = (ROOT / "web/index.html").read_text(encoding="utf-8")
        for mode in ALL_MODES:
            with self.subTest(mode=mode):
                self.assertIn(f'id="canvas-{mode}"', html)
                frames = json.loads((DATA / f"playback_{mode}.json").read_text())
                self.assertEqual(len(frames), network["meta"]["duration"])
                for index, frame in enumerate(frames, 1):
                    self.assertEqual(frame["t"], index)
                    self.assertEqual(len(frame["l"]), count)
                    self.assertGreaterEqual(frame["q"], 0)
                if mode in ("graph", "graph-dqn"):
                    self.assertGreater(frames[-1]["departures"], 0)
                if mode == "graph":
                    self.assertGreater(frames[-1]["changes"], 0)
