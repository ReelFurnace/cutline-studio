"""Synthetic host-journal study. No daemon, ticket issuance or runtime authority."""
import sqlite3 as S, tempfile, os, unittest, multiprocessing, threading, concurrent.futures
from contextlib import closing
def initialize(c):
 c.executescript("""
 PRAGMA foreign_keys=ON;
 CREATE TABLE ids(id TEXT PRIMARY KEY NOT NULL CHECK(length(id)=64 AND id NOT GLOB '*[^0-9a-f]*'), role TEXT NOT NULL CHECK(role IN ('deploy','claim')));
 CREATE TABLE incident(origin TEXT PRIMARY KEY REFERENCES ids(id), image TEXT NOT NULL,volume TEXT NOT NULL,cid TEXT NOT NULL UNIQUE, boot TEXT NOT NULL, pid INTEGER NOT NULL, birth INTEGER NOT NULL, deployment_epoch INTEGER NOT NULL UNIQUE,generation INTEGER NOT NULL,decision TEXT NOT NULL,evidence TEXT NOT NULL, UNIQUE(boot,pid,birth));
 CREATE TABLE used(origin TEXT PRIMARY KEY REFERENCES incident(origin), ticket TEXT UNIQUE NOT NULL REFERENCES ids(id));
 CREATE TRIGGER immutable_ids BEFORE UPDATE ON ids BEGIN SELECT RAISE(ABORT,'immutable'); END;
 CREATE TRIGGER retain_ids BEFORE DELETE ON ids BEGIN SELECT RAISE(ABORT,'immutable'); END;
 CREATE TRIGGER immutable_used BEFORE UPDATE ON used BEGIN SELECT RAISE(ABORT,'immutable'); END;
 CREATE TRIGGER retain_used BEFORE DELETE ON used BEGIN SELECT RAISE(ABORT,'immutable'); END;
 """)
def connect(path):
 c=S.connect(path,isolation_level=None);c.execute("pragma foreign_keys=on");return c
def txn(c,fn):
 c.execute("BEGIN IMMEDIATE")
 try: result=fn();c.commit();return result
 except BaseException:c.rollback();raise
def deploy(c,i,cid='cid',life=('boot-id',451,120044),epoch=1):
 def write():
  c.execute("insert into ids values(?,'deploy')",(i,))
  c.execute("insert into incident values(?,'iid','volume',?,?,?,?,?,0,'unapproved','unknown')",(i,cid,*life,epoch))
 txn(c,write)
def advance(c,i,g,decision,evidence):
 # Test stand-in for protected host authority; generation changes for every authorization or invalidation.
 def write():
  if c.execute("update incident set generation=generation+1,decision=?,evidence=? where origin=? and generation=?",(decision,evidence,i,g)).rowcount!=1:raise ValueError('stale')
 txn(c,write)
def claim(c,i,g,identity,ticket):
 def write():
  record=c.execute("select generation,decision,evidence,image,volume,cid from incident where origin=?",(i,)).fetchone()
  if record!=(g,'authorized-crash','retired-quiescent-settled',*identity):raise ValueError('hold')
  c.execute("insert into ids values(?,'claim')",(ticket,))
  c.execute("insert into used values(?,?)",(i,ticket))
  return 'claimed-not-started'
 return txn(c,write)
A,B,C,D=[x*64 for x in 'abcd']; identity=('iid','volume','cid')
def lose_ack(db):
 with closing(connect(db)) as c:claim(c,A,1,identity,B);os._exit(23)
class Cases(unittest.TestCase):
 def setUp(self):
  t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.db=t.name+'/journal'
  self.a=connect(self.db);self.b=connect(self.db);self.addCleanup(self.a.close);self.addCleanup(self.b.close)
  initialize(self.a);deploy(self.a,A)
 def auth(self):advance(self.a,A,0,'authorized-crash','retired-quiescent-settled')
 def test_changed_evidence_and_operator_stop(self):
  self.auth()
  for old,reason,evid in [(1,'authorized-crash','uncertain'),(2,'operator-stop','retired-quiescent-settled')]:
   advance(self.b,A,old,reason,evid)
   for g in [old,old+1]:
    with self.assertRaises(ValueError):claim(self.a,A,g,identity,B)
 def test_collision_both_directions(self):
  deploy(self.b,C,'cid-two',('boot-id',452,120046),2);self.auth()
  for reused in (C,A):
   with self.assertRaises(S.IntegrityError):claim(self.a,A,1,identity,reused)
  claim(self.a,A,1,identity,B)
  with self.assertRaises(S.IntegrityError):deploy(self.b,B)
 def test_origin_alias(self):
  for cid,life,epoch in [('cid',('boot-id',452,121044),2),('new',('boot-id',451,120044),2),('new',('boot-id',452,121044),1)]:
   with self.assertRaises(S.IntegrityError):deploy(self.b,B,cid,life,epoch)
  self.assertIsNone(self.b.execute('select id from ids where id=?',(B,)).fetchone())
 def test_racing_controllers(self):
  self.auth(); ready=threading.Barrier(2)
  def contender(ticket):
   with closing(connect(self.db)) as conn:
    ready.wait(5)
    try:return claim(conn,A,1,identity,ticket)
    except S.IntegrityError:return 'hold'
  with concurrent.futures.ThreadPoolExecutor(2) as pool:
   self.assertEqual(sorted(pool.map(contender,(C,D))),['claimed-not-started','hold'])
 def test_lost_ack(self):
  self.auth();p=multiprocessing.get_context('spawn').Process(target=lose_ack,args=(self.db,));p.start();p.join(10);self.assertEqual(p.exitcode,23)
  with closing(connect(self.db)) as reopened:
   self.assertEqual(reopened.execute('select * from used').fetchall(),[(A,B)])
   advance(reopened,A,1,'authorized-crash','retired-quiescent-settled')
   with self.assertRaises(S.IntegrityError):claim(reopened,A,2,identity,D)
   self.assertIsNone(reopened.execute('select id from ids where id=?',(D,)).fetchone())
 def test_unapproved_wrong_identity(self):
  with self.assertRaises(ValueError):claim(self.a,A,0,identity,B)
  self.auth()
  for ix in range(3):
   bad=list(identity);bad[ix]='changed'
   with self.assertRaises(ValueError):claim(self.a,A,1,bad,B)
if __name__=='__main__':unittest.main()
