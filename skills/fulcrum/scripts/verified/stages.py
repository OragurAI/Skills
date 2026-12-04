"""Atomic stage publication and hash-validated resume."""
import os
import time
import uuid
from pathlib import Path
from .policy import digest, fingerprint, load, require, write


def publish(work, target):
    # Windows indexers can briefly hold files after hashing.
    for attempt in range(5):
        try:
            os.rename(work, target)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(.1 * (attempt + 1))


def commit(folder, inputs):
    folder = Path(folder)
    outputs = {str(p.relative_to(folder)): digest(p) for p in folder.rglob('*')
               if p.is_file() and p.name != 'commit.json'}
    write(folder / 'commit.json', dict(inputs_sha256=fingerprint(inputs), outputs=outputs))


def verify(folder, inputs):
    folder = Path(folder)
    receipt = load(folder / 'commit.json')
    require(receipt['inputs_sha256'] == fingerprint(inputs), 'Stage inputs changed')
    require(all((folder / p).is_file() and digest(folder / p) == h
                for p, h in receipt['outputs'].items()), 'Committed stage output changed')


def execute(job, name, inputs, action):
    job = Path(job)
    target = job / name
    if (target / 'commit.json').exists():
        verify(target, inputs)
        return target
    require(not target.exists(), 'Uncommitted stage exists; inspect legacy or partial output')
    lock = job / ('.' + name + '.lock')
    try:
        handle = lock.open('x')
    except FileExistsError:
        raise ValueError('Stage locked; inspect process or stale lock: ' + str(lock))
    with handle:
        handle.write(str(os.getpid()))
    work = job / ('.' + name + '-' + uuid.uuid4().hex)
    work.mkdir()
    started = time.perf_counter()
    try:
        action(work)
        write(work / 'stage-metrics.json', {'wall_seconds': time.perf_counter() - started})
        commit(work, inputs)
        publish(work, target)
    finally:
        lock.unlink()
    return target
