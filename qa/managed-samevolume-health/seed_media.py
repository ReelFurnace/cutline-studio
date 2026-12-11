"""Seed one real, locally produced and database-referenced canonical shot before starting the native exercise."""
import hashlib, json, re, uuid
from pathlib import Path
from cutline import media
from cutline.db import Store
from cutline.engine import Engine
from cutline.server import Studio
from tools.v3_restore_rehearsal import offline_environment, PASSWORD


def seed(root):
    with offline_environment() as sockets:
        root=Path(root)
        if not (root/'FIXTURE_ONLY.json').is_file() or not (root/'.rollback-fixture-id').is_file():
            raise RuntimeError('missing settled test volume')
        s=Store(root,allow_legacy_key=False,require_existing=True);app=Studio(s,PASSWORD)
        request=str(uuid.uuid4())
        with app.tenants.admission.slot(None,'default',request,new_run=True) as ticket:
            rid=s.create('One retained offline shot','Kore','fixture',0)
            ticket.confirm(run_id=rid,active=True)
        if not re.fullmatch('[0-9a-f-]{36}',rid):raise RuntimeError('fixture id')
        with s.tx() as cx:
            if cx.execute("UPDATE runs SET state='running' WHERE id=? AND mode='fixture' AND state='queued' AND cap=0",(rid,)).rowcount!=1:
                raise RuntimeError('fixture not initialized')
            run=dict(cx.execute('SELECT * FROM runs WHERE id=?',(rid,)).fetchone())
        folder=root/rid;folder.mkdir()
        shot={'beat':1,'seconds':1,'frames':30};name='shot-1.mp4'
        Engine(s,allow_live=False).stage(run,folder,'shot 1',11,name,
            lambda p:media.fixture_clip(p,shot),validate=lambda p:media.checked_clip(p,shot))
        s.hold(rid,'Settled qualification fixture; never resume.')
        app.tenants.admission.refresh()
        with s.tx(False) as cx:
            rows=[tuple(r) for r in cx.execute("SELECT r.mode,r.state,r.cap,s.state,s.provider,s.ceiling,s.artifact "
                "FROM runs r JOIN steps s ON s.run_id=r.id WHERE r.id=? AND s.name='shot 1'",(rid,))]
            if rows != [('fixture','hold',0,'done',None,0,name)]:raise RuntimeError('invalid linked offline artifact')
        media.checked_clip(folder/name,shot)
        data=(folder/name).read_bytes()
        if not 0<len(data)<=1024*1024 or sockets.call_count:raise RuntimeError('unbounded or networked fixture')
        return {'run':rid,'sha256':hashlib.sha256(data).hexdigest()}

if __name__=='__main__':
    print(json.dumps(seed('/data'),sort_keys=True))
