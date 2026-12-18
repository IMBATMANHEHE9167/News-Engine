"""Read-only estimate from the same Git snapshot as the current archive inventory."""
import json
import subprocess
from datetime import datetime, timezone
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


if __name__ == '__main__':
    snapshot = json.loads(Path('archive-inventory.json').read_text())['snapshot']
    if snapshot != subprocess.check_output(['git', 'rev-parse', 'origin/main'], text=True).strip():
        raise ValueError('Inventory is not the checked-out main snapshot')
    def load(name):
        return json.loads(subprocess.check_output(['git', 'show', f'{snapshot}:data/{name}.json']))
    result = audit(load('llmstate'), load('triage')['wait'], datetime.now(timezone.utc))
    print('::notice title=Archive allowance estimate::' + json.dumps(result))
