"""Publish installation entry points and metadata with rollback on failure."""
from __future__ import annotations

import argparse
from pathlib import Path
import os
import logging
import shutil
import tempfile
import json
import re


def copy_entry(source: Path, destination: Path) -> None:
    if source.is_symlink():
        destination.unlink(missing_ok=True)
        destination.symlink_to(os.readlink(source), target_is_directory=source.is_dir())
    else:
        shutil.copy2(source, destination)


def sync_directory(path: Path) -> None:
    if os.name == 'nt':
        return
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix='.kurumi-write-', dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def clean_temporaries(paths) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError as error:
            logging.getLogger(__name__).warning('Could not remove installation temporary %s: %s', path, error)


def recover(journal: Path) -> None:
    if journal.is_symlink():
        raise RuntimeError('Invalid installation transaction journal')
    if not journal.exists():
        return
    if not journal.is_file() or journal.stat().st_size > 1024 * 1024:
        raise RuntimeError('Invalid installation transaction journal')
    state = json.loads(journal.read_text(encoding='utf-8'))
    if (not isinstance(state, dict) or set(state) != {'version', 'state', 'entries'}
            or type(state.get('version')) is not int or state['version'] != 1
            or state.get('state') not in ('pending', 'committed')
            or not isinstance(state.get('entries'), list) or not 1 <= len(state['entries']) <= 8):
        raise RuntimeError('Invalid installation transaction journal')
    def path_key(path: Path) -> str:
        return os.path.normcase(str(path.parent.resolve() / path.name))

    def valid_path(value) -> Path:
        if not isinstance(value, str) or not value or '\0' in value:
            raise RuntimeError('Invalid installation transaction path')
        path = Path(value)
        if not path.is_absolute() or path != Path(os.path.abspath(path)):
            raise RuntimeError('Invalid installation transaction path')
        return path

    entries, destinations, references = [], set(), set()
    journal_key = path_key(journal.absolute())
    for entry in state['entries']:
        if not isinstance(entry, dict) or set(entry) != {'destination', 'prepared', 'backup'}:
            raise RuntimeError('Invalid installation transaction entry')
        destination = valid_path(entry['destination'])
        destination_key = path_key(destination)
        if destination_key in destinations or destination_key == journal_key:
            raise RuntimeError('Invalid installation transaction destination')
        destinations.add(destination_key)
        temporaries = []
        for key in ('prepared', 'backup'):
            value = entry[key]
            if value is None and key == 'backup':
                temporaries.append(None)
                continue
            path = valid_path(value)
            reference_key = path_key(path)
            if (path.parent.resolve() != destination.parent.resolve()
                    or reference_key in references or reference_key == journal_key
                    or not re.fullmatch(r'\.kurumi-publish-[A-Za-z0-9_-]+', path.name)
                    or (path.exists() and not path.is_file() and not path.is_symlink())):
                raise RuntimeError('Invalid installation transaction temporary')
            references.add(reference_key)
            temporaries.append(path)
        entries.append((destination, *temporaries))
    if destinations & references:
        raise RuntimeError('Installation transaction paths overlap')
    # Check every backup before restoring anything. An absent prepared file is
    # valid after replacement, but its old entry must still be recoverable.
    if state['state'] == 'pending':
        for _, prepared, backup in entries:
            if not prepared.exists() and not prepared.is_symlink() and backup is not None:
                if not backup.exists() and not backup.is_symlink():
                    raise RuntimeError(f'Installation transaction backup is missing: {backup}')
    if state['state'] == 'pending':
        for destination, prepared, backup in reversed(entries):
            # A consumed prepared entry identifies a replacement, even if the
            # process stopped before it could record completion in memory.
            if prepared.exists() or prepared.is_symlink():
                continue
            if backup is None:
                destination.unlink(missing_ok=True)
            else:
                descriptor, name = tempfile.mkstemp(prefix='.kurumi-restore-', dir=destination.parent)
                os.close(descriptor)
                temporary = Path(name)
                try:
                    copy_entry(backup, temporary)
                    if not temporary.is_symlink():
                        with temporary.open('rb') as stream:
                            os.fsync(stream.fileno())
                    os.replace(temporary, destination)
                finally:
                    temporary.unlink(missing_ok=True)
            sync_directory(destination.parent)
    journal.unlink()
    sync_directory(journal.parent)
    clean_temporaries(path for _, prepared, backup in entries for path in (prepared, backup) if path is not None)


def publish(replacements: list[tuple[Path, Path]], journal: Path | None = None) -> None:
    if journal is not None:
        recover(journal)
    replacements = [(Path(os.path.abspath(source)), Path(os.path.abspath(destination))) for source, destination in replacements]
    prepared, backups, published = {}, {}, []
    rollback_failed = False
    committed = False
    try:
        for source, destination in replacements:
            destination.parent.mkdir(parents=True, exist_ok=True)
            for collection, original in ((prepared, source), (backups, destination)):
                if collection is backups and not original.exists() and not original.is_symlink():
                    collection[destination] = None
                    continue
                descriptor, name = tempfile.mkstemp(prefix='.kurumi-publish-', dir=destination.parent)
                os.close(descriptor)
                collection[destination] = Path(name)
                copy_entry(original, Path(name))
                if not Path(name).is_symlink():
                    with Path(name).open('rb') as stream:
                        os.fsync(stream.fileno())
            sync_directory(destination.parent)
        if journal is not None:
            state = {'version': 1, 'state': 'pending', 'entries': [
                {'destination': str(destination), 'prepared': str(prepared[destination]),
                 'backup': str(backups[destination]) if backups[destination] is not None else None}
                for _, destination in replacements]}
            atomic_write(journal, json.dumps(state).encode())
        for _, destination in replacements:
            os.replace(prepared[destination], destination)
            published.append(destination)
            sync_directory(destination.parent)
        if journal is not None:
            state['state'] = 'committed'
            atomic_write(journal, json.dumps(state).encode())
            committed = True
            recover(journal)
    except BaseException as error:
        if committed and isinstance(error, OSError):
            logging.getLogger(__name__).warning('Installation committed; final cleanup must be retried: %s', error)
            return
        if journal is not None and journal.exists():
            try:
                recover(journal)
            except BaseException as failure:
                rollback_failed = True
                raise RuntimeError(f'Installation recovery is pending at {journal}: {failure}') from error
            raise
        failures = []
        for destination in reversed(published):
            try:
                backup = backups[destination]
                if backup is None:
                    destination.unlink(missing_ok=True)
                else:
                    os.replace(backup, destination)
            except OSError as failure:
                failures.append(f'{destination}: {failure}; backup: {backups[destination]}')
        if failures:
            rollback_failed = True
            # Retain recovery copies if the filesystem also rejects rollback.
            raise RuntimeError('Publication and rollback failed: ' + '; '.join(failures)) from error
        raise
    finally:
        cleanup = list(prepared.values())
        if not rollback_failed:
            cleanup.extend(path for path in backups.values() if path is not None)
        if journal is None or not journal.exists():
            clean_temporaries(cleanup)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prefix', type=Path)
    parser.add_argument('--staging', type=Path)
    parser.add_argument('--recover', action='store_true')
    parser.add_argument('--mark', type=Path)
    parser.add_argument('--revision')
    parser.add_argument('--platform', choices=('linux', 'windows'), default='windows')
    parser.add_argument('--shortcut', type=Path)
    parser.add_argument('--bin', type=Path)
    parser.add_argument('--desktop', type=Path)
    args = parser.parse_args()
    if args.mark is not None:
        if not args.revision or not re.fullmatch(r'[0-9a-f]{40,64}', args.revision):
            parser.error('--mark requires a valid --revision')
        atomic_write(args.mark, (args.revision + '\n').encode('ascii'))
        return
    if args.prefix is None:
        parser.error('--prefix is required')
    args.prefix = args.prefix.resolve()
    journal = args.prefix / '.install-transaction.json'
    recover(journal)
    if args.recover:
        return
    if args.staging is None:
        parser.error('--staging is required')
    support = args.prefix / 'installation_support.py'
    atomic_write(support, Path(__file__).read_bytes())
    if args.platform == 'linux':
        if args.bin is None or args.desktop is None:
            parser.error('--bin and --desktop are required for Linux')
        publish([(args.staging / name, destination) for name, destination in (
            ('launcher', args.prefix / 'launcher'),
            ('kurumi', args.bin / 'kurumi'),
            ('kurumi.desktop', args.desktop),
            ('current', args.prefix / 'current'),
        )], journal)
        return
    if args.shortcut is None:
        parser.error('--shortcut is required for Windows')
    replacements = [(args.staging / name, destination) for name, destination in (
        ('launcher.py', args.prefix / 'launcher.py'),
        ('kurumi.cmd', args.prefix / 'bin/kurumi.cmd'),
        ('Kurumi.lnk', args.shortcut),
    )]
    current = args.prefix / 'current.json'
    if current.is_file():
        replacements.append((current, args.prefix / 'previous.json'))
    replacements.append((args.staging / 'current.json', current))
    publish(replacements, journal)


if __name__ == '__main__':
    main()
