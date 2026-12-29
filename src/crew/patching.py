"""Deterministic exact-anchor transaction planning (no model, no fuzzy matching)."""
import ast
import hashlib
import json
from collections import defaultdict

def fail(code, **details):
    raise ValueError(code + ': ' + json.dumps(details, ensure_ascii=False, sort_keys=True))

def validate_edit(edit):
    if (not isinstance(edit, dict) or set(edit) not in
            ({'path','old','new'}, {'path','old','new','start_line'})):
        fail('INVALID_EDIT_SCHEMA')
    if not all(isinstance(edit[k], str) for k in ('path','old','new')):
        fail('INVALID_EDIT_SCHEMA')
    if not edit['old'] or len(edit['old']) > 24000 or len(edit['new']) > 24000:
        fail('INVALID_EDIT_SIZE', path=edit['path'])
    if 'start_line' in edit and (type(edit['start_line']) is not int or edit['start_line'] < 1):
        fail('INVALID_START_LINE', path=edit['path'])

def fingerprint(edits):
    """Order-independent proposal identity, ignoring no-op and identical duplicate edits."""
    data = set()
    for e in edits:
        validate_edit(e)
        if e['old'] != e['new']:
            data.add(json.dumps(e, sort_keys=True, ensure_ascii=False))
    return hashlib.sha256(json.dumps(sorted(data), ensure_ascii=False).encode()).hexdigest()

def plan(edits, resolve):
    if not isinstance(edits,list) or not 1 <= len(edits) <= 12:
        fail('INVALID_EDIT_COUNT', expected='1..12')
    by_file = defaultdict(list)
    originals = {}
    seen = set()
    skipped = 0
    relocations = []
    for e in edits:
        validate_edit(e)
        # Even ignored no-ops must refer to an allowed, existing source file.
        path = resolve(e['path'])
        if not path.is_file():
            fail('SOURCE_NOT_FOUND', path=e['path'])
        text = originals.setdefault(path, path.read_text())
        if e['old'] == e['new']:
            skipped += 1
            continue
        old, new = e['old'], e['new']
        offsets, offset = [], 0
        while True:
            pos = text.find(old, offset)
            if pos < 0: break
            offsets.append(pos)
            offset = pos + 1
        lines = [text.count('\n',0,p)+1 for p in offsets]
        if 'start_line' in e:
            requested = e['start_line']
            # Line numbers are hints, not authority to replace nonmatching text.
            # Only a single exact match may be relocated; ambiguous matches still
            # require the correct disambiguating line.
            if len(offsets) == 1 and lines[0] != requested:
                relocations.append({'path':e['path'],'requested_line':requested,'actual_line':lines[0]})
            else:
                offsets = [p for p, line in zip(offsets,lines) if line==requested]
        if len(offsets) != 1:
            fail('ANCHOR_NOT_FOUND' if not offsets else 'AMBIGUOUS_ANCHOR',
                 path=e['path'], matches=len(offsets), matching_lines=lines[:20],
                 requested_line=e.get('start_line'), old_excerpt=old[:180])
        start = offsets[0]
        identity=(path,start,start+len(old),new)
        if identity in seen:
            skipped+=1
            continue
        seen.add(identity)
        by_file[path].append((start,start+len(old),new))
    if not by_file:
        fail('NO_OP', message='No-op transaction: all edits unchanged or redundant')
    pending={}
    applied=0
    for path, spans in by_file.items():
        spans.sort()
        for a,b in zip(spans,spans[1:]):
            if a[1] > b[0]:
                fail('OVERLAPPING_EDITS', path=str(path.name))
        result=originals[path]
        for start,end,new in reversed(spans):
            result=result[:start]+new+result[end:]
        if result != originals[path]:
            ast.parse(result,filename=str(path))
            pending[path]=result
            applied+=len(spans)
    if not pending:
        fail('NO_OP', message='No-op transaction: final source unchanged')
    return pending, {'applied':applied,'skipped_noop_or_duplicate':skipped,'syntax_valid':True,'exact_anchor_relocations':relocations}
