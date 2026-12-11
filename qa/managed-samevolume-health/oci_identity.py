"""Pin the local fixture's actual linux/arm64 image manifest and config in its transport.
No registry, extraction or synthetic stand-in for a missing manifest.
"""
import hashlib, json, re, tarfile


def image_manifest(archive, iid):
    def need(ok):
        if not ok: raise ValueError('missing or ambiguous fixture OCI manifest')
    def digest(raw):return 'sha256:'+hashlib.sha256(raw).hexdigest()
    seen=set(); matches=set()
    index_types={'application/vnd.oci.image.index.v1+json','application/vnd.docker.distribution.manifest.list.v2+json'}
    manifest_types={'application/vnd.oci.image.manifest.v1+json','application/vnd.docker.distribution.manifest.v2+json'}
    config_types={'application/vnd.oci.image.config.v1+json','application/vnd.docker.container.image.v1+json'}
    need(isinstance(iid,str) and re.fullmatch('sha256:[a-f0-9]{64}',iid))
    with tarfile.open(archive, 'r:') as tar:
        members={}
        for m in tar:
            if m.name.startswith('blobs/sha256/') or m.name in ('index.json','oci-layout'):
                need(m.name not in members);members[m.name]=m
        def raw(name, size=None):
            m=members.get(name);need(m and m.isfile() and 0<m.size<=1024*1024 and (size is None or size==m.size))
            with tar.extractfile(m) as f: return f.read()
        need(json.loads(raw('oci-layout'))=={'imageLayoutVersion':'1.0.0'})
        def read(desc):
            dg=desc['digest'];need(isinstance(dg,str) and re.fullmatch('sha256:[a-f0-9]{64}',dg))
            data=raw('blobs/sha256/'+dg[7:],desc['size']);need(digest(data)==dg);return json.loads(data)
        def walk(desc,depth):
            need(depth<5 and len(seen)<64)
            if desc['digest'] in seen:return
            seen.add(desc['digest'])
            obj=read(desc); typ=desc['mediaType']
            need(obj.get('schemaVersion')==2 and obj.get('mediaType',typ)==typ)
            if typ in index_types:
                for child in obj['manifests']:walk(child,depth+1)
            elif typ in manifest_types:
                cfg=obj['config']
                if cfg['digest']==iid:
                    need(cfg['mediaType'] in config_types); actual=read(cfg)
                    need(actual['os']=='linux' and actual['architecture']=='arm64')
                    need(type(obj['layers']) is list and len(obj['layers'])==len(actual['rootfs']['diff_ids'])>0)
                    for layer in obj['layers']:
                        dg=layer['digest'];need(re.fullmatch('sha256:[a-f0-9]{64}',dg))
                        m=members.get('blobs/sha256/'+dg[7:])
                        need(m and m.isfile() and m.size==layer['size'])
                    matches.add(desc['digest'])
            else:need(False)
        index=json.loads(raw('index.json')); need(index.get('schemaVersion')==2)
        for child in index['manifests']:walk(child,0)
    need(len(matches)==1);return next(iter(matches))
