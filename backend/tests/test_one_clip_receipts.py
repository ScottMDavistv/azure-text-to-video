from one_clip_fixtures import settlement_env
from dataclasses import replace
from uuid import uuid4
import pytest
from one_clip_fixtures import context
from test_one_clip_media import clip,Container,Download
from budgeted_worker_service import process_one_clip_job
from one_clip_receipts import TrustedReceiptSource,VerifiedCharge,settle_one_clip
from fal_one_clip import OneClipHeld
from storage import PrivateOneClipWriter
from finance_controls import load

class FixtureSource(TrustedReceiptSource):
    """Synthetic trust stand-in ONLY in tests; no production registry or selector."""
    def __init__(self,evidence):self.evidence=evidence;self.calls=0;self.drift=False
    def fetch_verified(self,rid):
        self.calls+=1
        if self.drift and self.calls>1:return None
        return self.evidence


def prepared(monkeypatch,clip):
    args,wire=context(monkeypatch);container=Container()
    args.update(artifact_writer=PrivateOneClipWriter(container),media_session=Download(clip))
    process_one_clip_job(**args)
    monkeypatch.setattr('worker_readiness.require_one_clip_readiness',lambda *a:None)
    evidence=VerifiedCharge(args['job_id'],args['project_id'],'reservation:'+args['job_id'],wire.rid,'wan/v2.6/text-to-video','fixture-receipt-1',75,'USD')
    bill={k:v for k,v in args.items() if k not in {'client','media_session'}}
    bill['source']=FixtureSource(evidence)
    settlement_env(monkeypatch)
    return args,wire,bill,container


def test_verified_simulated_settlement_replay(monkeypatch,clip):
    args,wire,bill,container=prepared(monkeypatch,clip)
    assert settle_one_clip(**bill)=={'status':'completed','replayed':False,'event':'one_clip_completed'}
    updates=args['jobs_table'].updates
    assert settle_one_clip(**bill)['replayed'] is True
    assert args['jobs_table'].updates==updates
    r=load(args['finance_table'],'reservation:'+args['job_id'])
    assert r['state']=='settled' and r['actualCents']==75
    assert load(args['finance_table'],'global:fal')['spentCents']==75
    assert sum(c[0]=='POST' for c in wire.calls)==1 and container.writes==1

@pytest.mark.parametrize('field,value',[('job_id','wrong'),('project_id','wrong'),('reservation_id','wrong'),('request_id','wrong'),('model_id','wrong'),('currency','EUR'),('amount_cents',101),('amount_cents',True),('receipt_id',''),('receipt_id',' BAD ')])
def test_mismatched_evidence_keeps_reservation(monkeypatch,clip,field,value):
    args,wire,bill,_=prepared(monkeypatch,clip)
    bill['source'].evidence=replace(bill['source'].evidence,**{field:value})
    with pytest.raises(OneClipHeld):settle_one_clip(**bill)
    assert load(args['finance_table'],'reservation:'+args['job_id'])['state']=='reserved'
    assert args['jobs_table'].rows['video',args['job_id']]['status']=='processing'

@pytest.mark.parametrize('kind',['missing','default','forged','delayed','drift','disabled'])
def test_untrusted_missing_or_delayed_billing(monkeypatch,clip,kind):
    args,wire,bill,_=prepared(monkeypatch,clip)
    if kind=='missing':bill['source']=None
    if kind=='default':bill['source']=TrustedReceiptSource()
    if kind=='forged':bill['source']={'receipt_id':'fixture-receipt-1','amount_cents':75}
    if kind=='delayed':bill['source'].evidence=None
    if kind=='drift':bill['source'].drift=True
    if kind=='disabled':bill['enabled']=False
    with pytest.raises(OneClipHeld):settle_one_clip(**bill)
    assert load(args['finance_table'],'reservation:'+args['job_id'])['state']=='reserved'


def test_settlement_crash_then_finalize_without_second_charge(monkeypatch,clip):
    args,wire,bill,_=prepared(monkeypatch,clip)
    update=args['jobs_table'].update_entity
    def fail(**kwargs):raise RuntimeError('SECRET finalization interruption')
    monkeypatch.setattr(args['jobs_table'],'update_entity',fail)
    with pytest.raises(OneClipHeld):settle_one_clip(**bill)
    assert load(args['finance_table'],'reservation:'+args['job_id'])['state']=='settled'
    monkeypatch.setattr(args['jobs_table'],'update_entity',update)
    assert settle_one_clip(**bill)['status']=='completed'
    assert load(args['finance_table'],'global:fal')['spentCents']==75
    assert sum(c[0]=='POST' for c in wire.calls)==1


def test_conflicting_receipt_after_settlement_denied(monkeypatch,clip):
    args,wire,bill,_=prepared(monkeypatch,clip);settle_one_clip(**bill)
    bill['source'].evidence=replace(bill['source'].evidence,receipt_id='other-receipt')
    with pytest.raises(OneClipHeld):settle_one_clip(**bill)
    assert load(args['finance_table'],'global:fal')['spentCents']==75


def test_receipt_reused_across_jobs_denied_atomically(monkeypatch,clip):
    args,wire,bill,_=prepared(monkeypatch,clip);settle_one_clip(**bill)
    other,_,otherbill,_=prepared(monkeypatch,clip)
    # Same independently authenticated receipt ID must not charge a second job.
    fin=args['finance_table'];secondfin=other['finance_table']
    for key,row in secondfin.rows.items():
        if key[1]=='global:fal':continue
        fin.create_entity(row)
    from finance_controls import PARTITION
    fin.rows[PARTITION,'global:fal']['reservedCents']=100
    otherbill['finance_table']=fin
    with pytest.raises(OneClipHeld):settle_one_clip(**otherbill)
    assert load(fin,'reservation:'+other['job_id'])['state']=='reserved'


def test_missing_currency_not_implicitly_inferred(monkeypatch,clip):
    args,wire,bill,_=prepared(monkeypatch,clip)
    from finance_controls import PARTITION
    del args['finance_table'].rows[PARTITION,'reservation:'+args['job_id']]['currency']
    with pytest.raises(OneClipHeld):settle_one_clip(**bill)
    assert load(args['finance_table'],'reservation:'+args['job_id'])['state']=='reserved'
