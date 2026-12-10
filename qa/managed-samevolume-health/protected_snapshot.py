"""Offline disposable #164 fixtures only. Caller must stop all writers across all stores.
Does not prove startup/rollback, service identity, or dispatch eligibility.
stdin JSON: {key:64 hex digits, marker:64 hex digits, expected:optional baseline HMAC}.
Volume contains .rollback-fixture-id with marker, no newline, provisioned by harness.
Independent expected marker/key/baseline must remain outside and inaccessible to candidate.
"""
import hashlib, hmac, json, re, sqlite3, struct, sys
from pathlib import Path
from tools.v3_restore_inventory import catalog, read_database, read_json, SCHEMA


def signed(key, parts):
    acc = hmac.new(key, digestmod=hashlib.sha256)
    for part in parts:
        acc.update(struct.pack(">Q", len(part)))
        acc.update(part)
    return acc.digest()


def cell(x):
    if x is None: return b'n'
    if isinstance(x, bytes): return b'b' + x
    if isinstance(x, str): return b't' + x.encode()
    if isinstance(x, int): return b'i' + str(x).encode()
    if isinstance(x, float): return b'f' + struct.pack(">d", x)
    raise ValueError("invalid SQL type")


def snapshot(root, key, marker):
    if len(key) != 32 or not re.fullmatch("[0-9a-f]{64}", marker): raise ValueError("invalid fixture input")
    root = Path(root)
    marker_path = root / ".rollback-fixture-id"
    if (root.resolve() != root or marker_path.is_symlink() or not marker_path.is_file()
        or not hmac.compare_digest(marker_path.read_bytes(), marker.encode())
        or read_json(root / "FIXTURE_ONLY.json") != {"schema_version": "cutline.restore-rehearsal.v1", "synthetic": True}):
        raise ValueError("untrusted fixture")
    parts = [b'rollback-state-v1', marker.encode()]
    for scope in catalog(root):
        parts.append(json.dumps(scope,sort_keys=True).encode())
        with read_database(root / scope["directory"] / "studio.sqlite3") as cx:
            for typ, name, sql in cx.execute("SELECT type,name,sql FROM sqlite_schema ORDER BY type,name"):
                parts.extend([cell(typ),cell(name),cell(sql)])
                if typ != 'table': continue
                ident = '"' + name.replace('"','""') + '"'
                rows = (signed(key,(cell(x) for x in row)) for row in cx.execute('SELECT * FROM '+ident))
                parts.append(signed(key,sorted(rows)))
    return signed(key,parts).hex()


"""Offline #146 verifier only; no Docker or application API; all real writers must be stopped."""
import hashlib,hmac,json,os,re,stat,sys,tempfile
from pathlib import Path
from tools.v3_restore_inventory import file_record
LIMIT=24*1024*1024
class Refused(Exception):pass
def fail(code):raise Refused(code)
def need(t,code):
    if not t: fail(code)
def stamp(s):return (s.st_dev,s.st_ino,s.st_mode,s.st_size,s.st_mtime_ns,s.st_ctime_ns,s.st_nlink)
def inventory(root):
    out={}; used=0
    def walk(p):
        nonlocal used
        need(len(p.relative_to(root).parts)<=8,'INPUT_LIMIT')
        out[p.relative_to(root)]=stamp(p.lstat())
        with os.scandir(p) as entries:
            for e in entries:
                q=Path(e.path);s=e.stat(follow_symlinks=False)
                need(len(out)<256,'INPUT_LIMIT')
                if stat.S_ISDIR(s.st_mode):walk(q);continue
                need(stat.S_ISREG(s.st_mode) and s.st_nlink==1,'INPUT_TYPE')
                used+=s.st_size;need(0<=s.st_size<=LIMIT and used<=LIMIT,'INPUT_LIMIT')
                out[q.relative_to(root)]=stamp(s)
    walk(root);return out
def quiescent(root,key,marker,*,scratch,check_idle=False):
    need(root.is_absolute() and root.resolve()==root and root.is_dir() and not root.is_symlink(),'INPUT_ROOT')
    need(type(marker) is str and re.fullmatch('[0-9a-f]{64}',marker) and len(key)==32,'INPUT_AUTH')
    # The baseline and key stay external. Never create SQLite SHM on evidence mount.
    before=inventory(root)
    need(Path('.rollback-fixture-id') in before and before[Path('.rollback-fixture-id')][3]==64 and
         hmac.compare_digest((root/'.rollback-fixture-id').read_bytes(),marker.encode()),'VOLUME_MARKER')
    need(not scratch.resolve().is_relative_to(root) and not root.is_relative_to(scratch.resolve()),'SCRATCH_OVERLAP')
    with tempfile.TemporaryDirectory(dir=scratch,prefix='cutline-verifier-') as tmp:
        clone=Path(tmp);hashes={}
        for rel,meta in sorted(before.items()):
            if rel==Path('.'):continue
            dst=clone/rel
            if stat.S_ISDIR(meta[2]):dst.mkdir(mode=0o700);continue
            if rel.name.endswith('.sqlite3-shm'):
                need(rel.with_name(rel.name[:-4]) in before,'ORPHAN_SHM')  # copied SHM may be rebuilt privately
            if rel.name.endswith('.sqlite3-wal'):need(rel.with_name(rel.name[:-4]) in before,'ORPHAN_WAL')
            hashes[rel]=file_record(root/rel,maximum=LIMIT,destination=dst)
            need(file_record(dst,maximum=LIMIT)==hashes[rel],'COPY_MISMATCH')
        need(inventory(root)==before,'SOURCE_CHANGED')
        # Same original integrity, catalog, HMAC and row checks; no immutable=1.
        if check_idle:
            import runpy
            try:runpy.run_path('/app/deploy/node404/deploy-cutline')['assert_idle'](clone,require_contract=True)
            except Exception:fail('COPIED_VOLUME_NOT_IDLE')
        try: result=snapshot(clone,key,marker)
        except Exception:fail('COPIED_CATALOG_OR_SQLITE_HOLD')
        need(inventory(root)==before,'SOURCE_CHANGED')
        need(all(file_record(root/rel,maximum=LIMIT)==digest for rel,digest in hashes.items()) and inventory(root)==before,'SOURCE_CHANGED')
        return result
def main():
    try:
        cfg=json.load(sys.stdin)
        result=quiescent(Path('/data'),bytes.fromhex(cfg['key']),cfg['marker'],scratch=Path('/tmp'),check_idle=cfg.get('check_idle') is True)
        if 'expected' in cfg:need(hmac.compare_digest(cfg['expected'],result),'DIGEST_MISMATCH')
        print(result)
    except Refused as e:sys.exit(str(e))
    except OSError:sys.exit('INPUT_OR_SCRATCH_IO_HOLD')
    except Exception:sys.exit('VERIFIER_INPUT_HOLD')
if __name__=='__main__':main()
