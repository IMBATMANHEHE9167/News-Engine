"""Offline two-run test of persisted quota reservations. Synthetic data only."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from v4_archive import GeminiBudget, process_report, read_archive_report, read_gemini_one, single_gemini_answer
from v4_provider_pilot import GEMINI_MODEL


def complete_fixture(key, **changes):
    form = dict(id=key, kind='not_incident', type='none', not_reason='no_specific_incident',
                incident_date='', incident_date_certain=False, victims=[], accused=[], case_label='',
                place='', locality='', police_station='', time='', part_of_day='unknown', outcome='unknown',
                weapon='none_or_unknown', method='', victim_role='', minor_involved=False,
                gang='', police_action=[], summary='', connected=[])
    return form | changes


def replay_falling_counter(folder, state, now, restoring, *, external=False):
    from datetime import timedelta
    path = folder / ('falling-extra.sqlite' if external else 'falling.sqlite')
    calls = []
    def attempt(key, used, when=now, change=None):
        snapshot = dict(state, used={GEMINI_MODEL: 70 if external else used}, updated=when.isoformat(),
                        day=when.date().isoformat())
        extra = max(0, used - 70) if external else 0
        budget = GeminiBudget(lambda: (snapshot, [], extra), lambda: when)
        def checkpoint(_):
            nonlocal extra
            if external and change is not None:
                extra = change - 70
            elif change is not None:
                snapshot['used'] = {GEMINI_MODEL: change}
        def read(row):
            calls.append(row['id'])
            return dict(v=1, ok=True)
        return process_report(path, dict(id=key), 1, read, checkpoint=checkpoint, can_claim=budget)[0]
    if not restoring:
        assert attempt('first', 72) == 'saved'
        assert attempt('next', 72, change=73) == 'deferred'
        assert calls == ['first']
    else:
        assert path.is_file()
        assert attempt('first', 0) == 'saved'
        assert attempt('next', 0) == 'deferred'
        assert calls == []
        tomorrow = now + timedelta(days=1)
        assert attempt('next', 73, tomorrow) == 'saved'
        assert attempt('third', 0, tomorrow) == 'deferred'
        assert calls == ['next']
    print(f'::notice title=Daily peak::External={external}, restoring={restoring}, simulated calls={calls}')


def replay_reduced_allowance(folder, state, now, restoring):
    """Only release an unsent reservation. Keep uncertain requests across runners."""
    import sqlite3
    from contextlib import closing
    path = folder / 'reduced.sqlite'
    snapshot = dict(state)
    budget = GeminiBudget(lambda: (snapshot, [], 0), lambda: now)
    calls, checkpoints = [], []

    def read(row):
        calls.append(row['id'])
        if row['id'] == 'interrupted':
            raise TimeoutError('Simulated lost response')
        return dict(v=1, ok=True)

    def reserve(key, checkpoint=checkpoints.append):
        return process_report(path, dict(id=key), 1, read, checkpoint=checkpoint,
                              can_claim=budget, evidence_digest='synthetic')

    def ledger():
        with closing(sqlite3.connect(path)) as db:
            return tuple(db.execute('SELECT count(*) FROM ' + table).fetchone()[0]
                         for table in ('readings', 'archive_requests', 'archive_evidence'))

    if not restoring:
        try:
            reserve('interrupted')
        except TimeoutError:
            pass
        else:
            raise AssertionError('Expected simulated timeout')
        assert ledger() == (1, 1, 1)
        def reduce(db):
            checkpoints.append(ledger())
            snapshot['caps'] = {GEMINI_MODEL: 99}
        assert reserve('unsent', reduce) == ('deferred', None)
        assert checkpoints == [path, (2, 2, 2), (1, 1, 1)]
        assert calls == ['interrupted']
    else:
        assert path.is_file()
        snapshot['caps'] = {GEMINI_MODEL: 99}
    assert ledger() == (1, 1, 1)
    assert reserve('interrupted') == ('needs_review', None)
    assert reserve('unsent') == ('deferred', None)
    assert ledger() == (1, 1, 1)
    if restoring:
        assert not calls and not checkpoints
        snapshot['caps'] = {GEMINI_MODEL: 100}
        assert reserve('unsent')[0] == 'saved'
        assert reserve('interrupted') == ('needs_review', None)
        assert reserve('overflow') == ('deferred', None)
        assert calls == ['unsent'] and checkpoints == [path, path]
        assert ledger() == (2, 2, 2)
    print(f'::notice title=Reduced allowance::Restoring={restoring}, simulated calls={calls}')


def replay_lost_release(folder, state, now, restoring):
    """A failed publication of an unsent release leaves the remote claim uncertain."""
    import sqlite3
    from contextlib import closing
    from shutil import copyfile
    remote = folder / 'unpublished-release.sqlite'
    snapshot = dict(state)
    budget = GeminiBudget(lambda: (snapshot, [], 0), lambda: now)
    history = []

    def never_send(row):
        raise AssertionError('Unverified release was dispatched')

    def publish(path):
        history.append('attempt')
        if len(history) == 2:
            raise OSError('Simulated remote publication failure')
        copyfile(path, remote)
        snapshot['caps'] = {GEMINI_MODEL: 97}

    def attempt(path):
        return process_report(path, dict(id='ambiguous'), 1, never_send,
                              can_claim=budget, checkpoint=publish)

    if not restoring:
        local = folder / 'local-release.sqlite'
        try:
            attempt(local)
        except OSError as exc:
            assert str(exc) == 'Simulated remote publication failure'
        else:
            raise AssertionError('Lost publication went unnoticed')
        with closing(sqlite3.connect(local)) as db:
            assert db.execute('SELECT count(*) FROM readings').fetchone() == (0,)
        assert len(history) == 2
    assert remote.is_file()
    assert attempt(remote) == ('needs_review', None)
    with closing(sqlite3.connect(remote)) as db:
        assert db.execute('SELECT report, answer FROM readings').fetchall() == [('ambiguous', None)]
        assert db.execute('SELECT report FROM archive_requests').fetchall() == [('ambiguous',)]
    if restoring:
        assert not history
    print(f'::notice title=Lost release::Restoring={restoring}, remote claim held, zero dispatches')


def check_gemini_reader():
    import llm
    from v4_archive import complete_gemini_answer
    from unittest.mock import patch
    batch = [(dict(id='sample', d='2026-12-17', t='Synthetic report'), 'x' * 120)]
    form = complete_fixture('sample')
    part = dict(text=json.dumps([form]))
    candidate = dict(finishReason='STOP', content=dict(parts=[part]))
    def decoded(answer):
        content = dict(parts=[dict(text=json.dumps([answer]))])
        return complete_gemini_answer(dict(candidates=[dict(candidate, content=content)]))
    assert not decoded(dict(form, not_reason='none'))
    for kind in ('new_incident', 'development'):
        incident = dict(form, kind=kind, type='accident', not_reason='none')
        assert decoded(incident) == [incident]
        assert not decoded(dict(incident, type='none'))
        assert not decoded(dict(incident, not_reason='other'))
        for certain in (True, False):
            dated = dict(incident, incident_date='2024-02-29', incident_date_certain=certain)
            assert decoded(dated) == [dated]
            for day in ('2026-02-29', '2026-04-31', '2026-01', 'unknown'):
                assert not decoded(dict(dated, incident_date=day))
        assert not decoded(dict(incident, incident_date_certain=True))
    print('::notice title=Archive date format::Valid leap dates retained, empty certain and impossible dates held')
    for clock in ('00:00', '10:30', '23:59', ''):
        for count in (None, 0, 2):
            raw = dict(incident, time=clock, offenders=count, part_of_day='unknown')
            assert decoded(raw) == [raw]
            stored = llm.compact(raw, 'synthetic')
            assert stored.get('tm','') == clock and stored.get('n') == count
            assert not stored.get('pd')
    for clock in ('24:00', '00:60', '12:30 pm', '9:30', '10:30:00', ' ', 'unknown'):
        assert not decoded(dict(incident, time=clock))
        stored = llm.compact(dict(incident, time=clock, part_of_day='morning', offenders=2), 'synthetic')
        assert 'tm' not in stored and stored['pd'] == 'morning' and stored['n'] == 2
    for count in (-1, True, '2', 2.5):
        assert not decoded(dict(incident, offenders=count))
        stored = llm.compact(dict(incident, time='00:00', offenders=count), 'synthetic')
        assert 'n' not in stored and stored['tm'] == '00:00'
    for period in ('dawn', 'Morning', None, 1, []):
        stored = llm.compact(dict(incident, time='10:30', part_of_day=period, offenders=0), 'synthetic')
        assert 'pd' not in stored and stored['tm'] == '10:30' and stored['n'] == 0
    from v4_form_probe import field_result
    from v4_date_check import date_guard
    for clock in ('00:00', '23:59', '12:60', '24:00', '9:30', [], 123, None, 'unknown'):
        valid = clock in ('00:00', '23:59')
        reading = dict(ok=True, c='theft', dt='2026-12-17', dc=True, tm=clock, pd='morning')
        report = dict(id='time-check', t='CCTV footage goes viral', d='2026-12-17T08:00:00Z',
                      c='theft', L=reading)
        original = dict(reading)
        with patch.object(llm.E, 'verdict', return_value=reading):
            llm.E.apply_llm(report)
            assert bool(report.get('ip')) == valid
            assert (' about ' in llm._side(report)) == valid
            assert (date_guard(report, reading, reading['dt']) == 'footage') == (not valid)
            if valid:
                assert report['h'] == int(clock[:2])
            else:
                assert 'h' not in report and report['b'] == 'morning'
        assert reading == original
    assert field_result({'offenders': -1}, 'offenders', 2) == 'invalid'
    print('::notice title=Archive time and count::12 combinations preserved without inferring period, 11 invalid answers held')
    for reason in llm.WHY:
        if reason != 'none':
            excluded = dict(form, not_reason=reason)
            assert decoded(excluded) == [excluded]
    print('::notice title=Archive classification::Five contradictory replies held, valid reasons preserved')
    with patch.object(llm, 'call', return_value=dict(candidates=[candidate])) as dispatch:
        for invalid in ([], batch * 2, [(batch[0][0], 'x' * 119)]):
            try:
                read_gemini_one('synthetic', GEMINI_MODEL, invalid)
            except ValueError:
                continue
            raise AssertionError('Invalid archive batch accepted')
        dispatch.assert_not_called()
        assert read_gemini_one('synthetic', GEMINI_MODEL, batch) == {'sample': form}
        dispatch.assert_called_once()
        assert batch[0][1] in dispatch.call_args.args[2]['contents'][0]['parts'][0]['text']
        llm.read('synthetic', GEMINI_MODEL, batch)
        assert batch[0][1] not in dispatch.call_args.args[2]['contents'][0]['parts'][0]['text']
        limit = llm.CFG['chars']
        assert limit >= 200
        for size in (199, 200, limit, limit + 1):
            text = 'क' * (size - 1) + 'अ'
            fixture = [(batch[0][0], text)]
            for archive in (True, False):
                dispatch.reset_mock()
                reader = read_gemini_one if archive else llm.read
                assert reader('synthetic', GEMINI_MODEL, fixture) == {'sample': form}
                dispatch.assert_called_once()
                prompt = dispatch.call_args.args[2]['contents'][0]['parts'][0]['text']
                supplied = prompt.split('Text: ', 1)[1]
                if archive or size >= 200:
                    assert supplied == text[:limit]
                else:
                    assert 'not available' in supplied and 'क' not in supplied
        print(f'::notice title=Article input boundaries::Archive 120, live 200, cap {limit} characters, 8 paired checks')
    for parts in ([], [part, part], [dict(part, thought=True)], [dict(text='[{"x":NaN}]')],
                  [dict(text='[{"details":{"n":1,"n":2}}]')], [dict(text='[')], [None]):
        assert not single_gemini_answer(dict(candidates=[dict(candidate, content=dict(parts=parts))]))
    for reason in (None, 'SAFETY', 'MAX_TOKENS', 'OTHER'):
        assert not single_gemini_answer(dict(candidates=[dict(candidate, finishReason=reason)]))
    print('::notice title=Gemini archive controls::Short archive body retained, live fallback unchanged, 14 invalid inputs held')


def replay_rejections(folder, budget, restoring, *, through_reader=False, malformed=False, incomplete=False,
                      invalid_values=False):
    """Neither a rejected answer nor an ambiguous reply frees a spent request."""
    import sqlite3
    from contextlib import closing
    database = folder / ('reader-rejections.sqlite' if through_reader else 'rejections.sqlite')
    if malformed:
        assert through_reader
        database = folder / 'malformed.sqlite'
    if incomplete:
        assert through_reader and not malformed
        database = folder / 'incomplete.sqlite'
    if invalid_values:
        assert through_reader and not malformed and not incomplete
        database = folder / 'invalid-values.sqlite'
    calls, checkpoints = [], []

    def fetch(batch):
        assert not restoring
        (row, _), = batch
        key = row['id']
        calls.append(key)
        answer = complete_fixture(key, kind='new_incident', type='accident', not_reason='none')
        if through_reader:
            import llm
            from unittest.mock import patch
            replies = [answer, dict(answer, kind='not_incident')] if key == 'extra' else [dict(answer, id='other')]
            response = dict(candidates=[dict(finishReason='STOP', content=dict(parts=[dict(text=json.dumps(replies))]))])
            if invalid_values:
                answer.update({'time':'24:61'} if key == 'extra' else {'offenders':-1})
                response['candidates'][0]['content']['parts'][0]['text'] = json.dumps([answer])
                assert single_gemini_answer(response) == [answer]
            if incomplete:
                if key == 'extra':
                    del answer['incident_date_certain']
                else:
                    answer['connected'] = [{'relation': 'feud'}]
                response['candidates'][0]['content']['parts'][0]['text'] = json.dumps([answer])
                assert single_gemini_answer(response) == [answer]
            if malformed:
                candidate = response['candidates'][0]
                part = candidate['content']['parts'][0]
                part['text'] = json.dumps([answer])
                assert single_gemini_answer(response) == [answer]
                assert not single_gemini_answer(dict(candidates=[candidate, candidate]))
                if key == 'extra':
                    candidate['finishReason'] = 'MAX_TOKENS'
                else:
                    part['text'] = '[{"id":"other","id":"mismatch","kind":"not_incident"}]'
                assert llm.answer(response)[0]['id'] == key
            with patch.object(llm, 'call', return_value=response) as dispatch:
                forms = read_gemini_one('synthetic', GEMINI_MODEL, batch)
                dispatch.assert_called_once()
                assert forms == {}
                return forms
        if key == 'extra':
            return {key: answer, 'other': dict(answer, id='other')}
        return {key: dict(answer, id='other')}

    def attempt(key):
        return read_archive_report(database, dict(id=key, d='2026-12-17', t='Synthetic report'), 'x' * 120, GEMINI_MODEL, fetch,
                                   checkpoint=checkpoints.append, can_claim=budget)

    for key in ('extra', 'mismatch'):
        assert attempt(key) == ('needs_review', None)
        assert attempt(key) == ('needs_review', None)
    assert attempt('overflow') == ('deferred', None)
    assert calls == ([] if restoring else ['extra', 'mismatch'])
    assert checkpoints == [database] * len(calls)
    with closing(sqlite3.connect(database)) as db:
        assert db.execute('SELECT count(*), count(answer) FROM readings').fetchone() == (2, 0)
        assert db.execute('SELECT count(*) FROM archive_requests').fetchone() == (2,)
    title = 'Incomplete archive answers' if incomplete else 'Rejected archive answers'
    if invalid_values:
        title = 'Invalid clock and count'
    print(f'::notice title={title}::Reader={through_reader}, malformed={malformed}, restoring={restoring}, '
          f'{len(calls)} simulated calls, two reservations, zero stored answers')


def replay_forms(folder, budget, state, restoring):
    """Exercise the actual compact form and evidence rules across runners."""
    database = folder / 'forms.sqlite'
    calls = []
    checkpoints = []

    def fetch(batch):
        assert not restoring
        (row, _), = batch
        key = row['id']
        calls.append(key)
        if key == 'timeout':
            raise TimeoutError()
        return {key: dict(id=key, kind='new_incident', type='accident',
                          registering_force='pune_rural', ambulance_minutes=0)}

    def attempt(key, text=''):
        return read_archive_report(database, {'id': key}, text, GEMINI_MODEL, fetch,
                                   checkpoint=checkpoints.append, can_claim=budget)

    evidence = 'Report registered by Pune Rural Police'
    if not restoring:
        state['unread'] = 1
        try:
            assert attempt('complete', evidence) == ('deferred', None)
            import sqlite3
            from contextlib import closing
            assert checkpoints == [database] and not calls
            with closing(sqlite3.connect(database)) as db:
                assert db.execute('SELECT day, model, used FROM archive_live_peak').fetchall() == [
                    (state['day'], GEMINI_MODEL, state['used'][GEMINI_MODEL])]
                assert not db.execute('SELECT 1 FROM readings').fetchone()
                assert not db.execute('SELECT 1 FROM archive_evidence').fetchone()
                assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='archive_requests'").fetchone()
            checkpoints.clear()
            assert attempt('complete', evidence) == ('deferred', None)
            assert not checkpoints and not calls
        finally:
            state['unread'] = 0
        assert attempt('complete', evidence)[0] == 'saved'
        try:
            attempt('timeout')
        except TimeoutError:
            pass
        assert calls == ['complete', 'timeout'] and checkpoints == [database] * 3

    checkpoints.clear()
    assert attempt('timeout') == ('needs_review', None)
    assert attempt('overflow') == ('deferred', None)
    # A replay may remove unsupported facts but must never edit the stored form.
    for text, supported in [(evidence, True), ('', False), (evidence, True)]:
        status, answer = attempt('complete', text)
        assert status == 'saved' and answer['c'] == 'accident'
        assert answer['facts']['ambulance_minutes'] == 0
        assert answer['facts'].get('registering_force') == ('pune_rural' if supported else None)
    assert not checkpoints and calls == ([] if restoring else ['complete', 'timeout'])
    print(f'::notice title=Budget form replay::Restoring={restoring}, {len(calls)} simulated calls')


def replay_article(folder, budget, restoring):
    from v4_article_probe import read_checked_article, reading_candidates
    from v4_queue import article_revision

    title = 'Bridge repairs divert traffic near market'
    body = (title + ' until Friday while local crews replace damaged concrete '
            'barriers along both sides of this busy road.')
    html = f'<title>{title}</title>' + json.dumps({'articleBody': body})
    report = dict(id='bridge', t=title, d='2026-12-17', u='https://www.hindustantimes.com/example')
    entry = dict(live_waiting=False, settled_plan='needs_article_check')
    calls, checkpoints = [], []

    def fetch(batch):
        assert not restoring and batch == [(report, body)]
        calls.append('bridge')
        return {'bridge': dict(id='bridge', kind='not_incident')}

    blocked = set()
    def attempt(row=report, page=html, checkpoint=checkpoints.append):
        current = dict(entry, article_revision=article_revision(row))
        return read_checked_article(folder / 'article.sqlite', row, current, page, GEMINI_MODEL,
                                    fetch, checkpoint=checkpoint, can_spend=budget, blocked=blocked,
                                    snapshot='a' * 40)

    # A matching revision and a mistaken positive plan must never override a hold.
    for flag in ('nx', 'uv'):
        held = dict(report, **{flag: True})
        revision = article_revision(held)
        selected, counts = reading_candidates([held], {'bridge':dict(entry, article_revision=revision)},
            {'bridge':'headline_and_body_match'}, {'bridge':revision}, blocked)
        assert not selected and counts['other_plan'] == 1
        assert attempt(held) == ('held', None) and not checkpoints and not calls
    if not restoring:
        def pause(path):
            checkpoints.append(path)
            blocked.add('www.hindustantimes.com')
        assert attempt(checkpoint=pause) == ('deferred', None)
        assert attempt() == ('held', None) and not calls and len(checkpoints) == 2
        blocked.clear()
        checkpoints.clear()
        stale = dict(report)
        def revise(path):
            checkpoints.append(path)
            stale['uv'] = True
        assert attempt(stale, checkpoint=revise) == ('deferred', None)
        assert len(checkpoints) == 2 and not calls
        checkpoints.clear()
        assert attempt()[0] == 'saved'
        assert calls == ['bridge'] and len(checkpoints) == 2
        checkpoints.clear()
    for changed in (dict(report, d='2026-12-18'), dict(report, u=report['u'] + '-other'),
                    dict(report, t=title + ' today')):
        assert attempt(changed) == ('needs_review', None)
    assert attempt(page=html.replace('Friday', 'Saturday')) == ('needs_review', None)
    assert attempt(page=html + '<footer>Revised</footer>')[0] == 'saved'
    assert not checkpoints and calls == ([] if restoring else ['bridge'])
    print(f'::notice title=Budget article replay::Four changes held, {len(calls)} simulated calls')


def replay_prepared(folder, budget, restoring, *, strict=False, excerpt=False):
    """Carry a completed answer and an interrupted second dispatch across runners."""
    from contextlib import closing
    import sqlite3
    import llm
    from v4_article_probe import read_prepared_batch, reading_states, plan_resume
    from v4_queue import article_revision
    database = folder / ('strict.sqlite' if strict else 'prepared.sqlite')
    if excerpt:
        assert strict
        database = folder / 'excerpt.sqlite'
    if restoring and not database.is_file():
        raise RuntimeError('Missing prepared batch checkpoint')
    title = 'Bridge repairs divert traffic near market'
    body = title + ' until Friday while local crews replace damaged concrete barriers along both sides of this busy road.'
    if excerpt:
        body += ' Synthetic continuation.' * (llm.CFG['chars'] // 20)
        body += ' A truck was mentioned later.'
    page = '<title>' + title + '</title>' + json.dumps({'articleBody': body})
    batch = [dict(id=key, t=title, d='2026-12-17', u=f'https://{host}/example')
             for key, host in [('complete', 'www.hindustantimes.com'), ('timeout', 'www.lokmat.com'),
                               ('later', 'marathi.abplive.com')]]
    entries = {row['id']: dict(live_waiting=False, settled_plan='needs_article_check',
                               article_revision=article_revision(row)) for row in batch}
    pages = {row['id']: page for row in batch}
    calls, checkpoints = [], []
    paused = set()
    challenged = dict(pages, complete='<title>Verify you are human</title>')
    hold_dir = folder / (database.stem + '-holds')
    hold_dir.mkdir(exist_ok=True)
    def held_batch(items, supplied):
        return read_prepared_batch(hold_dir / database.name, items, entries, supplied, GEMINI_MODEL,
            lambda items: calls.append(items), checkpoint=checkpoints.append, can_spend=budget,
            blocked=paused, snapshot='a' * 40)
    if not restoring:
        assert held_batch(batch, challenged) == {'complete':'access_check'}
        assert paused == {'www.hindustantimes.com'}
        paused.clear()
    assert (hold_dir / 'publisher-holds.json').is_file()
    assert held_batch(batch[:1], pages) == {'complete':'held'}
    assert 'www.hindustantimes.com' in paused and not calls and not checkpoints
    from v4_article_probe import availability_checkpoint, save_checkpoint, reading_candidates
    matches = {row['id']:'headline_and_body_match' for row in batch}
    revisions = {row['id']:article_revision(row) for row in batch}
    if not restoring:
        save_checkpoint(hold_dir / 'article-status.json', 'a' * 40, matches, {'www.lokmat.com'}, revisions)
    saved, restrictions, versions = availability_checkpoint(hold_dir)
    assert saved == matches and versions == revisions
    assert {'www.hindustantimes.com', 'www.lokmat.com'} <= restrictions
    selectable, counts = reading_candidates(batch, entries, saved, versions, restrictions)
    assert selectable == batch[2:] and counts['held_host'] == 2
    from v4_article_probe import availability_view, archive_availability
    merged = hold_dir / 'merged'
    if not restoring:
        merged.mkdir(exist_ok=True)
        save_checkpoint(merged / 'article-status.json', 'a' * 40, saved, restrictions, versions)
    assert availability_checkpoint(merged) == (saved, restrictions, versions)
    sample = {k: dict(v, sources={'incidents':dict(year='2026', bucket='test')})
              for k,v in entries.items()}
    view = availability_view(sample, batch, restrictions)
    assert archive_availability(view, saved, versions)[1] == {'paused':2, 'matched':1}
    assert archive_availability(sample, saved, versions)[1] == {'matched':3}

    def fetch(items):
        (row, text), = items
        assert not restoring and text == body
        calls.append(row['id'])
        if strict:
            answer = complete_fixture(row['id'], body_chars=120, sent_chars=120)
            if excerpt:
                answer.update(kind='new_incident', type='accident', not_reason='none')
            reason = 'STOP' if row['id'] == 'complete' else 'MAX_TOKENS'
            response = dict(candidates=[dict(finishReason=reason, content=dict(parts=[dict(text=json.dumps([answer]))]))])
            with patch.object(llm, 'call', return_value=response) as dispatch:
                result = read_gemini_one('fixture', GEMINI_MODEL, items)
                dispatch.assert_called_once()
                supplied = dispatch.call_args.args[2]['contents'][0]['parts'][0]['text'].split('Text: ', 1)[1]
                assert supplied == body[:llm.CFG['chars']]
                assert (len(supplied) < len(body)) == excerpt
                return result
        if row['id'] == 'timeout':
            raise TimeoutError('Synthetic timeout')
        return {row['id']: dict(id=row['id'], kind='not_incident')}

    def attempt():
        return read_prepared_batch(database, batch, entries, pages, GEMINI_MODEL, fetch,
                                   checkpoint=checkpoints.append, can_spend=budget,
                                   blocked=set(), snapshot='a' * 40)

    from unittest.mock import patch
    if not restoring and strict:
        batch[:2] = batch[1::-1]
        assert attempt() == dict(timeout='needs_review', complete='saved', later='deferred')
        assert calls == ['timeout', 'complete'] and len(checkpoints) == 3
        checkpoints.clear()
    elif not restoring:
        try:
            attempt()
        except TimeoutError:
            assert calls == ['complete', 'timeout'] and len(checkpoints) == 3
        else:
            raise AssertionError('Missing simulated timeout')
        checkpoints.clear()
    assert attempt() == dict(complete='saved', timeout='needs_review', later='deferred')
    assert not checkpoints and calls == ([] if restoring else [row['id'] for row in batch[:2]])
    states = reading_states(database, llm.VERSION, revision=llm.form_revision())
    assert reading_states(database, llm.VERSION, revision='unrelated') == {'complete': None, 'timeout': None}
    assert set(states) == {'complete', 'timeout'} and states['timeout'] is None and states['complete']['ok'] is excerpt
    from v4_archive import input_scope
    scope = input_scope(states['complete'])
    assert scope == ('excerpt' if excerpt else 'full' if strict else 'unknown')
    assert input_scope(states['timeout']) == 'held'
    assert input_scope(dict(body_chars=120, sent_chars=121)) == 'unknown'
    if strict:
        assert states['complete']['body_chars'] == len(body)
        assert states['complete']['sent_chars'] == min(len(body), llm.CFG['chars'])
        from v4_article_probe import read_checked_article
        row = next(r for r in batch if r['id'] == 'complete')
        status, view = read_checked_article(database, row, entries['complete'], page, GEMINI_MODEL,
                                            fetch, checkpoint=checkpoints.append, can_spend=budget,
                                            blocked=set(), snapshot='a' * 40)
        assert status == 'saved' and not checkpoints
        assert view['evidence_delta'] == dict(category_changed=False, changed_facts=[],
                                             added_review=['vehicle_classes'] if excerpt else [], removed_review=[])
        assert 'evidence_delta' not in states['complete'] and 'vehicle_classes' not in view['facts']
        if excerpt:
            from v4_archive import evidence_delta
            altered = page.replace('truck', 'crate')
            assert altered != page and len(altered) == len(page)
            assert read_checked_article(database, row, entries['complete'], altered, GEMINI_MODEL,
                                        fetch, checkpoint=checkpoints.append, can_spend=budget,
                                        blocked=set(), snapshot='a' * 40) == ('needs_review', None)
            assert not checkpoints
            start = 'Neutral wording. ' * 10
            for category, suffix, facts, changed, fields in [
                    ('fraud', ' An online purchase scam.', {}, True, []),
                    ('accident', ' Report registered by Pune Rural Police.',
                     {'registering_force': 'pune_rural'}, False, ['registering_force'])]:
                saved = dict(c=category, facts=facts, body_chars=len(start + suffix), sent_chars=len(start))
                prior = json.dumps(saved)
                delta = evidence_delta(saved, title, start + suffix)
                assert delta['category_changed'] is changed and delta['changed_facts'] == fields
                assert json.dumps(saved) == prior
            print('::notice title=Excerpt checks::Changed tail held, category and force differences detected')
        print(f'::notice title=Evidence delta {scope}::Restoring={restoring}, added review fields '
              f'{len(view["evidence_delta"]["added_review"])}')
    print(f'::notice title=Archive input {scope}::Restoring={restoring}, one {scope}, one held')
    before = database.read_bytes()
    assert plan_resume(database, batch, set(), budget) == []
    day, model, free = budget.limits()
    assert free == 2
    with patch.object(budget, 'limits', return_value=(day, model, 3)):
        assert plan_resume(database, batch, set(), budget) == [batch[2]]
        from shutil import copyfile
        isolated = hold_dir / database.name
        copyfile(database, isolated)
        alternate = dict(batch[2], id='another', u='https://www.hindustantimes.com/another')
        assert not plan_resume(isolated, [alternate], set(), budget)
        assert plan_resume(isolated, [alternate, batch[2]], set(), budget) == [batch[2]]
        for flag in ('nx', 'uv'):
            stale = dict(batch[2], **{flag: True})
            assert not plan_resume(database, batch + [stale], set(), budget)
            replacement = dict(batch[2], id='replacement', d='2026-12-18')
            assert plan_resume(database, batch + [stale, replacement], set(), budget) == [replacement]
        assert plan_resume(database, batch, {'marathi.abplive.com'}, budget) == []
        with patch.object(llm, 'SYSTEM', llm.SYSTEM + ' changed'):
            try:
                plan_resume(database, batch, set(), budget)
            except ValueError as exc:
                assert 'unverified archive form' in str(exc)
            else:
                raise AssertionError('Changed form allowed on resume')
    with patch.object(budget, 'limits', return_value=None):
        assert plan_resume(database, batch, set(), budget) == []
    # Pacific midnight resets usage but does not release uncertain or saved claims.
    midnight = datetime(2026, 12, 19, 8, tzinfo=timezone.utc)
    prior = dict(updated='2026-12-19T07:59:59Z', day='2026-12-18', unread=0, second=0,
                 expert=0, waiting=0, caps={model: 100}, used={model: 72}, rested={})
    fresh = dict(prior, updated=midnight.isoformat(), day='2026-12-19', used={model: 73})
    def at_reset(snapshot):
        budget_after = GeminiBudget(lambda: (snapshot, [], 0), lambda: midnight)
        return plan_resume(database, batch, set(), budget_after)
    assert at_reset(prior) == []
    assert at_reset(dict(fresh, expert=1)) == []
    assert at_reset(dict(fresh, second=1)) == []
    assert at_reset(dict(fresh, used={model: 74})) == []
    assert at_reset(fresh) == [batch[2]]
    print('::notice title=Archive rollover::Old day held, live demand protected, one unclaimed page selected')
    assert database.read_bytes() == before
    print('::notice title=Archive resume plan::No room at two reservations, one new page at three, unchanged checkpoint')
    with closing(sqlite3.connect(database)) as db:
        assert db.execute('SELECT report FROM archive_requests ORDER BY report').fetchall() == [('complete',), ('timeout',)]
        assert db.execute('SELECT count(*) FROM archive_evidence').fetchone() == (2,)
    print(f'::notice title=Prepared batch restart::Strict={strict}, restoring={restoring}, {len(calls)} simulated calls, two reservations')
    return scope


def stale_writer_test(budget):
    """Simulate competing writers against an isolated local Git remote on the runner."""
    from contextlib import chdir
    from tempfile import TemporaryDirectory
    import subprocess
    from v4_archive_remote_check import publish
    from v4_article_probe import reading_states

    def git(*args):
        subprocess.run(['git', *args], check=True, stdout=subprocess.DEVNULL)

    with TemporaryDirectory() as directory, chdir(directory):
        git('init', '--bare', '--initial-branch=engine-test', 'remote.git')
        git('clone', 'remote.git', 'first')
        with chdir('first'):
            Path('start.txt').write_text('fixture')
            publish(Path('start.txt'))
        git('clone', 'remote.git', 'second')
        calls = []
        def reader(record):
            calls.append(record['id'])
            return dict(ok=True, v=1)
        def issue(key):
            return process_report(Path('state.sqlite'), dict(id=key), 1, reader,
                                  checkpoint=publish, can_claim=budget)
        with chdir('first'):
            assert issue('first')[0] == 'saved'
        with chdir('second'):
            try:
                issue('second')
            except subprocess.CalledProcessError as exc:
                assert exc.cmd[:2] == ['git', 'push']
            else:
                raise AssertionError('Stale writer was allowed to dispatch')
        assert calls == ['first']
        git('clone', 'remote.git', 'fresh')
        with chdir('fresh'):
            assert reading_states('state.sqlite', 1) == {'first': dict(ok=True, v=1)}
            assert issue('first')[0] == 'saved'
            assert issue('second')[0] == 'saved'
            assert issue('third')[0] == 'deferred'
        assert calls == ['first', 'second']
        print('::notice title=Archive writer race::Stale writer stopped before dispatch and fresh writer preserved both reservations')


def replay_cyber_review(folder, budget, restoring):
    """Check separate candidate storage survives a runner change without another reading."""
    from contextlib import closing
    import sqlite3
    import llm
    from v4_archive import pending_cyber_review
    from v4_article_probe import article_digest, reading_states
    db = folder / 'cyber-review.sqlite'
    row = dict(id='sample', t='Forged sale deeds', d='2026-12-17', u='https://example.invalid/sample')
    body = 'A fictional report for an offline storage check.'
    digest = article_digest(row, body)
    calls, checkpoints = [], []
    if restoring:
        assert db.is_file()
        before = db.read_bytes()

    def fetch(batch):
        assert not restoring and batch == [(row, body)]
        calls.append(row['id'])
        return {'sample': dict(id='sample', type='fraud', kind='new_incident',
                               cases_solved=1, frozen_rupees=1000, refunded_rupees=0)}

    def attempt(evidence):
        return read_archive_report(db, row, body, GEMINI_MODEL, fetch, checkpoint=checkpoints.append,
                                   evidence_digest=evidence, can_claim=budget)

    status, view = attempt(digest)
    assert status == 'saved' and view['facts'] == {'cases_solved': 1}
    assert attempt(article_digest(row, body + ' revision')) == ('needs_review', None)
    assert pending_cyber_review(db, row['id'], digest) == {'frozen_rupees': 1000, 'refunded_rupees': 0}
    assert pending_cyber_review(db, row['id'], article_digest(row, body + ' revision')) is None
    saved = reading_states(db, llm.VERSION, revision=llm.form_revision())
    assert saved['sample']['facts'] == view['facts']
    with closing(sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        day, model, _ = budget.limits()
        assert budget.reserved(conn, day, model) == 1
    if restoring:
        assert not calls and not checkpoints and db.read_bytes() == before
    else:
        assert calls == ['sample'] and checkpoints == [db, db]
    print(f'::notice title=Separate cyber review::One reservation, two withheld values, {len(calls)} simulated calls')


def run():
    previous = os.environ.get('PREVIOUS_RUN')
    mode = os.environ.get('INTERRUPTION_TEST')
    folder = Path('checkpoint')
    database = folder / 'budget.sqlite'
    marker = folder / 'source.txt'
    if mode == 'recover':
        assert database.is_file() and marker.read_text() == os.environ['GITHUB_RUN_ID']
    elif previous:
        assert database.is_file() and marker.read_text() == previous != os.environ['GITHUB_RUN_ID']
    else:
        folder.mkdir()
        marker.write_text(os.environ['GITHUB_RUN_ID'])
    now = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
    state = dict(updated=now.isoformat(), day='2026-12-18', unread=0, second=0, expert=0,
                 waiting=0, caps={GEMINI_MODEL: 100}, used={GEMINI_MODEL: 72}, rested={})
    budget = GeminiBudget(lambda: (state, [], 0), lambda: now)
    if mode == 'prepare':
        check_gemini_reader()
        stale_writer_test(budget)
    if mode:
        replay_rejections(folder, budget, mode == 'recover', through_reader=True, invalid_values=True)
        replay_falling_counter(folder, state, now, mode == 'recover')
        replay_falling_counter(folder, state, now, mode == 'recover', external=True)
        replay_reduced_allowance(folder, state, now, mode == 'recover')
        replay_lost_release(folder, state, now, mode == 'recover')
        replay_rejections(folder, budget, mode == 'recover')
        replay_rejections(folder, budget, mode == 'recover', through_reader=True)
        replay_rejections(folder, budget, mode == 'recover', through_reader=True, malformed=True)
        replay_rejections(folder, budget, mode == 'recover', through_reader=True, incomplete=True)
        replay_cyber_review(folder, budget, mode == 'recover')
    replay_forms(folder, budget, state, bool(previous) or mode == 'recover')
    from unittest.mock import patch
    with (patch('v4_article_probe.current_inventory', return_value=True) as verify,
          patch('v4_article_probe.collector_idle', return_value=True) as idle):
        replay_article(folder, budget, bool(previous) or mode == 'recover')
        ordinary = replay_prepared(folder, budget, bool(previous) or mode == 'recover')
        if mode:
            from collections import Counter
            scopes = Counter([ordinary, replay_prepared(folder, budget, mode == 'recover', strict=True),
                              replay_prepared(folder, budget, mode == 'recover', strict=True, excerpt=True)])
            assert scopes == {'unknown': 1, 'full': 1, 'excerpt': 1}
            print(f'::notice title=Archive input totals::{mode} saved {json.dumps(scopes)}, three held separately')
        if previous or mode == 'recover':
            verify.assert_not_called()
            idle.assert_not_called()
        else:
            verify.assert_called_with('a' * 40)
    calls = []

    def read(row):
        assert not previous and mode != 'recover'
        calls.append(row['id'])
        if row['id'] == 'uncertain':
            raise TimeoutError()
        return {'v': 1, 'ok': True}

    def attempt(key):
        return process_report(database, {'id': key}, 1, read, can_claim=budget)

    if mode:
        assert mode in ('prepare', 'recover')
        if mode == 'prepare':
            assert attempt('complete')[0] == 'saved'
            def stop_before_dispatch(path):
                raise InterruptedError()
            try:
                process_report(database, {'id': 'pending'}, 1, read,
                               checkpoint=stop_before_dispatch, can_claim=budget)
            except InterruptedError:
                pass
            assert calls == ['complete']
        assert attempt('pending') == ('needs_review', None)
        assert attempt('complete') == ('saved', {'v': 1, 'ok': True})
        assert attempt('over-budget') == ('deferred', None)
        print(f'::notice title=Budget interruption::{mode}, {len(calls)} simulated calls')
        return
    assert attempt('complete') == ('saved', {'v': 1, 'ok': True})
    if not previous:
        try:
            attempt('uncertain')
        except TimeoutError:
            pass
    assert attempt('uncertain') == ('needs_review', None)
    assert attempt('over-budget') == ('deferred', None)
    assert calls == ([] if previous else ['complete', 'uncertain'])
    print(f'::notice title=Budget restart::Prior run {previous or "none"}, {len(calls)} simulated calls')


if __name__ == '__main__':
    run()
