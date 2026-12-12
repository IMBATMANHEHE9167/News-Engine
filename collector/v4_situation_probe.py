"""Compare a de-identified historical weather report with the existing Situations form."""
import json
from pathlib import Path

import llm
from v4_form_probe import GROQ_MODEL, groq_form


if __name__ == '__main__':
    record = {'id': '1m5kegc', 'd': '2026-09-22T19:06:45Z',
              't': 'Heavy rain and waterlogging in Pimpri-Chinchwad'}
    text = 'Following a dry spell, heavy rain caused waterlogging in several Pimpri-Chinchwad localities.'
    form = groq_form(record, text, instructions=llm.SITUATION, schema=llm.SIT_SCHEMA['items'])
    if (form.get('id') != record['id'] or form.get('is_situation') is not True
            or form.get('kind') != 'emergency' or form.get('starts') != ''):
        raise ValueError('Reading disagrees with the reviewed location report on identity, flood classification or unstated start date')
    reading = {'report': record['id'], 'model': GROQ_MODEL, 'version': llm.SIT_VERSION,
               'input': 'reviewed weather paraphrase', 'kind': form['kind'], 'starts': form['starts']}
    path = Path('historical-situation-probe.json')
    path.write_text(json.dumps(reading), encoding='utf-8')
    if json.loads(path.read_text(encoding='utf-8')) != reading:
        raise ValueError('Saved reading did not round-trip')
