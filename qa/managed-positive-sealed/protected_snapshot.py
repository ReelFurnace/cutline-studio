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


if __name__ == '__main__':
    try:
        cfg = json.load(sys.stdin)
        result = snapshot(Path(sys.argv[1]), bytes.fromhex(cfg['key']), cfg['marker'])
        if 'expected' in cfg and not hmac.compare_digest(cfg['expected'],result): raise ValueError()
        print(result)
    except Exception:
        sys.exit('Protected fixture state verification failed')
