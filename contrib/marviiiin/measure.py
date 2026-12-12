"""Measurement layer for marviiiin's tools: raw readings only, no engineering judgement.

Written by an AI assistant (Claude) as code help; see the AI use section of KNOWLEDGE.md. The thresholds and the
rules that interpret these readings are the student's and live in tools.py, each with its source.

What it measures:
  * stop-line crossings: every vehicle that leaves an approach edge into the intersection, by approach and movement
    (left / through / right / U-turn), with the time it crossed. Counted on every simulation step by hooking the
    toolkit's per-step probe (T._probe_step), so it runs whenever T.advance runs, in the same process.
  * signal green per movement: seconds of green per cycle from the signal plan running in the simulation.
  * approach density: vehicles per lane-mile on the approach block (stop line back to the previous signal).
  * downstream lanes: lanes at the stop line for each movement, lanes on the receiving edge, and how the lane count
    changes along the street downstream of the intersection.
"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..'))
import traci
import sumo_agent_tools as T

MOVE = {'s': 'through', 'l': 'left', 'L': 'left', 't': 'U-turn', 'r': 'right', 'R': 'right'}
MILE = 1609.344

# ---------------------------------------------------------------------------------------------------------------
# Stop-line crossings, counted on every step
# ---------------------------------------------------------------------------------------------------------------
_S = {'t_last': None, 'map': None, 'prev': {}, 'log': []}   # log: (time, tls_id, approach, movement)


def _build_map():
    """approach edge id -> (tls id, approach); internal (via) lane id -> movement."""
    edges, via = {}, {}
    for name, tid in T._intersections().items():
        for b, e in T._approaches(tid).items():
            edges[e.getID()] = (tid, b)
            for lane in e.getLanes():
                for c in lane.getOutgoing():
                    v = c.getViaLaneID()
                    if v:
                        via[v] = MOVE.get(c.getDirection(), 'through')
    return edges, via


def _count_step():
    if _S['map'] is None:
        _S['map'] = _build_map()
    edges, via = _S['map']
    t = traci.simulation.getTime()
    if _S['t_last'] is not None and t < _S['t_last']:          # a new simulation was started: start over
        _S['prev'], _S['log'] = {}, []
    _S['t_last'] = t
    now = {}
    for eid in edges:
        for v in traci.edge.getLastStepVehicleIDs(eid):
            now[v] = eid
    for v, eid in _S['prev'].items():
        if now.get(v) == eid:
            continue
        try:
            lane = traci.vehicle.getLaneID(v)
        except traci.exceptions.TraCIException:                 # left the network on this step
            continue
        mv = via.get(lane)
        if mv is None and not lane.startswith(':'):
            mv = 'through'                                      # crossed a junction with no internal lane
        if mv:
            tid, b = edges[eid]
            _S['log'].append((t, tid, b, mv))
    _S['prev'] = now


_toolkit_probe = T._probe_step


def _probe_and_count():
    _toolkit_probe()
    _count_step()


T._probe_step = _probe_and_count                                 # advance() looks this name up on every step


def crossings(tls_id, approach, window_s):
    """{movement: vehicles that crossed the stop line in the last window_s seconds}, and the window actually covered
    (shorter than asked if the simulation has not run that long)."""
    t = traci.simulation.getTime()
    t0 = max(0.0, t - window_s)
    out = {}
    for tt, tid, b, mv in _S['log']:
        if tid == tls_id and b == approach and t0 < tt <= t:
            out[mv] = out.get(mv, 0) + 1
    return out, t - t0


# ---------------------------------------------------------------------------------------------------------------
# Signal plan, lanes, density
# ---------------------------------------------------------------------------------------------------------------
def green_per_cycle(tls_id):
    """{(approach, movement): {'protected_s': ..., 'permitted_s': ...}} per cycle, and the cycle length (s), from the
    plan running in the simulation."""
    logic = [l for l in traci.trafficlight.getAllProgramLogics(tls_id)
             if l.programID == traci.trafficlight.getProgram(tls_id)][0]
    cycle = sum(p.duration for p in logic.phases)
    out = {}
    for p in logic.phases:
        for b, mv in T._phase_moves(tls_id, p.state).items():
            for d, g in mv.items():
                k = (b, MOVE.get(d, 'through'))
                rec = out.setdefault(k, {'protected_s': 0.0, 'permitted_s': 0.0})
                rec['protected_s' if g == 'G' else 'permitted_s'] += p.duration
    return out, cycle


def lanes_by_movement(edge):
    """{movement: number of lanes at the stop line that serve it} (a shared lane counts for each movement)."""
    out = {}
    for lane in edge.getLanes():
        for mv in {MOVE.get(c.getDirection(), 'through') for c in lane.getOutgoing()}:
            out[mv] = out.get(mv, 0) + 1
    return out


def approach_density(edge):
    """Vehicles, lane-miles and vehicles per lane-mile on the approach block, as of the last step."""
    vehs, store_m, lane_m = T._approach_vehicles(edge)
    return {'vehicles': len(vehs), 'lane_miles': lane_m / MILE,
            'veh_per_lane_mile': len(vehs) / (lane_m / MILE) if lane_m else None, 'block_ft': store_m / T.FT}


def downstream_lanes(edge, movement='through', max_m=1500):
    """For one movement from an approach edge: lanes at the stop line serving it, then each downstream edge on the
    receiving street with its lane count and its distance from the stop line (m), until the next signal or max_m."""
    conns = [c for lane in edge.getLanes() for c in lane.getOutgoing()
             if MOVE.get(c.getDirection(), 'through') == movement]
    if not conns:
        return None
    rec = max({c.getTo() for c in conns}, key=lambda e: e.getLaneNumber())
    chain, dist, e = [], 0.0, rec
    while e is not None and dist < max_m:
        chain.append({'edge': e.getID(), 'street': e.getName(), 'lanes': e.getLaneNumber(),
                      'from_m': round(dist, 1), 'length_m': round(e.getLength(), 1),
                      'ends_at_signal': e.getToNode().getType() == 'traffic_light'})
        if e.getToNode().getType() == 'traffic_light':
            break
        dist += e.getLength()
        nxt = [n for n in e.getToNode().getOutgoing() if n.getName() == e.getName()
               and n.getToNode() != e.getFromNode()]
        e = max(nxt, key=lambda n: n.getLaneNumber()) if nxt else None
    return {'movement': movement, 'stop_line_lanes': len({c.getFromLane() for c in conns}), 'downstream': chain}


def reading(intersection, approach, window_s=900):
    """Everything above for one approach, as a dict: the raw material for the tools."""
    T._need_live()
    tid, name = T._resolve(intersection)
    app = T._approaches(tid)
    if approach not in app:
        raise ValueError(f'{name} has approaches {sorted(app)}, not {approach}.')
    edge = app[approach]
    counts, covered = crossings(tid, approach, window_s)
    green, cycle = green_per_cycle(tid)
    lanes = lanes_by_movement(edge)
    moves = {}
    for mv in sorted(set(lanes) | set(counts)):
        n = counts.get(mv, 0)
        g = green.get((approach, mv), {'protected_s': 0.0, 'permitted_s': 0.0})
        moves[mv] = {'crossed': n, 'flow_vph': n * 3600 / covered if covered else None, 'lanes': lanes.get(mv, 0),
                     'flow_vphpl': (n * 3600 / covered / lanes[mv]) if covered and lanes.get(mv) else None,
                     'green_protected_s': g['protected_s'], 'green_permitted_s': g['permitted_s']}
    return {'tls': tid, 'name': name, 'approach': approach, 'time_s': traci.simulation.getTime(),
            'window_s': covered, 'cycle_s': cycle, 'movements': moves, 'density': approach_density(edge),
            'downstream_through': downstream_lanes(edge, 'through')}


if __name__ == '__main__':
    import json
    print(T.start_live()); print(T.advance(2700))
    for app in ['EB', 'WB', 'NB', 'SB']:
        print(json.dumps(reading('Bruce B Downs & 30th', app), indent=1))
    T.stop_live()
