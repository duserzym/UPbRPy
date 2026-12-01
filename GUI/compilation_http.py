"""Bounded authenticated reads for compilation views; no raw-data downloads."""
from collections import deque
import time
from urllib.parse import quote

from GUI.compilation import Dataset
from UPbRPy.integration import upbdb as db


class CompilationReader:
    """Read first source pages progressively and retain cursors for Load more."""

    def __init__(self, server):
        self.server = db.normalize_server(server)
        self.account = db.stored_token(self.server)
        self.requests = 0
        self.seconds = 0.
        self.pending = deque()
        self.more = deque()
        self.datasets = []
        self.seen_cursors = set()
        self.metadata = {}

    def check_account(self):
        if db.stored_token(self.server) != self.account:
            raise db.AuthenticationRequired('The Studio account changed. Reopen the compilation.')

    def read(self, path, params=None):
        self.check_account()
        start = time.monotonic()
        self.requests += 1
        try:
            # Existing cache is bounded, account/server scoped, revalidates ETags,
            # and is cleared by sign-out. Transport uses connect and stall timeouts.
            result = db._tims_read(self.server, path, params)
            self.check_account()
            return result
        except db.DatabaseError as error:
            if error.status:
                error.message = f'HTTP {error.status}: {error.message} · {error.details[:200]}'
            raise
        finally:
            self.seconds += time.monotonic() - start

    def open(self, identifier):
        detail, _ = self.read(f'compilations/{quote(identifier, safe="")}')
        spec = detail['spec']
        if spec.get('spec_version') != 1 or len(spec.get('datasets', [])) > 500:
            raise ValueError('Unsupported compilation specification.')
        self.datasets = [Dataset(dict(ref)) for ref in spec['datasets']]
        for index, dataset in enumerate(self.datasets):
            dataset.ref['style'].setdefault('color_index', index % 8)
        resolution = {(r['kind'], r['ref_id']): r for r in detail.get('resolution', [])}
        pinned = []
        for d in self.datasets:
            note = resolution.get((d.ref['kind'], d.ref['ref_id']), {})
            if note.get('reason'):
                d.notes.append(note['reason'])
            elif note.get('changed_since_saved'):
                d.notes.append('Source changed since the compilation was saved.')
            if note.get('exists') is False or note.get('visible') is False:
                d.notes.append('Source missing or not visible to your Studio account.')
                continue
            kind = d.ref['kind']
            if kind == 'tims_date_revision':
                pinned.append(d)
            elif kind in {'laicpms_session', 'sample_results'}:
                root = 'sessions' if kind == 'laicpms_session' else 'samples'
                self.pending.append(('table', [d], f'{root}/{quote(d.ref["ref_id"], safe="")}/results', None))
            elif kind == 'tims_run':
                self.pending.append(('run', [d], '', None))
        for offset in range(0, len(pinned), 200):
            self.pending.append(('dates', pinned[offset:offset+200], '', None))
        return detail

    def details(self, ids):
        """Prefer the GET twin, falling back only on HTTP 404/405."""
        try:
            return self.read('tims/reduction/date-revisions/details', {'ids': ','.join(ids)})[0]
        except db.DatabaseError as error:
            if error.status not in {404, 405}:
                raise
        start = time.monotonic()
        self.requests += 1
        try:
            response = db._request('POST', self.server, 'tims/reduction/date-revisions/details',
                                   action='read stored TIMS dates', json={'ids': ids})
            self.check_account()
            return db._json(response, self.server, 'read stored TIMS dates')
        except db.DatabaseError as error:
            if error.status:
                error.message = f'HTTP {error.status}: {error.message} · {error.details[:200]}'
            raise
        finally:
            self.seconds += time.monotonic() - start

    def date_rows(self, datasets):
        by_id = {d.ref['ref_id']: d for d in datasets}
        queue = deque([list(by_id)])
        found = set()
        while queue:
            ids = queue.popleft()
            try:
                payload = self.details(ids)
            except db.DatabaseError as error:
                if error.status == 413 and len(ids) > 1:
                    middle = len(ids)//2
                    queue.extend([ids[:middle], ids[middle:]])
                    continue
                raise
            items = payload.get('items', [])
            # Enrich pinned dates in one overview batch, never a request per point.
            fractions = list(dict.fromkeys(str(r['fraction_id']) for r in items if r.get('fraction_id')))
            metadata = {}
            if fractions:
                try:
                    overview, cursor = self.read('tims/reduction/fractions', {'fraction_ids': ','.join(fractions), 'limit': 200})
                except db.AuthenticationRequired:
                    raise
                except db.DatabaseError as error:
                    overview, cursor = [], None
                    for d in datasets:
                        d.notes.append(f'Fraction metadata unavailable: {error}')
                metadata = {str(r['fraction_id']): r for r in overview.get('items', [])} if isinstance(overview, dict) else {str(r['fraction_id']): r for r in overview}
                if cursor:
                    for d in datasets:
                        d.notes.append('More fraction metadata exists; some source metadata may be unavailable.')
            for item in items:
                d = by_id.get(str(item['id']))
                if d is None:
                    continue
                f = metadata.get(str(item.get('fraction_id')), {})
                runs = f.get('runs') or []
                meta = {**f, 'run_name': ' / '.join(str(r.get('run_name') or r.get('id') or 'not recorded') for r in runs),
                        'instrument': ' / '.join(sorted({str(r.get('instrument') or 'not recorded') for r in runs})),
                        'acquired_at': ' / '.join(sorted({str(r.get('acquired_at') or 'not recorded') for r in runs}))}
                d.add({**item, 'sample_id': f.get('sample_id')}, meta, tims=True)
                found.add(str(item['id']))
            remaining = payload.get('remaining_ids', [])
            if remaining and set(remaining) < set(ids):
                queue.append(remaining)
        for identifier, dataset in by_id.items():
            if identifier not in found:
                dataset.notes.append('Stored date revision is missing, invisible, or exceeds the server detail limit.')

    def next(self):
        """Perform one pending bounded source read on a worker, then publish it."""
        kind, datasets, path, cursor = self.pending.popleft()
        try:
            if kind == 'dates':
                self.date_rows(datasets)
            elif kind == 'run':
                d = datasets[0]
                run, _ = self.read(f'tims/reduction/acquisitions/{quote(d.ref["ref_id"], safe="")}')
                if not run.get('fraction_id'):
                    d.notes.append('This TIMS run has no linked fraction with stored dates.')
                else:
                    overview, _ = self.read('tims/reduction/fractions', {'fraction_ids': run['fraction_id'], 'limit': 200})
                    fractions = overview.get('items', []) if isinstance(overview, dict) else overview
                    for f in fractions:
                        date = f.get('current_date') or f.get('latest_date')
                        if date:
                            payload = self.details([date['id']])
                            for item in payload.get('items', []):
                                d.add({**item, 'sample_id': f.get('sample_id')}, {**run, **f}, tims=True)
                    if not d.rows:
                        d.notes.append('No stored date is available for this TIMS run.')
            else:
                d = datasets[0]
                params = {'limit': 200, **({'after': cursor} if cursor else {})}
                payload, next_cursor = self.read(path, params)
                metadata = {**payload, **(payload.get('run') or {})} if isinstance(payload, dict) else {}
                if d.ref['kind'] == 'laicpms_session' and d.key in self.metadata:
                    metadata = {**metadata, **self.metadata[d.key]}
                elif d.ref['kind'] == 'laicpms_session':
                    try:
                        detail, _ = self.read(f'sessions/{quote(d.ref["ref_id"], safe="")}')
                        run_id = (payload.get('run') or {}).get('run_id')
                        run, _ = self.read(f'runs/{quote(str(run_id), safe="")}') if run_id else ({}, None)
                        metadata = {**metadata, **run, **detail}
                        self.metadata[d.key] = metadata
                    except db.AuthenticationRequired:
                        raise
                    except db.DatabaseError as error:
                        d.notes.append(f'Source metadata unavailable: {error}')
                rows = payload.get('rows', payload.get('items', [])) if isinstance(payload, dict) else payload
                for row in rows:
                    d.add(row, metadata)
                if next_cursor:
                    token = (d.key, path, next_cursor)
                    if next_cursor == cursor or token in self.seen_cursors:
                        raise ValueError('The server repeated a results cursor.')
                    self.seen_cursors.add(token)
                    self.more.append((kind, datasets, path, next_cursor))
        except db.AuthenticationRequired:
            raise
        except (db.DatabaseError, ValueError, KeyError) as error:
            for dataset in datasets:
                dataset.notes.append(str(error))
        return datasets

    def load_more(self):
        self.pending.extend(self.more)
        self.more.clear()
