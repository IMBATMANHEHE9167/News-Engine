"""Archive progress keyed by source report ID and frozen reading-form version."""
import json
import re
import sqlite3
from contextlib import closing


VEHICLE_MENTION = re.compile(
    r'\b(?:cars?|trucks?|buses|bus|motorcycles?|scooters?|autorickshaws?|tractors?|vans?|bicycles?|trains?)\b'
    r'|(?:मोटारसायकल|दुचाकी|चारचाकी|मोटारगाडी|ट्रक|ट्रॅक्टर|रिक्षा|सायकल)', re.I)


def gemini_allowance(snapshot, clock):
    """Read the live queue and same-day extra usage afresh on each check."""
    from v4_provider_pilot import gemini_headroom

    def available():
        try:
            state, waiting, extra = snapshot()
            if not isinstance(waiting, list):
                return False
            return gemini_headroom(state, clock(), additional_used=extra, live_pending=len(waiting)) > 0
        except (OSError, ValueError, TypeError, KeyError):
            return False
    return available


class GeminiBudget:
    """Reserve one request per report in the same SQLite file as the reading."""
    def __init__(self, snapshot, clock):
        self.snapshot = snapshot
        self.clock = clock

    def limits(self, db=None, *, read_only=False):
        from v4_provider_pilot import gemini_headroom, GEMINI_MODEL
        try:
            state, waiting, extra = self.snapshot()
            now = self.clock()
            if db is not None:
                from zoneinfo import ZoneInfo
                day = now.astimezone(ZoneInfo('America/Los_Angeles')).date().isoformat()
                used = state['used'].get(GEMINI_MODEL, 0)
                if now.tzinfo is None or state['day'] != day or type(used) is not int or used < 0:
                    return None
                if not read_only:
                    db.execute('CREATE TABLE IF NOT EXISTS archive_live_peak (day TEXT, model TEXT, '
                               'used INTEGER NOT NULL CHECK(used >= 0), PRIMARY KEY(day, model))')
                    db.execute('INSERT INTO archive_live_peak VALUES (?, ?, ?) '
                               'ON CONFLICT(day, model) DO UPDATE SET used=excluded.used '
                               'WHERE excluded.used > archive_live_peak.used', (day, GEMINI_MODEL, used))
                elif not db.execute("SELECT 1 FROM sqlite_master WHERE name='archive_live_peak'").fetchone():
                    return None
                previous = db.execute('SELECT used FROM archive_live_peak WHERE day=? AND model=?',
                                      (day, GEMINI_MODEL)).fetchone()
                if previous:
                    state = dict(state, used={GEMINI_MODEL: max(used, previous[0])})
                # Off-ledger usage can fall independently of live usage when a
                # stale snapshot is restored. Preserve both daily peaks.
                if type(extra) is not int or extra < 0:
                    return None
                if not read_only:
                    db.execute('CREATE TABLE IF NOT EXISTS archive_extra_peak (day TEXT, model TEXT, '
                               'used INTEGER NOT NULL CHECK(used >= 0), PRIMARY KEY(day, model))')
                    db.execute('INSERT INTO archive_extra_peak VALUES (?, ?, ?) '
                               'ON CONFLICT(day, model) DO UPDATE SET used=excluded.used '
                               'WHERE excluded.used > archive_extra_peak.used', (day, GEMINI_MODEL, extra))
                elif not db.execute("SELECT 1 FROM sqlite_master WHERE name='archive_extra_peak'").fetchone():
                    return None
                prior_extra = db.execute('SELECT used FROM archive_extra_peak WHERE day=? AND model=?',
                                         (day, GEMINI_MODEL)).fetchone()
                if prior_extra:
                    extra = max(extra, prior_extra[0])
            if isinstance(waiting, list):
                # Keep room for six separate scheduled observations each day.
                if type(extra) is int and extra >= 0:
                    free = gemini_headroom(state, now, additional_used=extra + 6,
                                           live_pending=len(waiting))
                    if free:
                        return state['day'], GEMINI_MODEL, free
        except (AttributeError, OSError, ValueError, TypeError, KeyError):
            pass
        return None

    def check(self, db, key, *, reserve):
        before = db.total_changes
        limits = self.limits(db)
        changed = db.total_changes > before
        if not limits:
            return False, changed
        day, model, free = limits
        db.execute('CREATE TABLE IF NOT EXISTS archive_requests (report TEXT, version INTEGER, '
                   'day TEXT NOT NULL, model TEXT NOT NULL, PRIMARY KEY(report, version))')
        if reserve:
            db.execute('INSERT INTO archive_requests VALUES (?, ?, ?, ?)', (*key, day, model))
        elif not db.execute('SELECT 1 FROM archive_requests WHERE report=? AND version=? AND day=? AND model=?',
                            (*key, day, model)).fetchone():
            return False, changed
        allowed = self.reserved(db, day, model) <= free
        if reserve and not allowed:
            db.execute('DELETE FROM archive_requests WHERE report=? AND version=?', key)
        return allowed, changed

    @staticmethod
    def reserved(db, day, model):
        # Dedicated Gemini checkpoints must account for every reading, including
        # interrupted attempts. A missing ledger must never reset the daily budget.
        if db.execute('SELECT 1 FROM readings AS r LEFT JOIN archive_requests AS q '
                      'ON r.report=q.report AND r.version=q.version '
                      'WHERE q.report IS NULL LIMIT 1').fetchone():
            raise ValueError('Reading has no quota reservation')
        if db.execute('SELECT 1 FROM archive_requests AS q LEFT JOIN readings AS r '
                      'ON r.report=q.report AND r.version=q.version '
                      'WHERE r.report IS NULL OR q.model != ? OR q.day > ? '
                      'OR date(q.day) IS NULL OR date(q.day) != q.day LIMIT 1', (model, day)).fetchone():
            raise ValueError('Invalid quota reservation')
        count, = db.execute('SELECT COUNT(*) FROM archive_requests WHERE day=? AND model=?', (day, model)).fetchone()
        return count


def form_revision():
    """Distinguish experimental forms before the production version changes."""
    import llm

    return llm.form_revision()


def retirement_evidence(facts, text):
    """Limit the English sector correction to an explicit subject of the report."""
    titles = r'retired (teacher|lecturer|bank (?:officer|clerk|manager))\b'
    if not re.search(r'\b' + titles, text, re.I):
        return
    # A reference to a witness, adviser or impersonated official is insufficient.
    subjects = re.findall(
        r'(?:^|[.!?\n])\s*(?:(?:a|the)\s+)?' + titles +
        r'\s+(?:was (?:duped|defrauded|cheated)\b|lost (?:money\b|(?:rs\.?|₹)\s*\d)|'
        r'reported an online (?:investment|purchase) scam to police[.!?]?(?=\s*(?:\n|$)))',
        text, re.I)
    sectors = {'banking' if title.lower().startswith('bank ') else 'education' for title in subjects}
    prior = facts.get('retired_from_sector')
    if len(sectors) == 1 and (prior is None or prior in sectors):
        facts['retired_from_sector'] = next(iter(sectors))
    elif prior is not None and (sectors or prior in ('education', 'banking')):
        facts.pop('retired_from_sector')


def archive_view(answer, text, *, headline=None, article_channel=None):
    """Reapply evidence checks without changing the provider's stored answer."""
    import engine

    result = dict(answer)
    facts = dict(answer.get('facts', {}))
    if headline is None:
        result['c'] = engine.fraud_category(answer['c'], text)
    else:
        if article_channel not in ('fraud', 'cyber'):
            article_channel = engine.fraud_channel(text, include_category_labels=False)
        result['c'] = engine.fraud_category(answer['c'], headline, answer.get('cl') or '',
                                            answer.get('s') or '', article_channel=article_channel)
    if result['c'] == 'accident' and not facts.get('vehicle_classes') and VEHICLE_MENTION.search(text):
        # A mention can concern a bystander or a response vehicle. Flag it for reading, never infer involvement.
        result['review_fields'] = ['vehicle_classes']
    if result['c'] == 'fraud' and re.search(r'\bonline purchase scam\b', text, re.I):
        result['c'] = 'cyber'
    if headline is not None:
        summary = answer.get('s') or ''
        result['c'] = engine.bribery_category(result['c'], headline, answer.get('cl') or '', summary)
        result['c'] = engine.disappearance_category(result['c'], headline, summary)
    if result['c'] != answer['c']:
        # Keep shared facts but do not count fields scoped to the former category.
        import llm
        previous = llm.CATEGORY_FIELDS.get(answer['c'], {})
        current = llm.CATEGORY_FIELDS.get(result['c'], {})
        for key in previous.keys() - current.keys():
            facts.pop(key, None)
    engine.check_registering_force(facts, text)
    if result['c'] == 'cyber':
        retirement_evidence(facts, text)
    result['facts'] = facts
    return result


def cyber_candidates(form):
    """Keep only typed, unverified answers that an offline fraud classification would drop."""
    import llm
    if form.get('type') != 'fraud' or form.get('kind') not in ('new_incident', 'development'):
        return {}
    fields = {k: form[k] for k, spec in llm.CATEGORY_FIELDS['cyber'].items()
              if k in form and (isinstance(spec, list) or spec in ('date', 'count', 'yes_no'))}
    if not fields:
        return {}
    projected = llm.compact(dict(fields, kind=form['kind'], type='cyber'), 'validation')
    return {k: v for k, v in projected.get('facts', {}).items() if k in fields}


def read_archive_report(database, record, text, model, fetch_forms, *, checkpoint, can_claim=None,
                        evidence_digest=None, dispatch_allowed=None):
    """Use the collector's form format and return only a matching, validated reading."""
    import llm

    if isinstance(can_claim, GeminiBudget):
        from v4_provider_pilot import GEMINI_MODEL
        if model != GEMINI_MODEL or checkpoint is None:
            raise ValueError('Gemini reservation requires the matching model and a checkpoint')

    class UnusableForm(ValueError):
        """Only an invalid provider reply may become a held claim here."""

    candidates = {}

    def read_one(report):
        forms = fetch_forms([(report, text)])
        if not isinstance(forms, dict) or forms.keys() != {report['id']}:
            raise UnusableForm('Expected one archive answer for the requested report')
        form = forms[report['id']]
        if not isinstance(form, dict) or form.get('id') != report['id'] or form.get('kind') not in llm.KINDS:
            raise UnusableForm('Missing or mismatched archive form')
        if form['kind'] != 'not_incident' and form.get('type') not in llm.TYPES:
            raise UnusableForm('Unknown archive category')
        candidates.update(cyber_candidates(form))
        saved = llm.compact(form, model)
        if isinstance(forms, ArchiveForms):
            saved['body_chars'] = forms.body_chars
            saved['sent_chars'] = forms.sent_chars
        return saved

    try:
        state, saved = process_report(database, record, llm.VERSION, read_one, checkpoint=checkpoint,
                                      revision=form_revision(), can_claim=can_claim, evidence_digest=evidence_digest,
                                      dispatch_allowed=dispatch_allowed, cyber_review=candidates)
    except UnusableForm:
        # The request already consumed its reservation. Keep the unanswered claim.
        return 'needs_review', None
    if saved is None:
        return state, None
    if not compatible_form(saved, form_revision()):
        return 'needs_review', None
    headline = record.get('t') or ''
    body = text or ''
    view = archive_view(saved, headline + '\n' + body, headline=headline, article_channel=record.get('fc'))
    if 'body_chars' in saved or 'sent_chars' in saved:
        if input_scope(saved) == 'unknown' or len(body) != saved['body_chars']:
            return 'needs_review', None
        view['evidence_delta'] = evidence_delta(saved, headline, body)
    return state, view


def evidence_delta(saved, headline, body):
    """Compare rule outputs without importing a previously inferred channel."""
    if input_scope(saved) not in ('full', 'excerpt') or saved['body_chars'] != len(body):
        raise ValueError('Unverified reader input length')
    if saved['sent_chars'] == len(body):
        return dict(category_changed=False, changed_facts=[], added_review=[], removed_review=[])
    visible = archive_view(saved, headline + '\n' + body[:saved['sent_chars']], headline=headline)
    complete = archive_view(saved, headline + '\n' + body, headline=headline)
    a, b = visible['facts'], complete['facts']
    return dict(category_changed=visible['c'] != complete['c'],
                changed_facts=sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k)),
                added_review=sorted(set(complete.get('review_fields', [])) - set(visible.get('review_fields', []))),
                removed_review=sorted(set(visible.get('review_fields', [])) - set(complete.get('review_fields', []))))


def compatible_form(saved, revision):
    """Apply the same form checks during replay and checkpoint accounting."""
    import llm
    return (saved is not None and saved.get('form_revision') == revision
            and saved.get('c') in (llm.TYPES if saved['ok'] else ['none'])
            and isinstance(saved.get('facts', {}), dict))


def valid_compact(answer, version):
    return (isinstance(answer, dict) and type(answer.get('v')) is type(version)
            and answer['v'] == version and type(answer.get('ok')) is bool)


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('Duplicate field in saved reading')
    return fields


def matches_schema(value, schema):
    """Check the declared reading format without emitting any response values."""
    if value is None:
        return schema.get('nullable') is True
    kind = schema['type']
    if kind == 'OBJECT':
        return (isinstance(value, dict) and set(schema.get('required', ())) <= value.keys()
                and all(matches_schema(value[k], spec) for k, spec in schema['properties'].items() if k in value))
    if kind == 'ARRAY':
        return isinstance(value, list) and all(matches_schema(item, schema['items']) for item in value)
    if kind == 'STRING':
        return isinstance(value, str) and ('enum' not in schema or value in schema['enum'])
    if kind == 'BOOLEAN':
        return type(value) is bool
    if kind == 'INTEGER':
        return type(value) is int
    if kind == 'NUMBER':
        import math
        return type(value) is int or (type(value) is float and math.isfinite(value))
    return False


def single_gemini_answer(response):
    """Treat incomplete or ambiguous single-report replies as unanswered claims."""
    try:
        candidates = response['candidates']
        if not isinstance(candidates, list) or len(candidates) != 1:
            return []
        candidate = candidates[0]
        if candidate['finishReason'] != 'STOP':
            return []
        parts = candidate['content']['parts']
        if not isinstance(parts, list) or len(parts) != 1 or not isinstance(parts[0], dict):
            return []
        text = parts[0]['text']
        if not isinstance(text, str) or parts[0].get('thought'):
            return []
        forms = json.loads(text, object_pairs_hook=unique_fields)
        if not isinstance(forms, list) or len(forms) != 1 or not isinstance(forms[0], dict):
            return []
        json.dumps(forms, allow_nan=False)
        return forms
    except (KeyError, TypeError, ValueError, RecursionError):
        return []


def valid_clock(value):
    import engine
    return engine.valid_clock(value)


def complete_gemini_answer(response):
    import llm
    forms = single_gemini_answer(response)
    if not forms or not matches_schema(forms[0], llm.ITEM):
        return []
    form = forms[0]
    excluded = form['kind'] == 'not_incident'
    if excluded != (form['not_reason'] != 'none'):
        return []
    if not excluded and form['type'] == 'none':
        return []
    if form.get('offenders') is not None and form['offenders'] < 0:
        return []
    if not valid_clock(form['time']):
        return []
    day = form['incident_date'].strip()
    if (day or form['incident_date_certain']) and not llm.E.valid_day(day):
        return []
    return forms


class ArchiveForms(dict):
    """Local request measurements kept outside provider-controlled JSON."""
    def __init__(self, forms, body_chars, sent_chars):
        super().__init__(forms)
        self.body_chars = body_chars
        self.sent_chars = sent_chars


def input_scope(saved):
    if saved is None:
        return 'held'
    size, sent = saved.get('body_chars'), saved.get('sent_chars')
    if type(size) is not int or type(sent) is not int or not 120 <= sent <= size:
        return 'unknown'
    return 'full' if sent == size else 'excerpt'


def read_gemini_one(key, model, batch):
    import llm
    if len(batch) != 1:
        raise ValueError('Expected one archive report')
    # Structured bodies verified by the archive can be shorter than live extracts.
    if not isinstance(batch[0][1], str) or len(batch[0][1].strip()) < 120:
        raise ValueError('Archive reader requires a verified article body')
    size = len(batch[0][1])
    sent = len(llm.reader_body(batch[0][1], minimum_chars=120))
    forms = llm.read(key, model, batch, decode=complete_gemini_answer, minimum_chars=120)
    return ArchiveForms(forms, size, sent)


def pending_cyber_review(database, report_id, evidence_digest):
    """Return unverified suggestions only for the same article and current form."""
    from pathlib import Path
    import llm
    if not isinstance(evidence_digest, str) or not re.fullmatch('[0-9a-f]{64}', evidence_digest):
        return None
    revision = form_revision()
    uri = Path(database).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute('BEGIN')
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_cyber_review'").fetchone():
            return None
        rows = db.execute(
            'SELECT r.answer, c.candidates FROM archive_cyber_review c '
            'JOIN readings r USING(report, version) JOIN archive_evidence e USING(report, version) '
            'JOIN archive_forms f ON f.version=c.version AND f.revision=c.revision '
            'WHERE c.report=? AND c.version=? AND c.revision=? AND e.digest=? LIMIT 2',
            (report_id, llm.VERSION, revision, evidence_digest)).fetchall()
    if len(rows) != 1:
        return None
    answer = restored_answer(rows[0][0], llm.VERSION)
    if not compatible_form(answer, revision) or answer['c'] != 'fraud':
        return None
    try:
        values = json.loads(rows[0][1], object_pairs_hook=unique_fields)
        if not isinstance(values, dict) or not values:
            return None
        checked = cyber_candidates(dict(values, type='fraud', kind='new_incident'))
        return checked if checked == values else None
    except (ValueError, TypeError, RecursionError):
        return None


def restored_answer(raw, version):
    """Invalid or unfinished claims remain held, never sent to the reader again."""
    if not isinstance(raw, str):
        return None
    try:
        answer = json.loads(raw, object_pairs_hook=unique_fields)
        if not valid_compact(answer, version):
            return None
        json.dumps(answer, allow_nan=False)
        return answer
    except (ValueError, RecursionError):
        return None


def process_report(database, record, version, read, *, checkpoint=None, revision=None, can_claim=None,
                   evidence_digest=None, dispatch_allowed=None, cyber_review=None):
    """Claim before calling the provider. An interrupted claim requires reconciliation."""
    key = (record['id'], version)
    with closing(sqlite3.connect(database, timeout=30)) as db:
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS readings (report TEXT NOT NULL, '
                       'version INTEGER NOT NULL, answer TEXT, PRIMARY KEY(report, version))')
            if revision is not None:
                # Bind each version before claiming anything. A prompt edit without a
                # version bump must neither reuse stale answers nor spend another call.
                db.execute('CREATE TABLE IF NOT EXISTS archive_forms '
                           '(version INTEGER PRIMARY KEY, revision TEXT NOT NULL)')
                added = db.execute('INSERT OR IGNORE INTO archive_forms VALUES (?, ?)',
                                   (version, revision)).rowcount
                if added and db.execute('SELECT 1 FROM readings WHERE version=? LIMIT 1', (version,)).fetchone():
                    from pathlib import Path
                    if Path(database).stem not in (f'archive-form-probe-{revision}', f'fictional-cyber-{revision}'):
                        raise ValueError('Archive checkpoint has no verified form revision')
                stored, = db.execute('SELECT revision FROM archive_forms WHERE version=?', (version,)).fetchone()
                if stored != revision:
                    raise ValueError('Archive form changed without a version bump')
            claimed = db.execute('INSERT INTO readings(report, version) VALUES (?, ?) '
                                 'ON CONFLICT(report, version) DO NOTHING', key).rowcount
            db.execute('CREATE TABLE IF NOT EXISTS archive_evidence (report TEXT, version INTEGER, '
                       'digest TEXT NOT NULL, PRIMARY KEY(report, version))')
            if claimed and evidence_digest is not None:
                db.execute('INSERT INTO archive_evidence VALUES (?, ?, ?)', (*key, evidence_digest))
            if not claimed:
                prior = db.execute('SELECT digest FROM archive_evidence WHERE report=? AND version=?',
                                   key).fetchone()
                if (prior[0] if prior else None) != evidence_digest:
                    return 'needs_review', None
                answer, = db.execute('SELECT answer FROM readings WHERE report=? AND version=?', key).fetchone()
                restored = restored_answer(answer, version)
                return ('saved', restored) if restored is not None else ('needs_review', None)
            if isinstance(can_claim, GeminiBudget):
                allowed, changed = can_claim.check(db, key, reserve=True)
                if not allowed and changed:
                    # Keep observed live use even when this report cannot be sent.
                    db.execute('DELETE FROM archive_evidence WHERE report=? AND version=?', key)
                    db.execute('DELETE FROM readings WHERE report=? AND version=?', key)
                    db.commit()
                    if checkpoint is not None:
                        checkpoint(database)
                    return 'deferred', None
            else:
                allowed = can_claim is None or can_claim() is True
            if not allowed:
                db.rollback()
                return 'deferred', None
        if checkpoint is not None:
            checkpoint(database)
        # A live request may have arrived while the claim was being persisted.
        # Release only before invoking the reader. Later errors remain uncertain.
        if isinstance(can_claim, GeminiBudget):
            with db:
                allowed, changed = can_claim.check(db, key, reserve=False)
                # A new peak must be checkpointed before another dispatch.
                allowed = allowed and not changed
        else:
            allowed = can_claim is None or can_claim() is True
        if not allowed or (dispatch_allowed is not None and dispatch_allowed() is not True):
            with db:
                if isinstance(can_claim, GeminiBudget):
                    db.execute('DELETE FROM archive_requests WHERE report=? AND version=?', key)
                db.execute('DELETE FROM archive_evidence WHERE report=? AND version=?', key)
                released = db.execute('DELETE FROM readings WHERE report=? AND version=? AND answer IS NULL',
                                      key).rowcount
                if released != 1:
                    raise RuntimeError('Archive claim changed before dispatch')
            if checkpoint is not None:
                checkpoint(database)
            return 'deferred', None
        reading = read(record)
        if not valid_compact(reading, version):
            raise ValueError('Invalid compact reading or wrong form version')
        with db:
            updated = db.execute('UPDATE readings SET answer=? WHERE report=? AND version=? AND answer IS NULL',
                                 (json.dumps(reading, allow_nan=False), *key)).rowcount
            if updated != 1:
                raise RuntimeError('Archive claim changed during reading')
            if cyber_review:
                if (reading.get('c') != 'fraud' or not revision or reading.get('form_revision') != revision
                        or cyber_candidates(dict(cyber_review, type='fraud', kind='new_incident')) != cyber_review):
                    raise ValueError('Invalid unverified cyber fields')
                db.execute('CREATE TABLE IF NOT EXISTS archive_cyber_review (report TEXT, version INTEGER, '
                           'revision TEXT NOT NULL, candidates TEXT NOT NULL, PRIMARY KEY(report, version))')
                db.execute('INSERT INTO archive_cyber_review VALUES (?, ?, ?, ?)',
                           (*key, revision, json.dumps(cyber_review, allow_nan=False)))
        if checkpoint is not None:
            checkpoint(database)
        return 'saved', reading
