"""Offline CI build-tree edit; never run against the checked-out repository itself."""
import hashlib, sys
from pathlib import Path
def rewrite(p):
    raw=p.read_bytes()
    if hashlib.sha256(raw).hexdigest()!='405e0723aef56e8cbdb8929eb56c0526764a2521c791920d8f1c6c79385d88a6':raise RuntimeError('not pinned source')
    old=b"re.fullmatch(r'ghcr\\.io/reelfurnace/cutline-studio@sha256:[a-f0-9]{64}',m['candidate_id'])"
    new=b"(re.fullmatch(r'fixture-local-config:sha256:[a-f0-9]{64}',m['candidate_id']) and m['candidate_id'].encode()==b'fixture-local-config:'+protected_file(CONTROL.parent/'fixture-image-id', 80)[0])"
    if raw.count(old)!=1:raise RuntimeError('ambiguous predicate')
    raw=raw.replace(old,new);compile(raw,str(p),'exec');p.write_bytes(raw)
if __name__=='__main__':rewrite(Path(sys.argv[1]))
