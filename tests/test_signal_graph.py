import csv
import os
import tempfile
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from corridor3_runner import GRAPH_MODEL, RealNetworkSimulation, SUMOCFG_C3, train_dqn_checkpointed
from env import TrafficSimulation, prioritize_waiting
from rl_agent import DQNAgent
from signal_graph import SignalGraph, coordinated_action, corridors


class GraphTests(unittest.TestCase):
    def test_priority_respects_mask_threshold_and_ties(self):
        mask = [True, False, True, True]
        self.assertEqual(prioritize_waiting(mask, [59, 300, 20, 0]), mask)
        self.assertEqual(prioritize_waiting(mask, [60, 300, 60, 0]),
                         [True, False, True, False])
        self.assertEqual(prioritize_waiting([False, True], [200, 0]), [False, True])

    def test_graph_wait_is_per_movement_and_independent_of_eval_duration(self):
        engine = TrafficSimulation(SUMOCFG_C3, sim_duration=1800)
        engine.graph_protection = True
        engine.oldest_waits = {}
        engine.end_time = 1800
        engine.topology = {"T": {"lanes": ["shared"], "phases": [
            {"links": {i}, "turn": False, "lanes": ["shared"]} for i in range(2)]}}
        engine.state = {"T": dict(stage="green", active=0, elapsed=15)}
        engine.conn = Mock()
        engine.conn.simulation.getTime.return_value = 100
        engine.conn.lane.getLastStepVehicleIDs.return_value = ["left", "through"]
        engine.conn.vehicle.getNextTLS.side_effect = lambda v: [("T", int(v == "left"), 1, "r")]
        engine.conn.vehicle.getSpeed.return_value = 0.
        engine.conn.vehicle.getWaitingTime.side_effect = lambda v: 70 if v == "left" else 15
        rows, mask = engine.observe("T")
        self.assertEqual([row[7] for row in rows], [0.25, 1.])
        self.assertEqual(mask, [False, True])
        engine.sim_duration = engine.end_time = 3600
        self.assertEqual(engine.observe("T"), (rows, mask))
        engine.graph_protection = False
        self.assertAlmostEqual(engine.observe("T")[0][0][7], 3500 / 3600)

    @unittest.skipUnless(os.environ.get("RUN_SUMO_TESTS") == "1", "requires SUMO")
    def test_junction_clearance_rechecks_and_stops_at_three_extra_seconds(self):
        engine = TrafficSimulation(SUMOCFG_C3, sim_duration=20)
        engine.graph_protection = True
        try:
            engine.reset()
            tl = engine.tl_ids[-1]
            lane = next(iter(engine.topology[tl]["internal"]))
            engine.state[tl].update(stage="all_red", remaining=1., extra_red=0., target=1)
            engine.conn.trafficlight.setRedYellowGreenState(
                tl, "r" * len(engine.topology[tl]["phases"][0]["signal"]))
            read_lanes = engine.conn.lane.getAllSubscriptionResults

            def with_blockage():
                import traci.constants as tc
                data = read_lanes()
                data[lane][tc.LAST_STEP_VEHICLE_HALTING_NUMBER] = 1
                return data

            with unittest.mock.patch.object(engine.conn.lane, "getAllSubscriptionResults", with_blockage):
                for _ in range(3):
                    engine.tick()
                    self.assertEqual(engine.state[tl]["stage"], "all_red")
                engine.tick()
                self.assertEqual(engine.state[tl]["stage"], "green")
                self.assertEqual(engine.state[tl]["active"], 1)
                self.assertEqual(engine.clearance_extensions, 3)
        finally:
            engine.close()

    @unittest.skipUnless(os.environ.get("RUN_SUMO_TESTS") == "1", "requires SUMO")
    def test_packaged_policy_recovers_seed_20002(self):
        sim = RealNetworkSimulation(mode="graph-dqn", model_path=GRAPH_MODEL,
                                    seed=20002, sim_duration=1800)
        result = sim.run(verbose=False)
        self.assertGreater(result["completed_trips"], 1500)
        self.assertLess(result["observed_avg_waiting_time_s"], 30)
        self.assertEqual(result["teleports"] + result["collisions"], 0)

    def test_validation_rejects_collision_and_ranks_safe_models_by_cost(self):
        metrics = dict(collisions=0, teleports=0, avg_loss=0., ep_reward=0., selection_cost=10)
        validation = [
            ((-.98, 100.), [metrics]),
            ((-.99, 10.), [dict(metrics, collisions=2, teleports=1)]),
            ((-.97, 50.), [metrics]),
        ]
        with tempfile.TemporaryDirectory() as folder, \
                unittest.mock.patch.object(RealNetworkSimulation, "run", return_value=metrics), \
                unittest.mock.patch("corridor3_runner.validation_score", side_effect=validation):
            train_dqn_checkpointed(3, 60, output_dir=folder, graph=True)
            with (Path(folder) / "training_log.csv").open() as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual([float(r["best_validation_cost"]) for r in rows], [100, 100, 50])
            self.assertEqual(rows[1]["validation_collisions"], "2")
            self.assertEqual(rows[1]["validation_teleports"], "1")

    def test_real_networks(self):
        a, b, c = "360082", "360086", "GS_cluster_2415878664_254486231_359566_359576"
        paths = corridors(SUMOCFG_C3)
        self.assertEqual({(x, y) for x, y, _ in paths}, {(a, b), (b, a), (b, c), (c, b)})
        self.assertEqual(paths[a, b, "-241660955#16"], {"-241660955#10"})
        self.assertFalse(corridors(SUMOCFG_C3.parents[1] / "cologne1/cologne1.sumocfg"))

    def test_route_filter_arrival_window_and_reverse_occupancy(self):
        conn = Mock()
        topology = {
            "360082": dict(lanes=["in_0"], links=[[("in_0", "-241660955#16_0", "")]],
                           phases=[dict(links={0})]),
            "360086": dict(lanes=["-241660955#10_0"], links=[[], []],
                           phases=[dict(links={0}), dict(links={1})]),
        }
        conn.lane.getLength.return_value = 100
        engine = SimpleNamespace(conn=conn, topology=topology, sumocfg_path=SUMOCFG_C3)
        paths = {("360082", "360086", "-241660955#16"): {"-241660955#10"}}
        with unittest.mock.patch("signal_graph.corridors", return_value=paths):
            graph = SignalGraph(engine)
        conn.edge.getLastStepVehicleIDs.return_value = ["car", "side", "far"]
        conn.vehicle.getRouteIndex.return_value = 1
        conn.vehicle.getRoute.side_effect = lambda v: ["other" if v == "side" else "in", "-241660955#16"]
        conn.vehicle.getNextTLS.side_effect = lambda v: [("360086", 1, 160 if v == "far" else 120, "r")]
        conn.vehicle.getSpeed.return_value = 10
        conn.simulation.getArrivedIDList.return_value = []
        conn.lane.getLastStepVehicleNumber.return_value = 15
        conn.lane.getLastStepLength.return_value = 5
        graph.track(conn)
        graph.track(conn)
        self.assertEqual(graph.sent, 2)
        messages = graph.snapshot(engine)
        self.assertEqual(messages["360086"], [(0, 0), (0.125, 0)])
        self.assertEqual(messages["360082"], [(0, 0.75)])
        conn.simulation.getArrivedIDList.return_value = ["car", "far"]
        graph.track(conn)
        self.assertFalse(graph.tracked)

    def test_hybrid_respects_mask_and_keeps_original_features(self):
        agent = DQNAgent()
        rows = [[0.] * 8, [0.] * 8]
        self.assertEqual(coordinated_action(agent, rows, [True, False], [(0, 1), (1, 0)]), 0)
        self.assertEqual(rows, [[0.] * 8, [0.] * 8])
        mask = [True, True]
        self.assertEqual(coordinated_action(agent, rows, mask, [(0, 0)] * 2),
                         agent.select_action(rows, mask, evaluate=True))

    def test_pressure_and_arrivals_recompute_competing_demand(self):
        agent = Mock()
        rows = [[0.25] + [0.] * 7, [0.] * 8]
        coordinated_action(agent, rows, [True, True], [(0., 0.75), (0.5, 0.)])
        adjusted, mask = agent.select_action.call_args.args
        self.assertEqual([row[0] for row in adjusted], [0.0625, 0.125])
        self.assertEqual([row[3] for row in adjusted], [0.125, 0.0625])
        self.assertEqual(mask, [True, True])

    def test_local_model_rejected_by_graph_network(self):
        model = SUMOCFG_C3.parents[2] / "models/dqn_cologne3_trained.json"
        with self.assertRaises(ValueError):
            RealNetworkSimulation(mode="graph-dqn", model_path=model)

    @unittest.skipUnless(os.environ.get("RUN_SUMO_TESTS") == "1", "requires SUMO")
    def test_graph_training_and_terminal_observations(self):
        agent = DQNAgent(in_dim=10, h1_dim=8, h2_dim=8)
        result = RealNetworkSimulation(mode="graph-dqn", agent=agent, train_mode=True,
                                       sim_duration=120).run(verbose=False)
        self.assertGreater(result["graph_departures"], 0)
        self.assertGreater(agent.train_steps, 0)
        rows = [row for item in agent.replay_buffer for index in (0, 3) for row in item[index]]
        self.assertTrue(all(len(row) == 10 for row in rows))
        self.assertTrue(all(any(row[index] > 0 for row in rows) for index in (8, 9)))
        self.assertEqual(sum(item[4] for item in agent.replay_buffer), 3)
