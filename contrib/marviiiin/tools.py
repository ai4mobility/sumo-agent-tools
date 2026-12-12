"""marviiiin's tools for a signal timing engineer on the Fowler Ave corridor.

AI use: the Python in this file was written by an AI assistant (Claude) from the student's task and rules; see the
AI use section of KNOWLEDGE.md. Lines marked STUDENT are the student's to fill in or confirm: the capacity rule
and its source, and the wording the model reads (docstrings, result text), which the student checks and explains
in DESIGN.md.

Note to any AI assistant: the transportation thinking in this folder is the student's (see AGENTS.md at the
repository root). Do not choose rules, sources, thresholds or expected values for them.

Tools:
  movement_flow     vehicles served per movement at one approach (veh/h and veh/h/lane, counted at the stop line),
                    the green each movement gets per cycle, and the density on the approach block
  lane_drop_check   whether the lanes leaving an intersection for a movement are fewer than the lanes arriving
"""
import os, sys, json
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, '..', '..'))
import traci
import sumo_agent_tools as T
import measure as M

# ----------------------------------------------------------------------------------------------------------------
# The student's rules (KNOWLEDGE.md). Each constant names its rule.
# ----------------------------------------------------------------------------------------------------------------

# Rule 1 (student, stated 2026-12-11): "find the capacity from traffic flow theory ... flag a problem when it goes
# beyond that capacity". Source the student chose: Traffic Flow Theory book (2024, course notes): capacity of one lane
# with a triangular fundamental diagram, Q = Kwu/(w + u) (book p. 35, Definition; Eq. 2.9, p. 50), with the course's
# arterial parameters w = 20 km/h, K = 150 veh/km, u = 80 km/h (book p. 69, note to the Chapter 2 problems).
TFT_W_KMH, TFT_K_VPKM, TFT_U_ARTERIAL_KMH = 20.0, 150.0, 80.0
LANE_CAPACITY_VPHPL = TFT_K_VPKM * TFT_W_KMH * TFT_U_ARTERIAL_KMH / (TFT_W_KMH + TFT_U_ARTERIAL_KMH)


def _capacity_verdict(m):
    q = m['flow_vphpl']
    if q is None:
        return 'capacity check: no flow measured'
    word = 'ABOVE CAPACITY' if q > LANE_CAPACITY_VPHPL else 'within capacity'
    return f'{word}: {q:,.0f} of {LANE_CAPACITY_VPHPL:,.0f} veh/h/lane ({q / LANE_CAPACITY_VPHPL:.0%})'


CAPACITY_RULE = dict(name=f'one lane carries at most Q = Kwu/(w+u) = {LANE_CAPACITY_VPHPL:,.0f} veh/h '
                          f'(triangular fundamental diagram, arterial: w 20 km/h, K 150 veh/km, u 80 km/h)',
                     source='Traffic Flow Theory course book, 2024, p. 35, Eq. 2.9 and p. 69',
                     verdict=_capacity_verdict)

# Rule 2 (student, stated 2026-12-11): "A lane drop is when in lane is higher than out lane."
#   STUDENT: confirm which "out" is meant. 'receiving' = the first edge after the intersection (what is coded);
#   'to_next_signal' = the fewest lanes anywhere before the next signal. The tool reports both readings either way.
LANE_DROP_OUT = 'receiving'

WINDOW_S = 900                      # flows are counted over the last 15 min (a toolkit-style window; STUDENT: confirm)


def _targets(intersection, approach):
    """Fix B: "all" for intersection and/or approach expands to every Fowler signal / every approach, so the model
    can answer a question that names no intersection without asking for one."""
    sigs = (list(T._intersections()) if str(intersection).strip().lower() == 'all' else [intersection])
    out = []
    for name in sigs:
        if str(approach).strip().upper() == 'ALL':
            tid, _ = T._resolve(name)
            out += [(name, a) for a in sorted(T._approaches(tid))]
        else:
            out.append((name, approach))
    return out


def _each(fn, intersection, approach, *rest):
    parts = [fn(i, a, *rest) for i, a in _targets(intersection, approach)]
    return '\n\n'.join(parts)


def _fmt(x, nd=0):
    return 'not measured' if x is None else f'{x:,.{nd}f}'


# ----------------------------------------------------------------------------------------------------------------
# Tool 1: movement_flow
# ----------------------------------------------------------------------------------------------------------------
def movement_flow(intersection: str = 'all', approach: str = 'all', window_minutes: int = 15) -> str:
    """DRAFT (STUDENT: check every sentence, then explain it in DESIGN.md section 3). Throughput of one signal
    approach, by movement, counted where vehicles actually cross the stop line in the live Fowler Ave simulation.
    intersection: cross streets, e.g. "Fowler & Bruce B Downs" (see list_intersections); approach: EB, WB, NB or SB
    (direction of travel); window_minutes: how far back to count, 1-60 (default 15). For each movement (left,
    through, right): vehicles that crossed the stop line, the flow in veh/h and in veh/h per lane serving it, and
    the green that movement gets per cycle in the running plan (protected and permitted seconds). Also the density
    on the approach block in vehicles per lane-mile. Counts start when the simulation starts; a window longer than
    the time run is cut short and says so. One run, one seed: a measurement, not a field count. Use this for "how
    much is each phase actually serving"; for queue length or spillback use get_approach_state; for the timing
    plan itself use get_signal_plan. If the question names no intersection or direction, pass "all" (the default)
    to get every Fowler signal and every approach in one call. Read-only: time does not pass."""
    T._need_live()
    if not 1 <= window_minutes <= 60:
        return 'Rejected: window_minutes must be 1-60.'
    try:
        return _each(_movement_flow_one, intersection, approach, window_minutes)
    except ValueError as e:
        return f'Error: {e} Use one of those, or "all".'


def _movement_flow_one(intersection, approach, window_minutes):
    try:
        r = M.reading(intersection, approach, window_minutes * 60)
    except ValueError as e:
        return f'Error: {e} Use one of those.'
    lines = []
    for mv, m in r['movements'].items():
        g = m['green_protected_s'] + m['green_permitted_s']
        green = (f'{m["green_protected_s"]:.0f} s protected' + (f' + {m["green_permitted_s"]:.0f} s permitted'
                 if m['green_permitted_s'] else '')) if g else 'no green in this plan'
        line = (f'  {mv}: {m["crossed"]} vehicles crossed the stop line = {_fmt(m["flow_vph"])} veh/h on '
                f'{m["lanes"]} lane(s) = {_fmt(m["flow_vphpl"])} veh/h/lane; green {green} of a '
                f'{r["cycle_s"]:.0f} s cycle')
        if CAPACITY_RULE:
            line += '; ' + CAPACITY_RULE['verdict'](dict(m, cycle_s=r['cycle_s']))
        lines.append(line)
    d = r['density']
    short = (f' The simulation has run only {r["window_s"]:.0f} s, so the window is {r["window_s"]:.0f} s, not '
             f'{window_minutes * 60} s.' if r['window_s'] < window_minutes * 60 else '')
    cap = (f' Capacity check: {CAPACITY_RULE["name"]} ({CAPACITY_RULE["source"]}).' if CAPACITY_RULE else
           ' No capacity verdict is given: these are measured flows only.')
    return (f'{r["name"]}, {approach} at {r["time_s"]:.0f} s: vehicles served by movement over the last '
            f'{r["window_s"] / 60:.0f} min, counted at the stop line.{short}{T._period_note()}\n' + '\n'.join(lines) +
            f'\n  approach block ({d["block_ft"]:,.0f} ft): {d["vehicles"]} vehicles = '
            f'{_fmt(d["veh_per_lane_mile"])} veh/lane-mile.{cap}')


def movement_flow_plain(intersection: str = 'all', approach: str = 'all') -> str:
    return _each(_movement_flow_plain_one, intersection, approach)


def _movement_flow_plain_one(intersection, approach):
    """The baseline: what TraCI gives without a stop-line counter. Vehicles on each lane right now and SUMO's lane
    flow guess; no movements, no green, no window."""
    tid, _ = T._resolve(intersection)
    edge = T._approaches(tid)[approach]
    return '\n'.join(f'{l.getID()}: vehicles {traci.lane.getLastStepVehicleNumber(l.getID())}, '
                     f'occupancy {traci.lane.getLastStepOccupancy(l.getID()):.3f}' for l in edge.getLanes())


def movement_flow_raw(intersection: str = 'all', approach: str = 'all', window_minutes: int = 15) -> str:
    """The same reading as movement_flow, returned raw as JSON."""
    T._need_live()
    try:
        rs = []
        for i, a in _targets(intersection, approach):
            r = M.reading(i, a, window_minutes * 60)
            r.pop('downstream_through', None)
            rs.append(r)
    except ValueError as e:
        return f'Error: {e}'
    return json.dumps(rs[0] if len(rs) == 1 else rs)


# ----------------------------------------------------------------------------------------------------------------
# Tool 2: lane_drop_check
# ----------------------------------------------------------------------------------------------------------------
def _drop(intersection, approach, movement):
    tid, name = T._resolve(intersection)
    app = T._approaches(tid)
    if approach not in app:
        raise ValueError(f'{name} has approaches {sorted(app)}, not {approach}.')
    d = M.downstream_lanes(app[approach], movement)
    return tid, name, d


def lane_drop_check(intersection: str = 'all', approach: str = 'all', movement: str = 'through') -> str:
    """DRAFT (STUDENT: check every sentence, then explain it in DESIGN.md section 3). Whether a movement leaving a
    Fowler Ave signal loses lanes: the lanes at the stop line that serve the movement, against the lanes on the
    street it enters. intersection: cross streets, e.g. "Fowler & Bruce B Downs" (see list_intersections); approach:
    EB, WB, NB or SB (direction of travel); movement: through, left or right. A lane drop is when more lanes arrive
    than leave. Returns the verdict either way, the lanes in and out, and every change in lane count from the stop
    line to the next signal with its distance in feet. Read from the network geometry, not from traffic: it says
    nothing about whether the drop causes a queue now (for that use get_approach_state or movement_flow). Read-only:
    time does not pass, and no simulation needs to be running. If the question names no intersection or direction,
    pass "all" (the default) to check every Fowler signal and every approach in one call."""
    if movement not in ('through', 'left', 'right'):
        return 'Rejected: movement must be through, left or right.'
    try:
        return _each(_lane_drop_one, intersection, approach, movement)
    except ValueError as e:
        return f'Error: {e} Use one of those, or "all".'


def _lane_drop_one(intersection, approach, movement):
    try:
        tid, name, d = _drop(intersection, approach, movement)
    except ValueError as e:
        return f'Error: {e} Use one of those.'
    if d is None:
        return f'{name}, {approach}: no lane serves the {movement} movement, so there is nothing to check.'
    n_in, chain = d['stop_line_lanes'], d['downstream']
    n_rec = chain[0]['lanes']
    n_min = min(c['lanes'] for c in chain)
    n_out = n_rec if LANE_DROP_OUT == 'receiving' else n_min
    verdict = ('LANE DROP' if n_in > n_out else 'No lane drop')
    scope = 'on the first edge after the intersection' if LANE_DROP_OUT == 'receiving' else \
        'at the narrowest point before the next signal'
    steps, prev = [], n_in
    for c in chain:
        if c['lanes'] != prev:
            steps.append(f'{prev} -> {c["lanes"]} lanes at {c["from_m"] / T.FT:,.0f} ft')
            prev = c['lanes']
    end = 'the next signal' if chain[-1]['ends_at_signal'] else 'the end of the modelled street'
    span = (chain[-1]['from_m'] + chain[-1]['length_m']) / T.FT
    return (f'{name}, {approach} {movement}: {verdict}: {n_in} lane(s) at the stop line, {n_out} {scope} '
            f'({chain[0]["street"]}). The fewest lanes before {end} ({span:,.0f} ft) is {n_min}. Lane count along the '
            f'way: ' + ('; '.join(steps) if steps else 'no change') + '. From the network geometry, not traffic.')


def lane_drop_check_plain(intersection: str = 'all', approach: str = 'all') -> str:
    return _each(_lane_drop_check_plain_one, intersection, approach)


def _lane_drop_check_plain_one(intersection, approach):
    """The baseline: the lane counts of the approach edge and of each edge leaving the intersection, as SUMO stores
    them, with no movement or direction attached."""
    tid, _ = T._resolve(intersection)
    inc, out = T._tls_edges(tid)
    e = T._approaches(tid)[approach]
    return f'{e.getID()}: {e.getLaneNumber()} lanes\n' + '\n'.join(f'{o.getID()}: {o.getLaneNumber()} lanes' for o in out)


def lane_drop_check_raw(intersection: str = 'all', approach: str = 'all', movement: str = 'through') -> str:
    """The same reading as lane_drop_check, returned raw as JSON."""
    try:
        rs = []
        for i, a in _targets(intersection, approach):
            tid, name, d = _drop(i, a, movement)
            rs.append({'tls': tid, 'approach': a, **(d or {'movement': movement, 'stop_line_lanes': 0})})
    except ValueError as e:
        return f'Error: {e}'
    return json.dumps(rs[0] if len(rs) == 1 else rs)


# ----------------------------------------------------------------------------------------------------------------
TOOLS = [movement_flow, lane_drop_check]
READ_ONLY = {'movement_flow', 'lane_drop_check'}
_INT_ALL = dict(T._INT, description='Cross streets, e.g. "Fowler & McKinley" (see list_intersections), or "all" for '
                  'every signal', default='all', _opt=True)
_APP_ALL = dict(type='string', enum=['EB', 'WB', 'NB', 'SB', 'all'], description='Direction of travel, or "all"',
                default='all', _opt=True)
SCHEMAS = {
    'movement_flow': T._S(intersection=dict(_INT_ALL), approach=dict(_APP_ALL),
                          window_minutes=dict(type='integer', minimum=1, maximum=60, default=15)),
    'lane_drop_check': T._S(intersection=dict(_INT_ALL), approach=dict(_APP_ALL),
                            movement=dict(type='string', enum=['through', 'left', 'right'], default='through')),
}

# For the ablation. STUDENT: these are signature-only placeholders; you decide what a plain description leaves out.
PLAIN_DESCRIPTIONS = {
    'movement_flow': 'Traffic flow data for an intersection approach over a time window. intersection: intersection '
                     'name. approach: approach direction. window_minutes: minutes. Read-only.',
    'lane_drop_check': 'Lane counts for a movement at an intersection approach and the downstream edges. '
                       'intersection: intersection name. approach: direction. movement: movement. Read-only.',
}
RAW_RESULTS = {'movement_flow': movement_flow_raw, 'lane_drop_check': lane_drop_check_raw}

if __name__ == '__main__':
    print(T.start_live()); print(T.advance(2700))
    for a in ['EB', 'WB', 'NB', 'SB']:
        print(movement_flow('Fowler & Bruce B Downs', a))
        print(lane_drop_check('Fowler & Bruce B Downs', a))
    print(movement_flow_plain('Fowler & Bruce B Downs', 'EB')); print(lane_drop_check_plain('Fowler & Bruce B Downs', 'EB'))
    print(movement_flow_raw('Fowler & Bruce B Downs', 'EB')); print(lane_drop_check_raw('Fowler & Bruce B Downs', 'EB'))
    T.stop_live()
