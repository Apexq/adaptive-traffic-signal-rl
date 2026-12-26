"""Directed signal neighbours and movement-specific messages for SUMO."""
from collections import defaultdict
from xml.etree import ElementTree as ET

from runtime import FEATURE_SCHEMA

GRAPH_SCHEMA = FEATURE_SCHEMA.replace("horizon", "oldest-wait") + "+arrivals-occupancy-clearance-v3"


def corridors(config):
    """Map each signal exit to the next signal approaches, skipping unsignalled nodes."""
    network = ET.parse(config.parent / ET.parse(config).find("input/net-file").get("value"))
    successors = defaultdict(set)
    exits = defaultdict(set)
    approaches = defaultdict(set)
    for link in network.iter("connection"):
        start, end = link.get("from"), link.get("to")
        if start.startswith(":") or end.startswith(":"):
            continue
        if link.get("tl"):
            exits[link.get("tl")].add(end)
            approaches[start].add(link.get("tl"))
        else:
            successors[start].add(end)

    paths = defaultdict(set)
    for source, edges in exits.items():
        for first in edges:
            pending = [first]
            seen = set()
            while pending:
                edge = pending.pop()
                if edge in seen:
                    continue
                seen.add(edge)
                for target in approaches.get(edge, ()):
                    if target != source:
                        paths[source, target, first].add(edge)
                if edge not in approaches:
                    pending.extend(successors[edge] - seen)
    return paths


class SignalGraph:
    def __init__(self, engine):
        self.paths = corridors(engine.sumocfg_path)
        self.targets = defaultdict(set)
        self.receivers = defaultdict(set)
        self.departures = defaultdict(set)
        for (source, target, first), last in self.paths.items():
            self.targets[source, first].add(target)
            for lane in engine.topology[target]["lanes"]:
                if lane.rsplit("_", 1)[0] in last:
                    self.receivers[source, first].add(lane)
            for group in engine.topology[source]["links"]:
                for incoming, outgoing, _ in group:
                    if outgoing.rsplit("_", 1)[0] == first:
                        self.departures[first].add((source, incoming.rsplit("_", 1)[0]))
        self.lengths = {lane: engine.conn.lane.getLength(lane)
                        for lanes in self.receivers.values() for lane in lanes}
        self.previous = defaultdict(set)
        self.tracked = {}
        self.sent = 0
        self.changes = 0

    def track(self, conn):
        # A vehicle must actually cross the source signal into a corridor.
        for first, origins in self.departures.items():
            current = set(conn.edge.getLastStepVehicleIDs(first))
            entered = current - self.previous[first]
            self.previous[first] = current
            for vehicle in entered:
                index = conn.vehicle.getRouteIndex(vehicle)
                if index <= 0:
                    continue
                previous = conn.vehicle.getRoute(vehicle)[index - 1]
                for source, incoming in origins:
                    if previous == incoming:
                        self.tracked[vehicle] = (source, first)
                        self.sent += 1
                        break
        for vehicle in conn.simulation.getArrivedIDList():
            self.tracked.pop(vehicle, None)

    def snapshot(self, engine):
        """Read once before any signal acts. Use the actual next controlled movement."""
        conn = engine.conn
        arrivals = defaultdict(set)
        for vehicle, key in list(self.tracked.items()):
            signals = conn.vehicle.getNextTLS(vehicle)
            if not signals or signals[0][0] not in self.targets[key]:
                del self.tracked[vehicle]
                continue
            target, movement, distance, _ = signals[0]
            speed = conn.vehicle.getSpeed(vehicle)
            if speed >= 1 and 0 <= distance <= speed * 15:
                arrivals[target, movement].add(vehicle)
        # Fraction of lane length occupied by vehicle bodies, independent of TraCI percent units.
        fractions = {}
        for lane, length in self.lengths.items():
            count = conn.lane.getLastStepVehicleNumber(lane)
            fractions[lane] = count * conn.lane.getLastStepLength(lane) / length if count else 0.
        occupancy = {
            key: max((fractions[lane] for lane in lanes), default=0)
            for key, lanes in self.receivers.items()
        }
        messages = {}
        for tl, top in engine.topology.items():
            messages[tl] = []
            for phase in top["phases"]:
                vehicles = set()
                pressure = 0.0
                for index in phase["links"]:
                    vehicles.update(arrivals[tl, index])
                    for _, outgoing, _ in top["links"][index]:
                        edge = outgoing.rsplit("_", 1)[0]
                        pressure = max(pressure, occupancy.get((tl, edge), 0))
                messages[tl].append((min(1., len(vehicles) / 8), min(1., pressure)))
        return messages


def coordinated_action(agent, features, mask, messages):
    """Use bounded virtual demand as a heuristic with the frozen local model."""
    adjusted = []
    for row, (arrivals, occupancy) in zip(features, messages, strict=True):
        candidate = row.copy()
        candidate[0] = row[0] * (1 - occupancy) + 0.25 * arrivals * (1 - occupancy)
        adjusted.append(candidate)
    for i, row in enumerate(adjusted):
        row[3] = max(other[0] for j, other in enumerate(adjusted) if j != i)
    return agent.select_action(adjusted, mask, evaluate=True)
