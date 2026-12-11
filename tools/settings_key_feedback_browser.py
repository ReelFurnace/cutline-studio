"""Native keyboard/AX contracts. Each branch owns a fresh loopback-only fixture."""
from threading import Event
import json
import time

from tools.legacy_browser_fixture import FIXTURE_KEY, running_fixture
from cutline.provider_settings import save_settings
from cutline.workspaces import COOKIE


def check_key_feedback(command, api, cdp, js):
    def wait(check):
        end=time.monotonic()+6
        while time.monotonic()<end:
            if check():return
            time.sleep(.05)
        raise AssertionError("Settings feedback expectation did not settle")

    def key(value):
        command(api+"/actions",{"actions":[{"type":"key","id":"qa-feedback","actions":[
            {"type":"keyDown","value":value},{"type":"keyUp","value":value}]}]})

    def tab_to(id):
        for _ in range(80):
            if js("return document.activeElement.id==='"+id+"'"):return
            key("\ue004")
        raise AssertionError("Settings keyboard target unreachable: "+id)

    def ax_input():
        root=cdp("DOM.getDocument",depth=0)["root"]["nodeId"]
        node=cdp("DOM.querySelector",nodeId=root,selector="#provider-key")["nodeId"]
        backend=cdp("DOM.describeNode",nodeId=node)["node"]["backendNodeId"]
        tree=cdp("Accessibility.getPartialAXTree",backendNodeId=backend,fetchRelatives=False)["nodes"]
        item=next(x for x in tree if x.get("backendDOMNodeId")==backend)
        assert not item["ignored"] and item["name"]["value"]=="New Gemini API key"
        return item.get("description",{}).get("value","")

    for moved,width,late in ((False,320,None),(True,390,None),(False,320,"ack"),(False,390,"readback"),(False,390,"readback-error")):
        with running_fixture() as f:
            studio=f.studio
            b=studio.workspaces.create("Alternate QA")
            with studio.workspaces.store(b).tx() as cx:save_settings(cx,{"enabled":True,"key":FIXTURE_KEY+"-alternate"})
            before=f.snapshot("accepted");posts=[];pending=Event();release=Event()
            class Gate:
                def __getattr__(self,k):return getattr(studio,k)
                def __call__(self,environ,start):
                    path,verb=environ["PATH_INFO"],environ["REQUEST_METHOD"]
                    if verb not in ("GET","HEAD"):
                        posts.append((verb,path))
                        if posts!=[("POST","/api/providers/key")]:
                            start("405 Method Not Allowed",[("Content-Length","0")]);return [b""]
                    if late=="readback-error" and posts and path=="/api/providers" and not pending.is_set():
                        pending.set()
                        start("503 Service Unavailable",[("Content-Type","application/json"),("Content-Length","2")]);return [b"{}"]
                    if moved and path=="/api/providers" and posts and not release.is_set():
                        pending.set()
                        if not release.wait(10):
                            start("503 Service Unavailable",[("Content-Length","0")]);return [b""]
                    return studio(environ,start)
            f.studio=Gate()
            try:
                cdp("Network.clearBrowserCookies")
                cdp("Network.setExtraHTTPHeaders",headers={"Authorization":studio.credential})
                cdp("Emulation.setDeviceMetricsOverride",width=width,height=844,deviceScaleFactor=1,mobile=True)
                command(api+"/url",{"url":f.url+"/settings"})
                wait(lambda:js("return document.querySelector('#provider-key-remove')?.hidden===false"))
                js("""const field=document.getElementById('provider-key'), status=document.getElementById('provider-key-status'),
                      live=document.getElementById('provider-key-announcement'); window.keyQA={changes:0,focusReads:0};
                      field.setAttribute('aria-describedby','provider-key-note'); // Existing unrelated association.
                      field.addEventListener('focus',()=>{if(status.textContent==='Gemini key removed.' &&
                        field.getAttribute('aria-describedby')==='provider-key-status provider-key-note' &&
                        !document.getElementById('provider-key-controls').hasAttribute('aria-busy'))keyQA.focusReads++});
                      new MutationObserver(records=>{for(const r of records)for(const n of r.addedNodes)
                        if(n.textContent==='Gemini key removed.')keyQA.changes++}).observe(live,{childList:true,subtree:true});""")
                baseline=ax_input()
                assert baseline and "Gemini key removed" not in baseline
                tab_to("provider-key-remove");key("\ue007");tab_to("provider-key-cancel");key("\ue007")
                wait(lambda:js("return !document.querySelector('#provider-key-dialog').open && document.activeElement.id==='provider-key-remove'"))
                key("\ue007");key("\ue00c")
                wait(lambda:js("return !document.querySelector('#provider-key-dialog').open && document.activeElement.id==='provider-key-remove'"))
                assert not posts
                if late:
                    # Pause delivery of the real response, not the server or B's independent load.
                    # The task posted after JSON consumption lets the app's promise handlers
                    # run before inspecting B; no timing sleep and no duplicate request.
                    js("""const original=window.fetch.bind(window), channel=new MessageChannel();
                          channel.port1.onmessage=()=>{window.oldDeliveryFinished=true};
                          let submitted=false,alreadyHeld=false;
                          window.fetch=async(path,options)=>{
                            if(options?.method==='POST')submitted=true;
                            const res=await original(path,options);
                            if(!alreadyHeld && submitted && path===TARGET){
                              alreadyHeld=true;
                              await new Promise(resolve=>window.releaseOldDelivery=resolve);
                              const read=res.json.bind(res);
                              res.json=async()=>{try{return await read()}finally{channel.port2.postMessage(1)}};
                            }return res;
                          };""".replace("TARGET",json.dumps("/api/providers/key" if late=="ack" else "/api/providers")))
                key("\ue007");tab_to("provider-key-confirm");key("\ue007")
                if moved:
                    assert pending.wait(3)
                    key("\ue004")
                    assert js("""const el=document.activeElement;window.keyQADestination=el;
                              return el!==document.body && !el.matches('#provider-key,#provider-key-remove')""")
                    release.set()
                def refresh(expect):
                    # Exercise the actual in-place Settings reload handler. Its button
                    # is normally hidden while healthy; a navigation would discard the page.
                    js("document.getElementById('settings-reload').click()")
                    wait(lambda:js("return !document.getElementById('settings-reload').disabled && document.getElementById('workspace-picker').value==="+json.dumps(expect)))
                if late:
                    wait(lambda:js("return typeof window.releaseOldDelivery==='function'"))
                else:
                    wait(lambda:js("return document.querySelector('#provider-key-status').textContent==='Gemini key removed.'"))
                    assert js("return !document.querySelector('#provider-key-status').closest('[aria-live],[role=status],[role=alert]')")
                    assert js("return document.documentElement.scrollWidth<=innerWidth")
                    assert js("return document.querySelector('#provider-key-announcement').textContent")==("Gemini key removed." if moved else "")
                    if moved:
                        assert js("return document.activeElement===window.keyQADestination && keyQA.focusReads===0 && keyQA.changes===1")
                        assert ax_input()==baseline
                    else:
                        assert js("return document.activeElement.id==='provider-key' && keyQA.focusReads===1 && keyQA.changes===0")
                        assert ax_input()=="Gemini key removed. "+baseline
                        key("\ue004")
                        assert js("return document.activeElement.id!=='provider-key' && document.querySelector('#provider-key').getAttribute('aria-describedby')==='provider-key-note'")
                        assert ax_input()==baseline and js("return document.querySelector('#provider-key-status').textContent==='Gemini key removed.' && keyQA.changes===0")
                    refresh("default")
                    assert js("return document.getElementById('provider-key-status').textContent==='Gemini key removed.'")
                    assert js("return document.getElementById('provider-key-announcement').textContent")==("Gemini key removed." if moved else "")
                # Account-wide feedback must survive same-account workspace switches.
                js("document.getElementById('account-key-status').textContent='Existing account feedback';document.getElementById('account-key-announcement').textContent='Existing account feedback'")
                cookie=cdp("Network.setCookie",url=f.url,name=COOKIE,value=b,path="/",httpOnly=True)
                assert cookie.get("success",True)
                refresh(b)  # The shared cookie has changed as it would in another tab.
                def b_is_clean():
                    return js("""return document.getElementById('key-status').textContent.includes('Workspace override') &&
                        document.getElementById('provider-key-status').textContent==='' &&
                        document.getElementById('provider-key-announcement').textContent==='' &&
                        document.getElementById('account-key-status').textContent==='Existing account feedback' &&
                        document.getElementById('account-key-announcement').textContent==='Existing account feedback' &&
                        document.getElementById('provider-key').getAttribute('aria-describedby')==='provider-key-note' &&
                        document.getElementById('provider-key-progress').hidden &&
                        !document.getElementById('provider-key-controls').hasAttribute('aria-busy') &&
                        !document.getElementById('provider-key-controls').disabled && document.getElementById('settings-reload').hidden""")
                assert b_is_clean()
                if late:
                    js("window.releaseOldDelivery()")
                    wait(lambda:js("return window.oldDeliveryFinished===true"))
                    assert b_is_clean()
                after=f.snapshot("accepted")
                assert posts==[("POST","/api/providers/key")] and before["current_key_configured"] and not after["current_key_configured"]
                assert all(before[k]==after[k] for k in ("exposure_cents","pin_identity_sha256","receipt_identity_sha256","actions"))
                assert not f.blocked and f.studio.worker is None
                print(f"Settings {width}px: {late or ('retained focus' if moved else 'restored focus')}; B shows only its own state; one removal; original receipt/pin/exposure unchanged.",flush=True)
            finally:
                release.set()
                cdp("Network.setExtraHTTPHeaders",headers={})

def check_lifecycle(command,api,cdp,js,*,cases=("families","same-scope-race","lost-ack","rejected","conflict","invalid-ack","incompatible-scope","incompatible-status","inherit-missing","remove-with-default","dependent-outcome","split-inherited-source","navigation","persisted-handlers","persisted-pending-save")):
    """One coherent product matrix; controls are real keys, all data disposable."""
    def wait(predicate):
        end=time.monotonic()+6
        while time.monotonic()<end:
            if predicate():return
            time.sleep(.04)
        raise AssertionError("Provider lifecycle observation did not settle")
    def press(value):
        command(api+"/actions",{"actions":[{"type":"key","id":"lifecycle","actions":[
            {"type":"keyDown","value":value},{"type":"keyUp","value":value}]}]})
    def tab_to(target):
        for _ in range(85):
            if js("return document.activeElement.id==="+json.dumps(target)):return
            press("\ue004")
        raise AssertionError("Unreachable fixture control: "+target)
    def ready():
        return js("return !document.getElementById('provider-key-controls').disabled && !document.getElementById('settings-reload').disabled")
    for case in cases:
        with running_fixture() as f:
            studio=f.studio
            initial=f.snapshot("accepted")
            b=studio.workspaces.create("Second studio")
            with studio.workspaces.store(b).tx() as cx:save_settings(cx,{"enabled":True,"key":FIXTURE_KEY+"-second"})
            writes=[]
            class Audit:
                def __getattr__(self,k):return getattr(studio,k)
                def __call__(self,env,start):
                    if env["REQUEST_METHOD"] not in ("GET","HEAD"):
                        path=env["PATH_INFO"];writes.append((path,env.get("HTTP_X_CUTLINE_WORKSPACE")))
                        permitted={"/api/providers/key","/api/providers/account-key"}
                        if case=="persisted-pending-save":permitted.add("/api/settings")
                        if env["REQUEST_METHOD"]!="POST" or path not in permitted:
                            start("405 Method Not Allowed",[("Content-Length","0")]);return [b""]
                    return studio(env,start)
            f.studio=Audit()
            try:
                cdp("Network.clearBrowserCookies");cdp("Network.setExtraHTTPHeaders",headers={"Authorization":studio.credential})
                command(api+"/url",{"url":f.url+"/settings"});wait(ready)
                def reveal_next(field):
                    # Native tab order: password input -> its Show/Hide button.
                    press("\ue004")
                    assert js("return document.activeElement.getAttribute('aria-controls')==="+json.dumps(field))
                    press("\ue007")
                    assert js("return document.getElementById("+json.dumps(field)+").type==='text' && document.activeElement.getAttribute('aria-pressed')==='true'")
                def concealed(field):
                    return js("const input=document.getElementById("+json.dumps(field)+");"
                              "const b=document.querySelector('button[aria-controls='+input.id+']');"
                              "return !input.value && input.type==='password' && b.getAttribute('aria-pressed')==='false' && b.textContent==='Show' && b.getAttribute('aria-label')==='Show key'")
                def removal(field):
                    tab_to(field+"-remove");press("\ue007");tab_to("provider-key-confirm");press("\ue007")
                def save(field,suffix):
                    tab_to(field)
                    cdp("Input.insertText",text=FIXTURE_KEY+"-"+suffix);press("\ue007")
                def expect(field,message,focused):
                    wait(lambda:js("return document.getElementById("+json.dumps(field+'-status')+").textContent==="+json.dumps(message)))
                    # AX evidence is a semantic contract, never a hearing verdict.
                    assert js("return document.activeElement.id")==focused, (case,field,"focus")
                    assert js("return document.getElementById("+json.dumps(field+'-announcement')+").textContent")==""
                    assert js("return document.activeElement.getAttribute('aria-describedby')?.split(/\\s+/).includes("+json.dumps(field+"-status")+")")
                if case=="families":
                    save("account-key","acct");expect("account-key","Gemini key saved.","account-key")
                    assert f.request("/api/providers")[1]["account_key"]["configured"]
                    tab_to("provider-key-inherit");press("\ue007");expect("provider-key","Using the account default.","provider-key")
                    cfg=f.request("/api/providers")[1];assert cfg["key"]["policy"]=="inherit" and cfg["key"]["source"]=="account"
                    save("provider-key","work");expect("provider-key","Gemini key saved.","provider-key")
                    cfg=f.request("/api/providers")[1];assert cfg["key"]["policy"]=="override" and cfg["account_key"]["configured"]
                    removal("account-key");expect("account-key","Gemini key removed.","account-key")
                    cfg=f.request("/api/providers")[1];assert not cfg["account_key"]["configured"] and cfg["key"]["source"]=="stored"
                    removal("provider-key");expect("provider-key","Gemini key removed.","provider-key")
                    assert not f.request("/api/providers")[1]["key"]["configured"]
                    assert writes==[(p,"default") for p in ("/api/providers/account-key","/api/providers/key","/api/providers/key","/api/providers/account-key","/api/providers/key")]
                elif case=="same-scope-race":
                    # Take actual pre-command snapshots. Reorder delivery, not bytes,
                    # so a stale full refresh cannot redraw its configured key after
                    # the newer mutation has been acknowledged and verified.
                    js("""const fetch0=window.fetch.bind(window);
                      window.prior=Promise.all(['/api/settings','/api/providers'].map(p=>fetch0(p)));
                      let write=false,held=false,late=false;
                      window.fetch=async(p,o)=>{
                        if(o?.method==='POST'&&!write){
                          const r=await fetch0(p,o);write=true;
                          await new Promise(ok=>window.releaseReceipt=ok);return r;
                        }
                        if(write&&!held&&p==='/api/settings'){
                          held=true;const saved=(await prior)[0].clone();
                          await new Promise(ok=>window.releaseRead=()=>{late=true;ok()});return saved;
                        }
                        if(late&&p==='/api/providers')return (await prior)[1].clone();
                        return fetch0(p,o);
                      };
                      prior.then(async rs=>{window.wasConfigured=(await rs[1].clone().json()).key.configured})""")
                    wait(lambda:js("return window.wasConfigured===true"))
                    removal("provider-key");wait(lambda:js("return typeof releaseReceipt==='function'"))
                    js("document.getElementById('settings-reload').click()");wait(lambda:js("return typeof releaseRead==='function'"))
                    # Competing controls are visibly disabled throughout the pending operation.
                    assert js("return ['account-key','provider-key','provider-model'].every(id=>document.getElementById(id+'-controls').disabled)")
                    js("releaseReceipt()");wait(lambda:js("return document.getElementById('provider-key-status').textContent==='Gemini key removed.'"))
                    js("releaseRead()");wait(ready)
                    assert js("return document.getElementById('provider-key-remove').hidden && document.getElementById('key-status').textContent==='Not configured'")
                    assert not f.request("/api/providers")[1]["key"]["configured"]
                    assert writes==[("/api/providers/key","default")]
                elif case=="lost-ack":
                    js("""const fetch0=window.fetch.bind(window);window.fetch=async(p,o)=>{
                       const r=await fetch0(p,o);if(o?.method==='POST' && p==='/api/providers/key')throw TypeError("fixture lost acknowledgement");
                       return r};""")
                    removal("provider-key")
                    wait(lambda:js("return document.getElementById('provider-key-status').textContent.includes('could not confirm')"))
                    assert js("return document.getElementById('provider-key-controls').disabled && !document.getElementById('settings-reload').hidden")
                    assert not f.request("/api/providers")[1]["key"]["configured"]
                    js("document.getElementById('settings-reload').click()");wait(ready)
                    assert js("return document.getElementById('provider-key-status').textContent.includes('earlier change was not confirmed')")
                    assert writes==[("/api/providers/key","default")]
                elif case in ("invalid-ack","rejected"):
                    # Test a genuine validation rejection (no write), or a successful
                    # commit whose returned receipt is malformed. Neither may be replayed.
                    if case=="invalid-ack":
                        js("""const fetch0=window.fetch.bind(window);window.fetch=async(p,o)=>{
                            const r=await fetch0(p,o);
                            return o?.method==='POST'?new Response('{}',{status:200}):r};""")
                    else:
                        js("""const fetch0=window.fetch.bind(window);window.fetch=async(p,o)=>{
                            if(o?.method==='POST')o={...o,body:'{"remove":false}'};
                            return fetch0(p,o)};""")
                    removal("provider-key")
                    if case=="rejected":
                        wait(lambda:js("return document.getElementById('provider-key-status').textContent.includes('studio rejected')"))
                        assert ready() and f.request("/api/providers")[1]["key"]["configured"]
                    else:
                        wait(lambda:js("return document.getElementById('provider-key-status').textContent.includes('could not confirm')"))
                        assert not ready() and not f.request("/api/providers")[1]["key"]["configured"]
                    assert writes==[("/api/providers/key","default")]
                elif case=="conflict":
                    # Real server validation rejects this nonempty synthetic value with 409.
                    tab_to("provider-key");cdp("Input.insertText",text="invalid");press("\ue007")
                    wait(lambda:js("return document.getElementById('provider-key-status').textContent.includes('studio rejected')"))
                    assert not ready() and f.request("/api/providers")[1]["key"]["configured"]
                    assert js("return document.getElementById('workspace-inputs').disabled")
                    assert js("""const reason=document.getElementById('provider-key-status'),retry=document.getElementById('settings-reload'),
                      a=reason.getBoundingClientRect(),b=retry.getBoundingClientRect();
                      return document.activeElement===retry && reason.nextElementSibling===retry &&
                        b.top-a.bottom>=0 && b.top-a.bottom<100 && a.top>=0 && b.bottom<=innerHeight &&
                        retry.getAttribute('aria-describedby').split(/\\s+/).includes(reason.id) &&
                        !document.getElementById('provider-key-announcement').textContent""")
                    press("\ue007");wait(ready)
                    expect("provider-key","Current settings refreshed. The earlier change was rejected.","provider-key")
                    assert writes==[("/api/providers/key","default")]
                elif case in ("incompatible-scope","incompatible-status"):
                    # Break only the response snapshot after a real committed write.
                    # A scope disagreement must freeze workspace editing as well.
                    js("""const fetch0=window.fetch.bind(window);let posted=false,inject=true;
                      window.fetch=async(p,o)=>{const res=await fetch0(p,o);
                        if(o?.method==='POST')posted=true;
                        else if(posted&&inject&&p==='/api/providers'){inject=false;const d=await res.json();
                          CHANGE;return new Response(JSON.stringify(d),{status:200})}
                        return res};""".replace("CHANGE", "d.workspace_id='other'" if case=="incompatible-scope" else
                            "d.key.source='account';d.key.policy='override'"))
                    removal("provider-key")
                    wait(lambda:js("return document.getElementById('provider-key-status').textContent.startsWith('Saved. Reload')"))
                    assert not ready() and js("return document.getElementById('key-status').textContent==='Not verified'")
                    if case=="incompatible-scope":assert js("return document.getElementById('workspace-inputs').disabled")
                    js("document.getElementById('settings-reload').click()");wait(ready)
                    assert js("return document.getElementById('key-status').textContent==='Not configured'")
                    assert writes==[("/api/providers/key","default")]
                elif case in ("inherit-missing","remove-with-default"):
                    save("account-key","fixture");expect("account-key","Gemini key saved.","account-key")
                    if case=="inherit-missing":
                        # A different tab deletes the account default after the current
                        # view was verified but before the actual keyboard inherit action.
                        assert f.request("/api/providers/account-key",{"remove":True})[0]==200
                        tab_to("provider-key-inherit");press("\ue007")
                        expect("provider-key","Set to inherit. No usable account default is available.","provider-key")
                        data=f.request("/api/providers")[1]
                        assert data["key"]["policy"]=="inherit" and data["key"]["source"]=="missing" and not data["key"]["configured"]
                        assert writes==[("/api/providers/account-key","default")]*2+[("/api/providers/key","default")]
                    else:
                        removal("provider-key");expect("provider-key","Gemini key removed.","provider-key")
                        data=f.request("/api/providers")[1]
                        assert data["account_key"]["ready"] and data["key"]["policy"]=="disabled" and data["key"]["source"]=="stored" and not data["key"]["configured"]
                        assert writes==[("/api/providers/account-key","default"),("/api/providers/key","default")]
                elif case in ("dependent-outcome","split-inherited-source"):
                    save("account-key","fixture");expect("account-key","Gemini key saved.","account-key")
                    tab_to("provider-key-inherit");press("\ue007")
                    expect("provider-key","Using the account default.","provider-key")
                    if case=="dependent-outcome":
                        removal("account-key");expect("account-key","Gemini key removed.","account-key")
                        assert js("return document.getElementById('key-status').textContent==='Not configured' && ['provider-key-status','provider-key-announcement'].every(id=>!document.getElementById(id).textContent)")
                        assert writes==[("/api/providers/account-key","default"),("/api/providers/key","default"),("/api/providers/account-key","default")]
                    else:
                        # Reproduce disagreeing public projections during rotation: the
                        # effective response came from the genuine previous snapshot,
                        # while the account half comes from the genuinely newer one.
                        js("""window.captured=fetch('/api/providers').then(r=>r.json()).then(d=>window.priorEffective=d.key);
                            const fetch0=window.fetch.bind(window);let once=true;
                            window.fetch=async(p,o)=>{const r=await fetch0(p,o);if(once&&p==='/api/providers'){
                              once=false;const d=await r.json();d.key=await captured;
                              window.inconsistent=d.key.masked!==d.account_key.masked;return new Response(JSON.stringify(d))}return r};""")
                        wait(lambda:js("return !!window.priorEffective"))
                        assert f.request("/api/providers/account-key",{"key":FIXTURE_KEY+"-rotated"})[0]==200
                        js("document.getElementById('settings-reload').click()")
                        wait(lambda:js("return window.inconsistent===true && document.getElementById('key-status').textContent==='Not verified'"))
                        assert not ready() and js("return document.getElementById('account-key-value').textContent==='Not verified'")
                        js("document.getElementById('settings-reload').click()");wait(ready)
                        assert writes==[("/api/providers/account-key","default"),("/api/providers/key","default"),("/api/providers/account-key","default")]
                elif case=="persisted-pending-save":
                    # The old page's workspace-POST finalizer cannot unlock the
                    # restored page or suppress its one authoritative providers read.
                    js("""const orig=window.fetch.bind(window),queue=new MessageChannel();
                      queue.port1.onmessage=()=>{window.oldWorkspaceCallbackSettled=true};window.restoredReads=0;
                      window.fetch=async(p,o)=>{const r=await orig(p,o);
                        if(o?.method==='POST'&&p==='/api/settings'){
                          await new Promise(ok=>window.deliverOld=ok);const read=r.json.bind(r);
                          r.json=async()=>{try{return await read()}finally{queue.port2.postMessage(1)}};
                        } else if(p==='/api/providers'){++window.restoredReads;await new Promise(ok=>window.finishRead=ok)}
                        return r};""")
                    tab_to("workspace-name");cdp("Input.insertText",text=" renamed");tab_to("workspace-save");press("\ue007")
                    wait(lambda:js("return typeof deliverOld==='function'"))
                    js("""window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}));
                       window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}));
                       deliverOld();""")
                    wait(lambda:js("return typeof finishRead==='function' && window.oldWorkspaceCallbackSettled===true"))
                    assert js("return !document.getElementById('workspace-status').textContent && document.getElementById('workspace-inputs').disabled && document.getElementById('provider-key-controls').disabled")
                    js("finishRead()");wait(ready)
                    assert js("return restoredReads===1 && !document.getElementById('workspace-inputs').disabled && document.getElementById('workspace-name').value.includes('renamed')")
                    assert writes==[("/api/settings","default")]
                elif case=="persisted-handlers":
                    # Native DOM/keyboard plus synthetic PageTransitionEvents: this proves
                    # handler policy, not that this host's browser admitted a page to BFCache.
                    tab_to("account-key");cdp("Input.insertText",text=FIXTURE_KEY+"-draft-account");reveal_next("account-key")
                    tab_to("provider-key");cdp("Input.insertText",text=FIXTURE_KEY+"-draft-workspace");reveal_next("provider-key")
                    tab_to("provider-key-remove");press("\ue007")
                    assert js("return document.getElementById('provider-key-dialog').open")
                    js("""window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}));
                       const orig=window.fetch.bind(window);let hold=true;
                       window.fetch=async(p,o)=>{const r=await orig(p,o);
                         if(hold&&p==='/api/providers'){hold=false;await new Promise(ok=>window.finishRestore=ok)}return r;};""")
                    assert js("return !document.getElementById('provider-key-dialog').open && ['provider-key','account-key'].every(id=>!document.getElementById(id).value && document.getElementById(id+'-controls').disabled)")
                    assert concealed("account-key") and concealed("provider-key")
                    js("window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))")
                    wait(lambda:js("return typeof finishRestore==='function'"))
                    assert not ready() and not writes
                    js("finishRestore()");wait(ready)
                    assert js("return document.getElementById('key-status').textContent.includes('Workspace override')")
                    assert not writes
                else:
                    tab_to("provider-key");cdp("Input.insertText",text=FIXTURE_KEY+"-unsaved");reveal_next("provider-key")
                    tab_to("provider-key-remove");press("\ue007")
                    assert js("return document.getElementById('provider-key-dialog').open")
                    assert cdp("Network.setCookie",url=f.url,name=COOKIE,value=b,path="/",httpOnly=True).get("success",True)
                    js("document.getElementById('settings-reload').click()");wait(ready)
                    assert js("return document.getElementById('workspace-picker').value==="+json.dumps(b))
                    assert js("return !document.getElementById('provider-key-dialog').open && document.getElementById('provider-key').value===''"), "Old draft or consent survived scope change"
                    assert concealed("provider-key") and not writes
                after=f.snapshot("accepted")
                assert all(initial[k]==after[k] for k in ("pin_identity_sha256","receipt_identity_sha256","exposure_cents","actions"))
                assert not f.blocked and f.studio.worker is None
                print("Settings lifecycle "+case+": verified; fixture-only POST count "+str(len(writes)),flush=True)
            finally:cdp("Network.setExtraHTTPHeaders",headers={})
