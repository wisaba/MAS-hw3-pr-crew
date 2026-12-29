"""Small machine-readable repair feedback. Full evidence remains on disk."""
import json,re

ACTIONS={
 'NO_OP':'Remove unchanged edits; submit a real source change.',
 'ANCHOR_NOT_FOUND':'Inspect restored source; copy exact contiguous old text with correct indentation. Omit start_line for unique anchors.',
 'AMBIGUOUS_ANCHOR':'Use a larger unique exact anchor or its exact start_line from current source.',
 'OVERLAPPING_EDITS':'Use disjoint changes against the restored original source.',
 'SYNTAX_ERROR':'Correct the Python syntax and indentation before proposing again.',
 'IMPORT_ERROR':'Inspect class definitions, imports, and initialization; fix the collection error.',
 'TEST_FAILURE':'Trace the failing assertion through actual caller and callee; check every public requirement and missing source change. Rebuild a complete transaction against restored source, not a repeat of the rejected one.',
 'DUPLICATE_PATCH':'Do not repeat the rejected transaction; address the retained counterexample.',
 'INVALID_PROPOSAL':'Return the requested JSON schema with only real source edits.',
 'TEST_INFRASTRUCTURE':'Stop; test infrastructure did not complete.',
 'MODEL_OUTPUT_ERROR':'Return one complete JSON object within the output cap.',
 'MODEL_ERROR':'Stop or correct the structured response within the shared call cap.',
 'ACCESS_DENIED':'Use only allowed existing source paths.',
}
def classify(failure, phase=''):
    error=str(failure.get('error',''))
    if 'MODEL_OUTPUT_ERROR:' in error:return 'MODEL_OUTPUT_ERROR'
    for code in ('ANCHOR_NOT_FOUND','AMBIGUOUS_ANCHOR','OVERLAPPING_EDITS','NO_OP','DUPLICATE_PATCH'):
        if code in error: return code
    if 'Access denied' in error: return 'ACCESS_DENIED'
    if 'SyntaxError' in error or 'IndentationError' in error or 'invalid syntax' in error: return 'SYNTAX_ERROR'
    if failure.get('timeout') or failure.get('returncode') in (124,125,126,127): return 'TEST_INFRASTRUCTURE'
    if phase=='collection' and failure.get('returncode') in (1,2): return 'IMPORT_ERROR'
    if 'returncode' in failure: return 'TEST_FAILURE' if failure['returncode']==1 else 'TEST_INFRASTRUCTURE'
    return 'INVALID_PROPOSAL'

def compact(value, limit=3000):
    text=value if isinstance(value,str) else json.dumps(value,ensure_ascii=False)
    if len(text)<=limit:return text
    half=(limit-40)//2
    return text[:half]+'\n[...full evidence in trace...]\n'+text[-half:]

def targeted(history):
    latest=history[-1]
    retained=next((x for x in reversed(history) if x['failure_type'] in ('TEST_FAILURE','IMPORT_ERROR')),None)
    def brief(x):
        return {'round':x['round'],'failure_type':x['failure_type'],
                'public_evidence':compact(x['public_evidence'],2200),
                'failed_edits':[{k:str(e.get(k,''))[:400] for k in ('path','old','new','start_line')}
                                for e in x['failed_edits'][:3]]}
    output={'source_restored':True,'latest_failure':brief(latest),
            'action':ACTIONS.get(latest['failure_type'],ACTIONS['INVALID_PROPOSAL']),
            'rejected_rounds':[{'round':x['round'],'failure_type':x['failure_type']} for x in history]}
    if retained and retained is not latest:
        output['last_test_counterexample']=brief(retained)
    return json.dumps(output,ensure_ascii=False)
