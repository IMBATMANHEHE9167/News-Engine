"""Synthetic collector checks. No provider, network, or persistent state."""
import sys
from unittest.mock import MagicMock, patch

import llm


def exercise(limit, *, size=4, retry=False, available=True, field='X'):
    session = MagicMock()
    session.pick.return_value = 'alternative'
    session.has.return_value = available
    session.time_left.return_value = True
    session.ask.return_value = None
    session.retry = retry
    rows = [dict(id=str(i), L={'m': 'first'}) for i in range(size)]
    role = 'experts' if field == 'X' else 'readers'
    used = llm._read_pass(session, role, field, rows, limit, {r['id']: 'test' for r in rows},
                          None, avoid_own=field == 'L2')
    if field == 'L2':
        session.pick.assert_called_with(role, 'first')
    assert used == session.ask.call_count
    return used, [r.get('Xx', 0) for r in rows], [r.get('Lx', 0) for r in rows]


def no_expert_available():
    row = dict(id='pending', d='2026-12-18', L=dict(m='first', v=llm.VERSION, ok=True))
    with patch.object(llm, 'Session') as session, patch.object(llm, 'finish'), patch.object(llm.E, 'verdict', return_value='expert'):
        s = session.return_value
        s.state = dict(day='2026-12-18', xx_day='2026-12-18', lx_reset=1)
        s.pace.return_value = 10
        s.pick.return_value = None
        llm.run([row], {}, None)
        s.ask.assert_not_called()
    return row.get('Xx', 0)


def successful_pass():
    session = MagicMock()
    session.pick.return_value = 'other'
    session.retry = False
    rows = [dict(id=str(i), Lx=1) for i in range(5)]
    session.ask.side_effect = [{r['id']: {'ok': True} for r in rows[:4]}, {'4': {'ok': True}}]
    with patch.object(llm, 'compact', side_effect=lambda x, m: x):
        used = llm._read_pass(session, 'experts', 'X', rows, 3, {r['id']: 'fixture' for r in rows}, None)
    assert used == session.ask.call_count == 2
    assert all(r.get('X') == {'ok': True} and 'Lx' not in r for r in rows)


if __name__ == '__main__':
    successful_pass()
    live_limit = llm.CFG['per_run']['experts']
    actual = exercise(live_limit)[0]
    print(f'::notice title=Reader configured {sys.argv[1]}::Expert limit {live_limit}, simulated requests {actual}, five successful readings in two calls')
    calls = exercise(2)[0]
    charged = no_expert_available()
    print(f'::notice title=Reader {sys.argv[1]}::Two-request budget used {calls}, unsent expert attempts {charged}')
    if sys.argv[1] == 'after':
        assert actual <= live_limit
        assert calls == 2 and charged == 0
        assert exercise(2) == (2, [1, 0, 0, 0], [1, 0, 0, 0])
        assert exercise(1, size=1) == (1, [1], [1])
        assert exercise(5, available=False) == (1, [0]*4, [0]*4)
        assert exercise(2, retry=True) == (2, [0]*4, [0]*4)
        assert exercise(2, field='L2') == (2, [0]*4, [1, 0, 0, 0])
        assert exercise(0) == (0, [0]*4, [0]*4)
