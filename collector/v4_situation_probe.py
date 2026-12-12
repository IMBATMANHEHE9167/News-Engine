"""Compare a de-identified historical weather report with the existing Situations form."""
import json
from pathlib import Path

import llm
from v4_form_probe import GROQ_MODEL, groq_form


if __name__ == '__main__':
    record = {'id': '1m5kegc', 'd': '2026-09-22T19:06:45Z',
              't': 'Heavy rain and waterlogging in Pimpri-Chinchwad'}
    text = 'Following a dry spell, heavy rain caused waterlogging in several Pimpri-Chinchwad localities.'
    instructions = (llm.SITUATION + '\nCopy the supplied report id exactly. The publication timestamp alone '
                    'does not establish when the event began. Leave starts empty unless the text dates it.')
    form = groq_form(record, text, instructions=instructions, schema=llm.SIT_SCHEMA['items'])
    checks = {'id': form.get('id') == record['id'], 'is_situation': form.get('is_situation') is True,
              'kind': form.get('kind') == 'emergency', 'unstated_start': form.get('starts') == ''}
    if not all(checks.values()):
        raise ValueError('Historical reading failed fields: ' + ', '.join(k for k, ok in checks.items() if not ok))
    reading = {'report': record['id'], 'model': GROQ_MODEL, 'version': llm.SIT_VERSION,
               'input': 'reviewed weather paraphrase', 'kind': form['kind'], 'starts': form['starts']}
    path = Path('historical-situation-probe.json')
    path.write_text(json.dumps(reading), encoding='utf-8')
    if json.loads(path.read_text(encoding='utf-8')) != reading:
        raise ValueError('Saved reading did not round-trip')
