import pytest
from nffinance.conflict_batch import prepare, submit

GROUPS = [{'date':'2026-12-17','items':[{'channel':'cash','nff_cents':100,'vault_cents':200},{'channel':'card','nff_cents':300,'vault_cents':400}]},{'date':'2026-12-18','items':[{'channel':'wolt','nff_cents':500,'vault_cents':600}]}]

def test_empty():
    assert prepare([], []) == {}
    assert submit({}, lambda *_: pytest.fail('unexpected request'), lambda *_: None) == ([],None,'')

def test_single():
    assert prepare([{'date':'d','items':GROUPS[0]['items'][:1]}], ['vault'])['d'][0]['source']=='vault'

def test_multiple():
    batch=prepare(GROUPS,['vault','nff','skip'])
    assert [i['source'] for v in batch.values() for i in v]==['vault','nff','skip']
    assert batch['2026-12-17'][0]['nff_cents']==100

@pytest.mark.parametrize('choices',[[],['vault','nff'],['vault','','skip'],['vault','bad','skip']])
def test_incomplete(choices):
    with pytest.raises(ValueError): prepare(GROUPS,choices)

def test_success():
    seen=[]
    batch=prepare(GROUPS,['vault','nff','skip'])
    assert submit(batch,lambda d,i:{'ok':True,'date':d},lambda d,r:seen.append(d))==(list(batch),None,'')
    assert seen==list(batch)

def test_failure_stops():
    batch=prepare(GROUPS,['vault','nff','skip']); batch['2026-12-19']=[]
    seen=[]; ack=[]
    def resolve(d,i):
        seen.append(d)
        if d.endswith('18'): raise TimeoutError('timeout')
        return {'ok':True,'date':d}
    assert submit(batch,resolve,lambda d,r:ack.append(d))==(['2026-12-17'],'2026-12-18','timeout')
    assert seen==['2026-12-17','2026-12-18'] and ack==['2026-12-17']

def test_unconfirmed():
    batch=prepare(GROUPS,['vault','nff','skip'])
    assert submit(batch,lambda *_:{},lambda *_:pytest.fail('not confirmed'))[1]=='2026-12-17'

def test_cancel_branch_precedes_queue_submission():
    from pathlib import Path
    s=(Path(__file__).parents[1]/'nffinance/app.py').read_text()
    body=s.split('    def _ask_conflict_resolution(self, groups):')[1].split('    def _conflict_batch_done')[0]
    assert 'if dlg.exec() != QDialog.Accepted:' in body
    assert 'return' in body.split('if dlg.exec() != QDialog.Accepted:')[1].split('batch = conflict_batch.prepare')[0]
    assert body.index('batch = conflict_batch.prepare') < body.index('self._vault_queue.put')
