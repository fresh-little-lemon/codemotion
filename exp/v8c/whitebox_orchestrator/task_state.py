"""Authoritative local SQLite task state, fenced attempts and readable snapshots.

Legacy JSONL is an immutable migration input. Runtime state never derives from
session-file existence. SQLite is authoritative; each exported file is atomic,
and a shared generation identifies a matching status/manifest pair.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
import uuid

STATES = frozenset(('pending', 'running', 'resumable', 'succeeded', 'blocked'))
_COMPUTED = frozenset(('state', 'row_version', 'active_attempt', 'owner_epoch', 'source',
    'attempt_history', 'legacy_events', 'container', 'session_id', 'session_path', 'session_bytes',
    'archive', 'archives', 'snapshot_generation', 'snapshot_version', 'source_version'))
_COORDINATORS = {}
_COORDINATORS_LOCK = threading.Lock()


class _Coordinator:
    def __init__(self):
        self.lock = threading.RLock()
        self.condition = threading.Condition(self.lock)
        self.exporting = False
        self.serial = 0
        self.receipts = {}


def _coordinator(path):
    # Different StateStore instances (e.g. inline archive receipt updates) must
    # join the same queue before SQLite's finite busy timeout starts counting.
    key = (os.getpid(), str(path.resolve()))
    with _COORDINATORS_LOCK:
        return _COORDINATORS.setdefault(key, _Coordinator())


def _reset_after_fork():
    global _COORDINATORS_LOCK
    _COORDINATORS.clear()
    _COORDINATORS_LOCK = threading.Lock()


if hasattr(os, 'register_at_fork'):
    os.register_at_fork(after_in_child=_reset_after_fork)


class StateConflict(RuntimeError):
    """A transition lost its version, attempt or ownership fence."""


@dataclass(frozen=True)
class AttemptToken:
    item: str
    attempt_id: str
    owner_epoch: int


def _now():
    return datetime.now(timezone.utc).isoformat()


def _run_stamp():
    # Preserve the existing batch/archive run-key format. attempt_id separately
    # distinguishes retries even when two claims occur within the same second.
    return datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _result(record):
    # get() includes computed history. Never recursively embed it in a result.
    return {key: value for key, value in record.items() if key not in _COMPUTED}


def _container_id(container):
    return str((container or {}).get('id') or (container or {}).get('Id') or '')


def _local_database(path):
    """Reject known network mounts before enabling WAL; use the deepest mount."""
    if not Path('/proc/self/mountinfo').exists():
        return
    target = str(path.resolve().parent); candidates = []
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        left, right = line.split(' - ', 1); fields = left.split()
        mount = fields[4].replace('\\040', ' ').replace('\\134', '\\')
        if target == mount or target.startswith(mount.rstrip('/') + '/'):
            candidates.append((len(mount), right.split()[0]))
    if candidates and max(candidates)[1] in ('nfs', 'nfs4', 'cifs', 'smb3', 'ceph', 'fuse.sshfs', '9p'):
        raise ValueError('task-state SQLite/WAL must reside on a local filesystem')


class StateStore:
    def __init__(self, path, snapshot_path, manifest_path=None):
        self.path = Path(path)
        self._coord = _coordinator(self.path)
        self.snapshot_path = Path(snapshot_path)
        self.manifest_path = None if manifest_path is None else Path(manifest_path)
        if self.path.resolve() in {self.snapshot_path.resolve(), self.manifest_path.resolve() if self.manifest_path else None}:
            raise ValueError('database and export paths must differ')
        if self.manifest_path is not None and self.manifest_path.resolve() == self.snapshot_path.resolve():
            raise ValueError('manifest and status paths must differ')
        _local_database(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Audit bytes/session paths are private. Create the DB with restrictive
        # permissions before SQLite creates WAL/SHM files from its mode.
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        self.path.chmod(0o600)
        with self._coord.lock, closing(self._connect()) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='metadata'").fetchone():
                version = db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
                if version is not None and version[0] != '1':
                    raise StateConflict('unsupported task-state schema version')
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS tasks(
                    item TEXT PRIMARY KEY, state TEXT NOT NULL, status TEXT NOT NULL,
                    row_version INTEGER NOT NULL, owner_epoch INTEGER NOT NULL,
                    active_attempt TEXT, started_at TEXT, session_id TEXT, session_path TEXT,
                    session_bytes INTEGER NOT NULL DEFAULT 0, container_json TEXT NOT NULL,
                    source_json TEXT NOT NULL, record_json TEXT NOT NULL,
                    outputs_json TEXT NOT NULL, archive_json TEXT, updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS attempts(
                    attempt_id TEXT PRIMARY KEY, item TEXT NOT NULL, kind TEXT NOT NULL,
                    origin TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT,
                    owner_epoch INTEGER NOT NULL, record_json TEXT NOT NULL,
                    FOREIGN KEY(item) REFERENCES tasks(item));
                CREATE INDEX IF NOT EXISTS attempts_item ON attempts(item, started_at);
                CREATE TABLE IF NOT EXISTS legacy_events(
                    ordinal INTEGER PRIMARY KEY, item TEXT, raw_json TEXT NOT NULL,
                    sha256 TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS migration_audit(
                    id INTEGER PRIMARY KEY CHECK(id=1), imported_at TEXT NOT NULL,
                    raw_bytes BLOB NOT NULL, raw_sha256 TEXT NOT NULL,
                    records_sha256 TEXT NOT NULL, context_json TEXT NOT NULL);
            ''')

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA busy_timeout=30000')
        db.execute('PRAGMA synchronous=FULL')
        db.execute('PRAGMA foreign_keys=ON')
        for suffix in ('-wal', '-shm'):
            try: Path(str(self.path)+suffix).chmod(0o600)
            except FileNotFoundError: pass
        return db

    @contextmanager
    def _transaction(self, *, export=False):
        with self._coord.lock:
            db = self._connect()
            try:
                db.execute('BEGIN IMMEDIATE')
                yield db
                db.commit()
                if not export and db.total_changes:
                    self._coord.serial += 1
            except BaseException:
                db.rollback()
                raise
            finally:
                db.close()

    def configure_manifest(self, path):
        candidate = None if path is None else Path(path)
        if candidate is not None and candidate.resolve() in (self.path.resolve(), self.snapshot_path.resolve()):
            raise ValueError('manifest, status and database paths must differ')
        self.manifest_path = candidate

    def initialize(self, items, legacy_records, session_metadata, livecontainers, legacy_raw_bytes=None):
        """Import once; preserve every legacy event without inventing CLI attempts.

        session_metadata is explicit caller-supplied evidence, not a filesystem
        scan by this store. A legacy live container gets one *ownership* attempt
        with origin legacy-live-unresolved, never a claimed precise CLI attempt.
        """
        items = list(items); records = list(legacy_records)
        canonical = ('\n'.join(_json(r) for r in records) + ('\n' if records else '')).encode()
        raw = canonical if legacy_raw_bytes is None else bytes(legacy_raw_bytes)
        explicit_source = {str(item['id']): item for item in items}
        source = dict(explicit_source); grouped = {}
        for record in records:
            if record.get('id'):
                grouped.setdefault(str(record['id']), []).append(record)
                source.setdefault(str(record['id']), {'id': str(record['id'])})
        for item in livecontainers:
            source.setdefault(str(item), {'id': str(item)})
        with self._transaction() as db:
            prior = db.execute('SELECT raw_sha256 FROM migration_audit WHERE id=1').fetchone()
            if prior:
                # The caller supplies a complete current container inventory at
                # manager startup. Do not import history/session guesses again.
                reconciled = self._reconcile(db, explicit_source, livecontainers)
                return {'initialized': False, 'migration_sha256': prior[0], **reconciled}
            for ordinal, record in enumerate(records):
                text = _json(record)
                db.execute('INSERT INTO legacy_events VALUES(?,?,?,?)',
                           (ordinal, record.get('id'), text, hashlib.sha256(text.encode()).hexdigest()))
            for item, static in source.items():
                history = grouped.get(item, []); record = dict(history[-1]) if history else {'id': item, 'status': 'pending'}
                record = _result(record)
                status = str(record.get('status') or 'pending'); session = dict(session_metadata.get(item) or {})
                sid, spath = session.get('session_id'), session.get('session_path')
                if bool(sid) != bool(spath):
                    sid = spath = None
                    session['reason'] = 'migration session identity is incomplete'
                container = dict(livecontainers.get(item) or {})
                started = record.get('started_at')
                active = None; epoch = 0
                if status == 'success':
                    state = 'succeeded'
                    if container and container.get('state') != 'exited':
                        state = 'blocked'
                        record['state_reason'] = 'completed task has an unexpected live container; original success/run preserved'
                elif container:
                    if not _container_id(container):
                        raise ValueError('live migration container needs an immutable ID')
                    state = 'running'; status = 'running'
                    # Adopt entries timestamp the manager attach, not a new CLI
                    # session. Preserve an earlier non-adopt start if available.
                    running_suffix = []
                    for old in reversed(history):
                        if old.get('status') != 'running': break
                        running_suffix.append(old)
                    original_starts = [r.get('started_at') for r in reversed(running_suffix)
                                       if not r.get('adopted') and r.get('started_at')]
                    started = original_starts[0] if original_starts else container.get('started_at') or container.get('StartedAt') or started or _now()
                    if sid and spath:
                        active = uuid.uuid4().hex; epoch = 1
                        record['migration_note'] = 'live identity reconciled; historical CLI attempt boundaries unknown'
                    else:
                        state = 'blocked'
                        record['state_reason'] = session.get('reason') or 'live legacy task has no unambiguous bound session'
                elif not history and not sid and not session.get('reason'):
                    state = 'pending'
                elif sid and spath and history and status != 'source_changed':
                    state = 'resumable'
                    if status == 'running': record['migration_note'] = 'legacy running record has no matching live container'
                else:
                    state = 'blocked'
                    record['state_reason'] = session.get('reason') or 'unfinished legacy task has no unambiguous bound session'
                db.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (item, state, status, 1, epoch, active, started, sid, spath, int(session.get('session_bytes') or 0),
                     _json(container), _json(static), _json(record), _json(record.get('outputs') or record.get('artifacts') or []),
                     None, _now()))
                if active:
                    db.execute('INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?)',
                        (active, item, 'adopt', 'legacy-live-unresolved', started, None, epoch, _json(record)))
            context = {'items': len(source), 'legacy_events': len(records), 'session_metadata': session_metadata,
                       'livecontainers': livecontainers, 'legacy_cli_attempt_boundaries': 'unknown unless explicitly recorded'}
            db.execute('INSERT INTO migration_audit VALUES(1,?,?,?,?,?)',
                (_now(), raw, hashlib.sha256(raw).hexdigest(), hashlib.sha256(canonical).hexdigest(), _json(context)))
            db.execute("INSERT OR REPLACE INTO metadata VALUES('schema_version','1')")
            db.execute("INSERT OR REPLACE INTO metadata VALUES('export_generation','0')")
            return {'initialized': True, 'items': len(source), 'migration_sha256': hashlib.sha256(raw).hexdigest()}

    def _reconcile(self, db, source, livecontainers):
        changed = []; blocked = []
        existing = {row['item']: row for row in db.execute('SELECT * FROM tasks')}
        source = dict(source)
        for item in livecontainers:
            if item not in existing: source.setdefault(item, {'id': item})
        for item, static in source.items():
            if item not in existing:
                # New list entries have never been attempted. An unexpected live
                # container cannot be attributed to a fresh task without evidence.
                live = dict(livecontainers.get(item) or {})
                state = 'blocked' if live else 'pending'
                record = {'id': item, 'status': 'pending'}
                if live: record['state_reason'] = 'unowned live container requires explicit reconciliation'
                db.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (item, state, 'pending', 1, 0, None, None, None, None, 0, _json(live), _json(static),
                     _json(record), '[]', None, _now()))
                changed.append(item)
                if live: blocked.append(item)
            elif static != json.loads(existing[item]['source_json']):
                previous_source = json.loads(existing[item]['source_json'])
                attempted = (existing[item]['state'] != 'pending'
                    or db.execute('SELECT 1 FROM attempts WHERE item=? LIMIT 1', (item,)).fetchone()
                    or db.execute('SELECT 1 FROM legacy_events WHERE item=? LIMIT 1', (item,)).fetchone())
                changed_identity = [key for key in ('video', 'source_path', 'clip_start', 'clip_seconds')
                                    if key in previous_source and key in static and previous_source[key] != static[key]]
                if attempted and changed_identity:
                    raise StateConflict('attempted task source identity changed: '+item+' ('+','.join(changed_identity)+')')
                self._update(db, existing[item], source_json=_json(static))
                changed.append(item)
        for item, row in existing.items():
            live = dict(livecontainers.get(item) or {})
            known = json.loads(row['container_json'])
            if row['state'] == 'succeeded' and row['status'] == 'success' and live.get('state') == 'exited':
                continue  # Exited leftovers cannot rewrite a completed run.
            if live and _container_id(live) == _container_id(known) and row['state'] == 'running':
                continue  # Adoption, not initialize(), changes manager ownership.
            if (row['state'] == 'running' and row['active_attempt'] and not _container_id(known)
                    and _container_id(live) and live.get('attempt_id') == row['active_attempt']
                    and live.get('session_id') == row['session_id']):
                # Docker started after the claim but before record_running was
                # committed. Immutable labels bind this actual container to the
                # precise attempt; native scaffolds may not have generated their
                # session ID yet. Its item/name alone is insufficient.
                self._update(db, row, container_json=_json(live))
                changed.append(item)
                continue
            if row['state'] != 'running' and not live:
                continue
            if live:
                record = _result(json.loads(row['record_json']))
                record['state_reason'] = 'live container does not match the active database attempt'
                state = 'blocked'; blocked.append(item)
            else:
                record = _result(json.loads(row['record_json']))
                record['previous_status'] = row['status']
                record['status'] = 'container_missing'
                record['state_reason'] = 'startup inventory has no container for the active attempt'
                state = 'resumable' if row['session_id'] and row['session_path'] else 'blocked'
                if state == 'blocked': blocked.append(item)
            if row['active_attempt']:
                db.execute('UPDATE attempts SET ended_at=?,record_json=? WHERE attempt_id=?',
                    (_now(), _json(record), row['active_attempt']))
            self._update(db, row, record, state=state, status=record['status'], active_attempt=None,
                         owner_epoch=row['owner_epoch'] + 1)
            changed.append(item)
        return {'reconciled': sorted(set(changed)), 'blocked': sorted(set(blocked))}

    @staticmethod
    def _row(db, item):
        row = db.execute('SELECT * FROM tasks WHERE item=?', (item,)).fetchone()
        if row is None: raise KeyError(item)
        return row

    @staticmethod
    def _record(db, row, history=None):
        record = {'id': row['item'], 'status': row['status'], **_result(json.loads(row['record_json']))}
        record.update(id=row['item'], state=row['state'], status=row['status'], row_version=row['row_version'],
            active_attempt=row['active_attempt'], owner_epoch=row['owner_epoch'], started_at=row['started_at'],
            session_id=row['session_id'], session_path=row['session_path'], session_bytes=row['session_bytes'],
            container=json.loads(row['container_json']), source=json.loads(row['source_json']),
            outputs=json.loads(row['outputs_json']), archive=json.loads(row['archive_json']) if row['archive_json'] else None)
        record['attempt_history'] = [dict(attempt_id=a['attempt_id'], kind=a['kind'], origin=a['origin'],
            started_at=a['started_at'], ended_at=a['ended_at'], owner_epoch=a['owner_epoch'], record=json.loads(a['record_json']))
            for a in (db.execute('SELECT * FROM attempts WHERE item=? ORDER BY rowid', (row['item'],)) if history is None else history)]
        record['archives'] = record['archive']
        return record

    def get(self, item):
        with closing(self._connect()) as db:
            db.execute('BEGIN')
            return self._record(db, self._row(db, item))

    def terminal_items(self):
        """Return task IDs whose agent attempt is no longer eligible to run.

        The capture sidecar is a separate container. A manager can disappear
        after the agent exits but before the normal finalizer removes that
        sidecar, so lifecycle cleanup must consult the authoritative state
        store rather than infer completion from a session file or a Docker
        process alone.
        """
        with closing(self._connect()) as db:
            db.execute('BEGIN')
            return {
                row['item'] for row in db.execute(
                    "SELECT item FROM tasks WHERE state IN ('succeeded','resumable','blocked')"
                )
            }

    def _fence(self, db, token, expected_version=None):
        if not isinstance(token, AttemptToken):
            if isinstance(token, dict): token = AttemptToken(**token)
            else: raise TypeError('an AttemptToken is required')
        row = self._row(db, token.item)
        if row['state'] != 'running' or row['active_attempt'] != token.attempt_id or row['owner_epoch'] != token.owner_epoch:
            raise StateConflict('attempt or owner generation is no longer active')
        if expected_version is not None and row['row_version'] != expected_version:
            raise StateConflict('task row_version changed')
        return row

    def claim(self, item, kind, container=None, expected_version=None):
        if kind not in ('fresh', 'resume', 'adopt'): raise ValueError('invalid attempt kind')
        with self._transaction() as db:
            row = self._row(db, item)
            if expected_version is not None and row['row_version'] != expected_version:
                raise StateConflict('claim row_version changed')
            epoch = row['owner_epoch'] + 1; record = _result(json.loads(row['record_json']))
            if kind == 'adopt':
                if row['state'] != 'running' or not row['active_attempt']:
                    raise StateConflict('only a running attempt can be adopted')
                existing = json.loads(row['container_json'])
                if not _container_id(container) or _container_id(container) != _container_id(existing):
                    raise StateConflict('adoption container identity differs')
                attempt = row['active_attempt']; started = row['started_at']
                db.execute('UPDATE attempts SET owner_epoch=? WHERE attempt_id=?', (epoch, attempt))
            else:
                if row['state'] != ('pending' if kind == 'fresh' else 'resumable'):
                    raise StateConflict('task lifecycle forbids this claim kind')
                if kind == 'resume' and not (row['session_id'] and row['session_path']):
                    raise StateConflict('resume requires an explicit bound session')
                attempt = uuid.uuid4().hex; started = _run_stamp()
                confirmed = record.get('session_confirmed')
                record = {'id': item, 'started_at': started, 'status': 'running', 'kind': kind}
                if kind == 'fresh':
                    record['session_confirmed'] = False
                elif confirmed is not None:
                    record['session_confirmed'] = confirmed
                db.execute('INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?)',
                           (attempt, item, kind, 'state-store', started, None, epoch, _json(record)))
            db.execute('UPDATE tasks SET state=?,status=?,row_version=row_version+1,owner_epoch=?,active_attempt=?,started_at=?,container_json=?,record_json=?,updated_at=? WHERE item=?',
                ('running', 'running', epoch, attempt, started, _json(container or {}), _json(record), _now(), item))
            token = AttemptToken(item, attempt, epoch)
            return token, self._record(db, self._row(db, item))

    def _update(self, db, row, record=None, **fields):
        if record is not None: fields['record_json'] = _json(record)
        fields['updated_at'] = _now()
        sql = ','.join(k + '=?' for k in fields)
        db.execute('UPDATE tasks SET ' + sql + ',row_version=row_version+1 WHERE item=?', (*fields.values(), row['item']))
        return self._record(db, self._row(db, row['item']))

    def bind_session(self, token, session_id, session_path, session_bytes=0, expected_version=None, *, confirmed=True):
        if not session_id or not session_path or int(session_bytes) < 0:
            raise ValueError('session_id, session_path and nonnegative session_bytes are required')
        with self._transaction() as db:
            row = self._fence(db, token, expected_version)
            if row['session_id'] and (row['session_id'], row['session_path']) != (session_id, str(session_path)):
                raise StateConflict('cannot silently switch a task session')
            record = _result(json.loads(row['record_json']))
            record['session_confirmed'] = bool(confirmed or record.get('session_confirmed'))
            return self._update(db, row, record, session_id=str(session_id), session_path=str(session_path), session_bytes=int(session_bytes))

    def record_running(self, token, container, session_info=None, expected_version=None):
        if not _container_id(container): raise ValueError('container requires an immutable ID')
        with self._transaction() as db:
            row = self._fence(db, token, expected_version)
            previous = json.loads(row['container_json'])
            if _container_id(previous) and _container_id(previous) != _container_id(container):
                raise StateConflict('attempt container identity changed')
            fields = {'container_json': _json(container)}
            if session_info:
                sid, path = session_info.get('session_id'), session_info.get('session_path')
                if not sid or not path: raise ValueError('incomplete session identity')
                if row['session_id'] and (row['session_id'], row['session_path']) != (sid, str(path)):
                    raise StateConflict('running record would switch a session')
                fields.update(session_id=sid, session_path=str(path), session_bytes=int(session_info.get('session_bytes') or 0))
            if all(row[key] == value for key, value in fields.items()):
                return self._record(db, row)
            return self._update(db, row, **fields)

    def record_artifacts(self, token, outputs, archive=None, expected_version=None):
        if not isinstance(outputs, list): raise ValueError('outputs must be a list')
        if archive is not None:
            raise StateConflict('archive receipts can only be attached to succeeded tasks via update_archive')
        with self._transaction() as db:
            row = self._fence(db, token, expected_version)
            return self._update(db, row, outputs_json=_json(outputs))

    def record_attempts(self, token, attempts):
        """Preserve actual CLI outcomes in order; None means there was no change."""
        if not isinstance(attempts, list): raise ValueError('CLI attempts must be a list')
        with self._transaction() as db:
            row = self._fence(db, token)
            record = _result(json.loads(row['record_json']))
            if record.get('attempts', []) == attempts: return None
            record['attempts'] = attempts
            return self._update(db, row, record)

    def finish(self, token, record, state=None, expected_version=None):
        with self._transaction() as db:
            row = self._fence(db, token, expected_version)
            status = str(record.get('status') or '')
            if not status or status == 'running': raise ValueError('finish requires a terminal outcome status')
            current = _result(json.loads(row['record_json']))
            unstarted = (current.get('session_confirmed') is False
                         and record.get('native_session_not_started') is True)
            if state is None:
                state = ('succeeded' if status == 'success' else 'pending' if unstarted else
                         'resumable' if row['session_id'] and row['session_path'] else 'blocked')
            pending_launch = (state == 'pending' and status == 'launch_error'
                             and record.get('launch_started') is False
                             and not _container_id(json.loads(row['container_json'])))
            if state == 'pending' and not (pending_launch or unstarted):
                raise StateConflict('pending requires a confirmed launch or native-session startup failure')
            if state not in ('pending', 'resumable', 'succeeded', 'blocked') or (state == 'succeeded') != (status == 'success'):
                raise ValueError('terminal lifecycle/outcome mismatch')
            if state == 'resumable' and not (row['session_id'] and row['session_path']):
                raise StateConflict('resumable task has no explicitly bound session')
            merged = _result(record); merged.update(id=row['item'], started_at=row['started_at'])
            if 'session_confirmed' in current:
                merged['session_confirmed'] = current['session_confirmed']
            fields = dict(state=state, status=status, active_attempt=None)
            if 'outputs' in merged or 'artifacts' in merged:
                outputs = merged.get('outputs', merged.get('artifacts'))
                if not isinstance(outputs, list): raise ValueError('outputs must be a list')
                fields['outputs_json'] = _json(outputs)
            db.execute('UPDATE attempts SET ended_at=?,record_json=? WHERE attempt_id=?',
                       (str(merged.get('finished_at') or _now()), _json(merged), row['active_attempt']))
            return self._update(db, row, merged, **fields)

    def record_failure(self, token, record, state=None, expected_version=None):
        if record.get('status') == 'success': raise ValueError('record_failure cannot publish success')
        return self.finish(token, record, state, expected_version)

    def update_archive(self, item, run, receipt, expected_version=None):
        with self._transaction() as db:
            row = self._row(db, item)
            if row['state'] != 'succeeded' or row['status'] != 'success' or row['started_at'] != run:
                raise StateConflict('only the same succeeded run can receive an archive receipt')
            if expected_version is not None and row['row_version'] != expected_version:
                raise StateConflict('archive row_version changed')
            return self._update(db, row, archive_json=_json(receipt))

    def update_outputs(self, item, run, outputs, expected_version=None):
        if not isinstance(outputs, list): raise ValueError('outputs must be a list')
        with self._transaction() as db:
            row = self._row(db, item)
            if row['state'] != 'succeeded' or row['status'] != 'success' or row['started_at'] != run:
                raise StateConflict('only the same succeeded run can receive output backfill')
            if expected_version is not None and row['row_version'] != expected_version:
                raise StateConflict('output row_version changed')
            return self._update(db, row, outputs_json=_json(outputs))

    @staticmethod
    def _publish(path, rows):
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
        digest = hashlib.sha256()
        try:
            with temporary.open('xb') as stream:
                for row in rows:
                    # Preserve id/status as the first two fields for people.
                    data = (json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n').encode()
                    stream.write(data); digest.update(data)
                stream.flush(); os.fsync(stream.fileno())
            os.replace(temporary, path)
            if hasattr(os, 'O_DIRECTORY'):
                fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try: os.fsync(fd)
                finally: os.close(fd)
        finally:
            temporary.unlink(missing_ok=True)
        return digest.hexdigest()

    def export_snapshot(self):
        # One exporter gathers simultaneous claims for 50 ms without holding the
        # write lock. Followers wait on this process-local queue, not on SQLite's
        # 30-second busy timeout, and reuse the committed export when unchanged.
        with self._coord.condition:
            requested = self._coord.serial
            target = (str(self.snapshot_path.resolve()),str(self.manifest_path.resolve()) if self.manifest_path else None)
            waited = False
            while self._coord.exporting:
                waited = True
                self._coord.condition.wait()
            if waited:
                completed = self._coord.receipts.get(target)
                if completed and completed[0] >= requested and self._receipt_current(completed[1]):
                    return dict(completed[1],skipped=True)
            self._coord.exporting = True
            try:
                self._coord.condition.wait(timeout=0.05)
                receipt = self._export_once()
                self._coord.receipts[target] = (self._coord.serial, receipt)
                return receipt
            finally:
                self._coord.exporting = False
                self._coord.condition.notify_all()

    @staticmethod
    def _export_signature(path):
        if path is None: return None
        try: info = path.stat()
        except FileNotFoundError: return None
        return [str(path.resolve()), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]

    def _receipt_current(self, receipt):
        # A separate process may update SQLite or replace either export while a
        # local follower waits. Local serial alone is never authority to skip.
        with closing(self._connect()) as db:
            version = db.execute('SELECT COALESCE(SUM(row_version),0) FROM tasks').fetchone()[0]
        return (receipt['source_version'] == version and receipt['file_signatures'] ==
                [self._export_signature(self.snapshot_path),self._export_signature(self.manifest_path)])

    def _export_once(self):
        # BEGIN IMMEDIATE still orders DIFFERENT processes and spans publication.
        # The receipt is committed only after both atomic renames. A crash in
        # between changes their signatures, so it cannot pass the no-op check.
        with self._transaction(export=True) as db:
            row = db.execute("SELECT value FROM metadata WHERE key='export_generation'").fetchone()
            if row is None: raise StateConflict('initialize before exporting')
            source_version = db.execute('SELECT COALESCE(SUM(row_version),0) FROM tasks').fetchone()[0]
            previous = db.execute("SELECT value FROM metadata WHERE key='export_receipt'").fetchone()
            signatures = [self._export_signature(self.snapshot_path), self._export_signature(self.manifest_path)]
            if previous:
                receipt = json.loads(previous[0])
                if (receipt['source_version'] == source_version and receipt['file_signatures'] == signatures
                        and signatures[0] is not None and (self.manifest_path is None or signatures[1] is not None)):
                    return dict(receipt, skipped=True)
            # UUID cannot be reused if a crash publishes one file before the
            # metadata transaction commits. source_version orders DB views.
            generation = uuid.uuid4().hex
            histories = {}
            for attempt in db.execute('SELECT * FROM attempts ORDER BY rowid'):
                histories.setdefault(attempt['item'], []).append(attempt)
            rows = [self._record(db, row, histories.get(row['item'], []))
                    for row in db.execute('SELECT * FROM tasks ORDER BY item')]
            for record in rows:
                record.update(snapshot_generation=generation, snapshot_version=generation, source_version=source_version)
            status_rows = [{key: value for key, value in record.items() if key != 'source'} for record in rows]
            digest = self._publish(self.snapshot_path, status_rows)
            manifest_sha = None
            if self.manifest_path is not None:
                manifests = []
                for row in rows:
                    value = {'id': row['id'], **row['source']}
                    value.update(id=row['id'], state=row['state'], status=row['status'], row_version=row['row_version'],
                        outputs=row['outputs'], archive=row['archive'], archives=row['archive'],
                        snapshot_generation=generation, snapshot_version=generation, source_version=source_version)
                    manifests.append(value)
                manifest_sha = self._publish(self.manifest_path, manifests)
            db.execute("UPDATE metadata SET value=? WHERE key='export_generation'", (str(generation),))
            receipt = dict(rows=len(rows), version=generation, source_version=source_version, sha256=digest, path=str(self.snapshot_path),
                manifest_sha256=manifest_sha, files_jointly_atomic=False,
                file_signatures=[self._export_signature(self.snapshot_path),self._export_signature(self.manifest_path)])
            db.execute("INSERT OR REPLACE INTO metadata VALUES('export_receipt',?)", (_json(receipt),))
            return dict(receipt, skipped=False)
