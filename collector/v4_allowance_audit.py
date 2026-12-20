"""Read-only estimate from the same Git snapshot as the current archive inventory."""
import json
import subprocess
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path

from v4_archive import GeminiBudget
from v4_provider_pilot import GEMINI_MODEL, gemini_headroom


def audit(state, waiting, now):
    if not isinstance(waiting, list):
        raise ValueError('Cannot verify incoming news queue')
    pending = {k: state.get(k) for k in ('unread', 'second', 'expert', 'waiting')}
    pending['triage'] = len(waiting)
    # The archive has not been started. These are upper bounds, never dispatch permits.
    limit = GeminiBudget(lambda: (state, waiting, 0), lambda: now).limits()
    ceiling = limit[2] if limit else 0
    pilot = gemini_headroom(state, now, additional_used=5, live_pending=len(waiting))
    if ceiling != max(0, pilot - 1):
        raise ValueError('Archive and observation reserves disagree')
    return dict(updated=state.get('updated'), day=state.get('day'), pending=pending,
                cap=state['caps'].get(GEMINI_MODEL), used=state['used'].get(GEMINI_MODEL, 0),
                rested=bool(state['rested'].get(GEMINI_MODEL)), archive_upper_bound=ceiling,
                observation_possible=pilot > 0)


def live_blockers(rows, state):
    """Describe reserved live work, without exposing a report or relaxing live priority."""
    import engine
    from collections import Counter
    totals = Counter()
    for row in rows:
        role = engine.verdict(row)
        if not isinstance(role, str):
            continue
        totals[role] += 1
        if role == 'second':
            if row.get('Lx', 0) >= 3:
                reason = ('retry_next_day' if state.get('second_retry_day') == state.get('day')
                          else 'retry_due')
            else:
                own = (row.get('L') or {}).get('m')
                alternatives = [model for model in engine.R['llm']['readers'] if model != own
                                and not state['rested'].get(model)
                                and state['caps'].get(model, 0) > state['used'].get(model, 0)]
                reason = 'other_reader_capacity' if alternatives else 'no_other_reader_capacity'
            totals[reason] += 1
        if role == 'expert':
            cfg = engine.R['llm']
            models = (state.get('models') or cfg).get('experts', [])
            active = [m for m in models if not state['rested'].get(m)]
            if row.get('Xx', 0) >= 2:
                reason = 'expert_attempt_limit'
            elif not models:
                reason = 'expert_no_model'
            elif not active:
                reason = 'expert_all_rested'
            elif all(state['used'].get(m, 0) >= cfg['rpd']['experts'] for m in active):
                reason = 'expert_daily_limit'
            else:
                reason = 'expert_nominal_capacity'
            totals[reason] += 1
    return dict(totals)


def expert_rests(state, earlier=()):
    """Older collectors also logged a daily-limit line for unavailable models."""
    from collections import Counter
    import engine
    models = (state.get('models') or engine.R['llm']).get('experts', [])
    errors = {msg for saved in [state, *earlier] if saved.get('day') == state.get('day')
              for msg in saved.get('errors', []) if isinstance(msg, str)}
    counts = Counter()
    for model in set(models):
        if not state['rested'].get(model):
            counts['not_rested'] += 1
        elif f'{model}: not available, rested for today' in errors:
            counts['unavailable'] += 1
        elif f"{model}: daily limit after {state['used'].get(model, 0)} requests" in errors:
            counts['limit_message_only'] += 1
        else:
            counts['unknown'] += 1
    return dict(counts)


def historical_room(samples):
    """Count clear snapshots without adding repeated views of the same daily allowance."""
    blocked = {key: 0 for key in ('unread', 'second', 'expert', 'waiting', 'triage')}
    room = []
    spent = batches = breaches = 0
    grouped = {}
    for state, waiting, stamp in samples:
        estimate = audit(state, waiting, stamp)
        grouped.setdefault(stamp.timestamp(), []).append(estimate)
    if len({e['day'] for group in grouped.values() for e in group}) > 1:
        raise ValueError('Replay one quota day at a time')
    peak_used = 0
    for stamp in sorted(grouped):
        # A blocked view at the same instant vetoes a batch. A lower live
        # counter cannot release earlier usage before the daily reset.
        group = grouped[stamp]
        for key in blocked:
            blocked[key] += int(any(e['pending'][key] != 0 for e in group))
        if any(type(e[k]) is not int or e[k] < 0 for e in group for k in ('used', 'cap')):
            raise ValueError('Unverified quota counters')
        peak_used = max(peak_used, max(e['used'] for e in group))
        remaining = min(e['cap'] for e in group) * 4 // 5 - peak_used - 6
        available = min(remaining, min(e['archive_upper_bound'] for e in group))
        room.append(max(0, available))
        take = min(5, max(0, available - spent))
        spent += take
        batches += int(take > 0)
        breaches += int(spent > 0 and spent > remaining)
    return dict(blocked=blocked, positive_snapshots=sum(n > 0 for n in room),
                peak_upper_bound=max(room, default=0),
                clear_queue_simulation=dict(requests=spent, batches=batches, reserve_breaches=breaches))


def second_status(state, waiting, rows):
    """Retrospective only. Do not grant dispatch permission from historical evidence."""
    import engine
    pending = [row for row in rows if engine.verdict(row) == 'second']
    if len(pending) != state.get('second'):
        return 'count_mismatch'
    if not pending:
        return 'no_second'
    if any(type(row.get('Lx', 0)) is not int or row.get('Lx', 0) < 0 for row in pending):
        return 'invalid_counter'
    if any(row.get('Lx', 0) < 3 for row in pending):
        return 'below_retry_limit'
    if not state.get('day') or not state.get('second_retry_day'):
        return 'retry_day_unverified'
    if state['second_retry_day'] != state['day']:
        return 'retry_due'
    if waiting or any(state.get(k) != 0 for k in ('unread', 'expert', 'waiting')):
        return 'held_with_other_work'
    if any(not row.get('L') or (not isinstance(v := engine.verdict(row), dict) and v != 'second')
           for row in rows):
        return 'unresolved_other_rows'
    return 'held_single' if len(pending) == 1 else 'held_multiple'


def simulated_hold_slots(state, rows, stamp, waiting, hashes, reserved, *, skipped=None):
    """Offline only. Retain six observations and an extra request for the held report."""
    from v4_provider_pilot import held_second_room
    def reject(reason):
        if skipped is not None:
            skipped[reason] += 1
        return 0
    if len(hashes) != 3:
        return reject('missing_revision')
    if hashes[0] not in {
            '6ea20aff53ef0033226bb48131aeb16198e6f2da', '24b99bcf83e44433de1185ca30a254252a57ae1c',
            '2cbfacdf2f856da899ac65f8de3953701b1d2c8a', 'b4c417f988306deaadaaffb7086843de51bbad5e'}:
        return reject('reader_revision')
    if hashes[1] != 'dc7b212e13a2aea13e3526fe3c537483244fca2e':
        return reject('engine_revision')
    if hashes[2] != '89cb51e41055aa156b7ad04a401003714a3d51fe':
        return reject('rules_revision')
    if type(reserved) is not int or reserved < 0:
        return reject('invalid_reservation')
    room = held_second_room(state, rows, stamp, waiting)
    if not room:
        return reject('hold_or_capacity')
    if room <= 1 + reserved:
        return reject('reserved_capacity')
    return min(5, room - 1 - reserved)


def reserve_profile(states):
    """Separate arithmetic room from permission to read an archive report."""
    counts = dict(within_reserve=0, reserve_full=0, unavailable=0)
    for state in states:
        cap = state.get('caps', {}).get(GEMINI_MODEL)
        used = state.get('used', {}).get(GEMINI_MODEL, 0)
        if any(type(n) is not int or n < 0 for n in (cap, used)) or not cap:
            counts['unavailable'] += 1
        elif cap * 4 // 5 - used > 6:
            counts['within_reserve'] += 1
        else:
            counts['reserve_full'] += 1
    return counts


def daily_history(snapshot, now):
    """Replay saved live counters. No estimate here is a provider-side quota measurement."""
    zone = ZoneInfo('America/Los_Angeles')
    today = now.astimezone(zone).date()
    days = {(today - timedelta(days=i)).isoformat(): {} for i in (2, 1)}
    revisions = {}
    overlaps = {}
    commits = subprocess.check_output(['git', 'log', '--first-parent', '--format=%H',
                                       '--since=4 days ago', snapshot, '--', 'data/llmstate.json'],
                                      text=True).splitlines()
    latest = json.loads(subprocess.check_output(['git', 'show', f'{snapshot}:data/llmstate.json']))
    same_day = []
    for commit in commits:
        state = json.loads(subprocess.check_output(['git', 'show', f'{commit}:data/llmstate.json']))
        day = state.get('day')
        if day == latest.get('day'):
            same_day.append(state)
        if day not in days:
            continue
        stamp = datetime.fromisoformat(state['updated'].replace('Z', '+00:00')).astimezone(zone)
        if stamp.date().isoformat() == day:
            if stamp in revisions:
                overlaps.setdefault(stamp, []).append((state, commit))
            else:
                days[day][stamp] = state
                revisions[stamp] = commit
    print('Expert rest reasons ' + json.dumps(expert_rests(latest, same_day)))
    from collections import Counter
    for day, states in days.items():
        reasons = Counter()
        simulation = Counter()
        skipped = Counter()
        def samples():
            for stamp, state in sorted(states.items()):
                for earlier, commit in overlaps.get(stamp, []):
                    earlier_queue = json.loads(subprocess.check_output(
                        ['git', 'show', f'{commit}:data/triage.json']))
                    yield earlier, earlier_queue['wait'], stamp
                triage = json.loads(subprocess.check_output(
                    ['git', 'show', f'{revisions[stamp]}:data/triage.json']))
                rows = json.loads(subprocess.check_output(
                    ['git', 'show', f'{revisions[stamp]}:data/incidents.json']))
                status = second_status(state, triage['wait'], rows)
                reasons[status] += 1
                if status == 'held_single' and stamp in overlaps:
                    skipped['overlapping_snapshots'] += 1
                elif status == 'held_single':
                    hashes = subprocess.check_output(['git', 'rev-parse', *(
                        f'{revisions[stamp]}:collector/{name}' for name in ('llm.py', 'engine.py', 'rules.json')
                    )], text=True).splitlines()
                    slots = simulated_hold_slots(state, rows, stamp, triage['wait'], hashes, simulation['calls'],
                                                 skipped=skipped)
                    simulation['batches'] += int(slots > 0)
                    simulation['calls'] += slots
                simulation['reserve_breaches'] += int(
                    state['used'].get(GEMINI_MODEL, 0) + simulation['calls'] + 7 >
                    state['caps'].get(GEMINI_MODEL, 0) * 4 // 5)
                yield state, triage['wait'], stamp
        summary = historical_room(samples())
        reserve = reserve_profile(states.values())
        assert sum(reserve.values()) == len(states)
        print('Archive reserve breakdown ' + day + ' ' + json.dumps(reserve))
        assert sum(reasons.values()) == len(states)
        assert sum(skipped.values()) + simulation['batches'] == reasons['held_single']
        print('Archive room history ' + day + ' ' + json.dumps(dict(summary, second_status=reasons,
                                                                  simulated_only=simulation, skipped=skipped)))
    import engine
    earlier = [revisions[max(states)] for states in days.values() if states]
    queues = []
    for commit in [*earlier, snapshot]:
        rows = json.loads(subprocess.check_output(['git', 'show', f'{commit}:data/incidents.json']))
        queues.append({r['id']: (v, r.get('Lx', 0), r.get('Xx', 0)) for r in rows
                       if isinstance((v := engine.verdict(r)), str)})
    shared = set.intersection(*(set(q) for q in queues))
    print('::notice title=Gemini history unresolved reports::' + json.dumps({
        'queue_sizes': [len(q) for q in queues], 'common_ids': len(shared),
        'same_role': sum(len({q[key][0] for q in queues}) == 1 for key in shared),
        'latest_retry_counts': sorted((v, x, y) for v, x, y in queues[-1].values())[:10]}))
    for day, states in days.items():
        if not states:
            print(f'::notice title=Gemini history {day}::No live snapshots')
            continue
        times = sorted(states)
        start = datetime.fromisoformat(day).replace(tzinfo=zone)
        edges = [start, *times, start + timedelta(days=1)]
        gap = max(b.timestamp() - a.timestamp() for a, b in zip(edges, edges[1:]))
        used = [states[t]['used'].get(GEMINI_MODEL, 0) for t in times]
        clear = sum(all(states[t].get(k) == 0 for k in ('unread', 'second', 'expert', 'waiting')) for t in times)
        summary = dict(snapshots=len(times), first=times[0].strftime('%H:%M'), last=times[-1].strftime('%H:%M'),
                       max_gap_minutes=round(gap / 60, 1), peak_used=max(used), final_cap=states[times[-1]]['caps'].get(GEMINI_MODEL),
                       counter_decreases=sum(b < a for a, b in zip(used, used[1:])), clear_reader_queue=clear,
                       rested_snapshots=sum(bool(states[t]['rested'].get(GEMINI_MODEL)) for t in times))
        print(f'::notice title=Gemini history {day}::' + json.dumps(summary))


if __name__ == '__main__':
    snapshot = json.loads(Path('archive-inventory.json').read_text())['snapshot']
    if snapshot != subprocess.check_output(['git', 'rev-parse', 'origin/main'], text=True).strip():
        raise ValueError('Inventory is not the checked-out main snapshot')
    def load(name):
        return json.loads(subprocess.check_output(['git', 'show', f'{snapshot}:data/{name}.json']))
    result = audit(load('llmstate'), load('triage')['wait'], datetime.now(timezone.utc))
    print('::notice title=Archive allowance estimate::' + json.dumps(result))
    print('::notice title=Live reading holds::' + json.dumps(live_blockers(load('incidents'), load('llmstate'))))
    from v4_provider_pilot import collector_idle, gemini_spare, verified_retry_hold
    verified = verified_retry_hold(load('llmstate'), datetime.now(timezone.utc), load('triage')['wait'])
    print('::notice title=Held second simulation::' + json.dumps(dict(
        verified_retry_hold=verified, collector_idle=collector_idle(), pilot_ready=gemini_spare(), sent=0)))
    daily_history(snapshot, datetime.now(timezone.utc))
