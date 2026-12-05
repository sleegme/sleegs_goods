"""Resolve hash-pinned product masters committed under masters/.

The masters are the final product builds the A3 release repacks. They are
committed byte-for-byte; a changed byte fails the build until it is reviewed
and re-pinned in configs/a3_release.json.
"""
from pathlib import Path
import hashlib, json

ROOT=Path(__file__).resolve().parents[1]

def pinned_input(source, root=ROOT):
    relative=Path(source['file'])
    if relative.is_absolute() or '..' in relative.parts:
        raise ValueError('Pinned input must stay inside the repository')
    path=root/relative
    if hashlib.sha256(path.read_bytes()).hexdigest()!=source['sha256']:
        raise ValueError(f'Changed source; review before repacking: {source["file"]}')
    return path

def input_records():
    return json.loads((ROOT/'configs/a3_release.json').read_text(encoding='utf-8'))['sources']

def source_path(relative):
    matches=[s for s in input_records() if s['file']==relative]
    if len(matches)!=1:
        raise ValueError(f'Unregistered or ambiguous source: {relative}')
    return pinned_input(matches[0])

def verify_inputs():
    return [pinned_input(s) for s in input_records()]
