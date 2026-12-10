"""Synthetic eligible case: definitive rejection, retained receipt/exposure, no pending operation.
Run from the caller-specified *pinned* source via PYTHONPATH; offline, no listeners.
"""
import runpy,secrets,sys
from pathlib import Path
from tools.v3_restore_rehearsal import offline_environment, PASSWORD, FIXTURE_KEY
from cutline.db import Store
from cutline.server import Studio
from cutline.provider_settings import save_settings
from tools.v3_restore_inventory import save_new
import cutline

def run(root, mode):
    if mode not in ('seed','reader'): raise ValueError()
    with offline_environment() as sockets:
        if mode=='seed':
            root.mkdir(mode=0o700)
            save_new(root/'FIXTURE_ONLY.json',{'schema_version':'cutline.restore-rehearsal.v1','synthetic':True})
        s = Store(root,allow_legacy_key=False)
        app=Studio(s,PASSWORD)
        if mode=='seed':
            with s.tx() as c: save_settings(c,{'enabled':True,'key':FIXTURE_KEY})
            rid=s.create('Disposable settled rejection','Kore','live',400,pin_provider=True)
            s.step(rid,'script',0,'gemini',10)
            with s.tx() as c: c.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
            s.dispatch(rid,'script')
            s.transition(rid,'script','accepted',receipt='synthetic-known-terminal-receipt')
            s.transition(rid,'script','rejected',reason='Synthetic definitive rejection')
            s.hold(rid,'No further work after definitive rejection')
        # Bootstrap the historical fixture only after the settled run exists, through the real admission snapshot.
        app.tenants.admission.bootstrap()
        app.tenants.admission.refresh()
        if mode=='seed':
            # Materialize the production constructors' lazy worker/receipt/graph schema
            # BEFORE the external verifier seals the all-row/all-schema baseline.
            import threading
            from cutline.worker_supervisor import Supervisor
            from cutline.v3.integration import worker_factory
            worker=Supervisor(app,engine_factory=worker_factory(app))
            with worker.fence():
                stop=threading.Event()
                worker.cycle(stop)
                app.maintain_google_accounts(stop)
                if worker.faults: raise RuntimeError('fixture worker degraded')
        with s.tx(False) as c:
            slots=c.execute("SELECT state FROM admission_slots").fetchall()
            if [tuple(x) for x in slots]!=[('inactive',)]: raise RuntimeError('settled fixture not admitted')
            row=c.execute("SELECT r.state,r.provider_key_version,s.state,s.request_id,b.disposition,b.ceiling FROM runs r JOIN steps s ON s.run_id=r.id JOIN budget_records b ON b.run_id=r.id AND b.step=s.name").fetchall()
            if len(row)!=1 or tuple(row[0])[0]!='hold' or not row[0][1] or tuple(row[0])[2:]!=('rejected','synthetic-known-terminal-receipt','exposure',10):
                raise RuntimeError('wrong synthetic history')
        helper=Path(cutline.__file__).resolve().parents[1]/'deploy/node404/deploy-cutline'
        runpy.run_path(str(helper))['assert_idle'](root,require_contract=True)
        if sockets.call_count: raise RuntimeError('network attempted')
if __name__=='__main__': run(Path(sys.argv[2]),sys.argv[1])
