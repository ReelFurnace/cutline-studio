"""Small, restartable single-host worker. No dispatch occurs without a durable record."""
import fcntl
import json
import logging
import shutil
import time

from . import artifact_recovery, continuity, media, saved_contract
from .db import Conflict, RETIRED_PROVIDER
from .admission import AuthorityUnavailable
from .legacy_polling import RecoveryCursor, StageDeferred
from .provider_settings import ProviderSettingsError, load_for_run
from .providers import AssetPending, ReadPending, DefiniteRejection, InvalidOutput, Live, ProviderError, TEXT_CEILING, VIDEO_CENTS_PER_SECOND, VIDEO_MODEL, VIDEO_PROVIDER, VOICE_CEILING

UNCERTAIN = "A provider may have accepted the request. This step is on hold to avoid charging twice."


def script_preferences(run):
    """Only fields supported by the English-only render flow reach the model."""
    try:
        values = json.loads(run.get("creative_context") or "{}")
    except (TypeError, ValueError):
        return {}
    if not isinstance(values, dict):
        return {}
    return {name: value[:length] for name, length in (
        ("genre", 100), ("audience", 180), ("tone", 120), ("guardrails", 350),
    ) if isinstance(value := values.get(name), str) and value.strip()}


class Engine:
    def __init__(self, store, live=None, poll_delay=5, *, allow_live=True,claim_timeout=0.1,clock=time.time):
        self.store, self.live, self.poll_delay = store, live, poll_delay
        self.allow_live=allow_live
        self.claim_timeout=claim_timeout
        self.dispatch_guard=None
        self.recovery=RecoveryCursor(store,clock=clock,poll_delay=poll_delay)
        self._tick_active=False

    def serve(self, quit_event):
        with (self.store.root / "worker.lock").open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.store.tx() as cx:
                cx.execute("UPDATE runs SET state='queued' WHERE state='running'")
            while not quit_event.is_set():
                if not self.tick():
                    quit_event.wait(0.5)

    def tick(self):
        with self.store.tx(timeout=self.claim_timeout) as cx:
            row = cx.execute("SELECT * FROM runs WHERE state='queued' AND NOT EXISTS ("
                "SELECT 1 FROM legacy_video_poll_cursor p JOIN steps s ON s.run_id=p.run_id AND s.name=p.step "
                "AND s.request_id=p.receipt WHERE p.run_id=runs.id AND s.state='accepted' AND p.next_due>? "
                "AND p.deadline>? AND p.exhausted=0) ORDER BY updated,created,rowid LIMIT 1",
                (self.recovery.now(),self.recovery.now())).fetchone()
            if not row:
                return False
            rid = row["id"]
            cx.execute("UPDATE runs SET state='running',updated=unixepoch() WHERE id=?", (rid,))
            self.store.event(cx,rid,"worker","Worker picked up this Short")
        try:
            self._tick_active=True
            self.run(dict(row))
        except StageDeferred as deferred:
            with self.store.tx() as cx:
                cx.execute("UPDATE runs SET state='queued',updated=unixepoch() WHERE id=? AND state='running'",(rid,))
            return deferred.progressed
        except AuthorityUnavailable:
            raise
        except OSError as error:
            artifact_recovery.record_failure(self.store,rid,getattr(error,"step",None))
            raise artifact_recovery.ArtifactStorageError(getattr(error,"step",None)) from None
        except (Conflict,media.MediaError,ProviderError,ProviderSettingsError) as error:
            self.store.hold(rid,str(error))
        except Exception as error:
            logging.error("Run %s failed unexpectedly (%s)",rid,type(error).__name__)
            self.store.hold(rid,"A local processing error stopped this run. Saved outputs were kept.")
        finally:
            self._tick_active=False
        return True

    def stage(self,run,directory,name,ordinal,filename,make,*,provider=None,ceiling=0,validate=None,shot=None,adapter=None,prepare_shot=None):
        try:
            return self._stage(run,directory,name,ordinal,filename,make,provider=provider,
                               ceiling=ceiling,validate=validate,shot=shot,adapter=adapter,prepare_shot=prepare_shot)
        except OSError:
            # Native transport errors are ProviderError/ReadPending. A local
            # write/read failure must not turn an accepted request into a new
            # purchase, or expose a filesystem path in the run diagnostics.
            raise artifact_recovery.ArtifactStorageError(name) from None

    def _stage(self,run,directory,name,ordinal,filename,make,*,provider=None,ceiling=0,validate=None,shot=None,adapter=None,prepare_shot=None):
        rid = run["id"]
        if provider:
            self.recovery.validate()
        slot = self.store.step(rid,name,ordinal,provider,ceiling)
        restoring = slot["reason"] == artifact_recovery.WAITING_MESSAGE
        storage_waiting = restoring or run.get("public_error") == artifact_recovery.WAITING_MESSAGE
        path = directory / filename
        state = slot["state"]
        if state == "done":
            if not path.is_file():
                raise artifact_recovery.ArtifactStorageError(name)
            with path.open("rb") as saved:
                if not saved.read(1):
                    raise artifact_recovery.ArtifactStorageError(name)
            if validate:
                try:
                    validate(path)
                except media.MediaError:
                    # This is a previously committed artifact, not a newly
                    # generated invalid provider response. Restore it locally.
                    raise artifact_recovery.ArtifactStorageError(name) from None
            if restoring:
                artifact_recovery.recovered(self.store,rid,name)
            return path
        if slot["provider"] != provider:
            raise Conflict(RETIRED_PROVIDER)
        if state == "rejected":
            raise ProviderError("Provider reported failure; the previous request must be settled before replacing it.")
        if path.is_file():
            if validate:
                validate(path)
            self.store.transition(rid,name,"done",artifact=filename)
            if restoring:
                artifact_recovery.recovered(self.store,rid,name)
            return path
        if state == "dispatching":
            self.store.transition(rid,name,"uncertain",reason=UNCERTAIN)
            raise ProviderError(UNCERTAIN)
        if state == "uncertain":
            raise ProviderError(UNCERTAIN)
        if provider and state=="ready" and run.get("recovery_only"):
            raise Conflict("Recovery stopped before a new paid step. Review the saved run before continuing generation.")
        if provider and state=="ready" and storage_waiting:
            artifact_recovery.probe_destination(directory)
        if not provider:
            try:
                def prepare(candidate):
                    make(candidate)
                    if validate:
                        validate(candidate)
                media.atomic(path,prepare)
            except media.MediaError:
                self.store.transition(rid,name,"retryable",reason="Local step did not save an output.")
                raise
        elif shot is None:
            if self.dispatch_guard:
                self.dispatch_guard(rid)
            self.store.dispatch(rid,name)
            try:
                # Store the completed artifact before marking the paid step done.
                media.atomic(path,make)
            except (DefiniteRejection,InvalidOutput) as error:
                self.store.transition(rid,name,"rejected",reason=str(error))
                raise
            except (media.MediaError,ProviderError):
                self.store.transition(rid,name,"uncertain",reason=UNCERTAIN)
                raise ProviderError(UNCERTAIN) from None
        else:
            adapter = adapter if adapter is not None else self.live
            receipt = slot["request_id"]
            local_cursor = self.recovery.ensure(rid,name,receipt) if state=="accepted" else None
            if adapter is None and not (local_cursor and local_cursor["phase"] in ("inline_pending","inline")):
                raise ProviderSettingsError("This run has no available Gemini adapter.")
            if state == "ready":
                if prepare_shot:
                    shot = prepare_shot()
                if self.dispatch_guard:
                    self.dispatch_guard(rid)
                self.store.dispatch(rid,name)
                try:
                    capture=getattr(adapter,"submit_with_observation",None)
                    if callable(capture):
                        receipt,initial=capture(shot)
                    else:
                        receipt,initial=adapter.submit(shot),None
                except DefiniteRejection as error:
                    self.store.transition(rid,name,"rejected",reason=str(error))
                    raise
                except ProviderError:
                    self.store.transition(rid,name,"uncertain",reason=UNCERTAIN)
                    raise ProviderError(UNCERTAIN) from None
                row=self.recovery.accept(rid,name,receipt,initial)
                self._restore_initial(row,adapter,directory)
                raise StageDeferred()
            row=self.recovery.ensure(rid,name,receipt)
            if self._restore_initial(row,adapter,directory):
                raise StageDeferred()
            if self.recovery.now()<row["next_due"] and self.recovery.now()<row["deadline"] and not row["exhausted"]:
                raise StageDeferred(progressed=False)
            phase=row["phase"]
            probe=lambda:artifact_recovery.probe_destination(directory)
            try:
                if phase=="poll":
                    self.recovery.before_read(row,"poll",prepare=probe if storage_waiting else None)
                    result=adapter.poll(receipt)
                    self._observe(row,adapter,result,directory)
                    raise StageDeferred()
                if phase=="file":
                    self.recovery.before_read(row,"file",prepare=probe if storage_waiting else None)
                    status=adapter.file_status(row["locator"])
                    if status=="ACTIVE":
                        self.recovery.update(row,phase="download",immediate=True)
                    elif status not in ("PROCESSING","STATE_UNSPECIFIED",None):
                        raise ProviderError("Gemini could not prepare the original accepted file. Its receipt and exposure were kept.")
                    raise StageDeferred()
                if phase=="download":
                    self.recovery.before_read(row,"download",prepare=probe)
                    make_output=lambda candidate:adapter.download_file(candidate,row["locator"])
                elif phase in ("inline_pending","inline"):
                    saved=self.recovery.inline_path(row,directory)
                    make_output=lambda candidate:shutil.copyfile(saved,candidate)
                elif phase=="adapter":
                    self.recovery.before_read(row,"download",prepare=probe)
                    result=json.loads(row["result_json"])
                    make_output=lambda candidate:adapter.download(candidate,result)
                else:
                    raise ProviderError("The accepted provider recovery phase is unsupported.")
                def download(candidate):
                    make_output(candidate)
                    if validate:
                        validate(candidate)
                try:
                    media.atomic(path,download)
                except AssetPending:
                    self.recovery.update(row,phase="poll")
                    raise StageDeferred()
                except media.MediaError:
                    if phase=="adapter":
                        self.recovery.update(row,phase="poll",immediate=True)
                    raise
            except ReadPending as pending:
                self.recovery.retry(row,pending.retry_after)
                raise StageDeferred() from None
        self.store.transition(rid,name,"done",artifact=filename)
        if validate and provider:
            validate(path)
        if provider and shot is not None:
            self.recovery.update(row,phase="done",immediate=True)
        if restoring:
            artifact_recovery.recovered(self.store,rid,name)
        if provider and self._tick_active:
            raise StageDeferred()
        return path

    def _restore_initial(self,row,adapter,directory):
        pending,initial=self.recovery.pending_initial(row)
        if not pending:
            return False
        if initial is not None:
            row=self._observe(row,adapter,initial,directory,initial=True)
        self.recovery.finish_initial(row)
        if row["phase"]=="poll":
            self.recovery.initial_delay(row)
        return True

    def _observe(self,row,adapter,result,directory,*,initial=False):
        if not isinstance(result,dict) or ("id" in result and result["id"]!=row["receipt"]):
            raise ProviderError("Gemini did not confirm the original saved interaction.")
        describe=getattr(adapter,"describe_result",None)
        value=describe(result) if callable(describe) else None
        if value and value["locator"] is not None:
            row=self.recovery.update(row,locator=value["locator"])
        status=result.get("status")
        if status in ("failed","cancelled","canceled"):
            self.store.transition(row["run_id"],row["step"],"rejected",reason="Provider reported failure for the saved request.")
            raise ProviderError("A shot failed at the provider. Saved shots and narration were kept.")
        if status in ("pending","processing","queued","running","in_progress") or (initial and status is None):
            return self.recovery.update(row,phase="poll")
        if status!="completed":
            raise ProviderError("Unrecognized provider status. Resume will check the same request.")
        if value:
            if value["inline"] is not None:
                return self.recovery.save_inline(row,directory,value["inline"])
            if row["locator"] is not None:
                return self.recovery.update(row,phase="file",immediate=True)
            raise InvalidOutput("Gemini did not return a usable media result. The original operation was retained.")
        # Explicit injected legacy adapters used by existing local fixtures.
        # Production Live uses the separate file/read/download methods above.
        return self.recovery.update(row,phase="adapter",result=result,immediate=True)

    def run(self, run):
        rid = run["id"]
        # Consult the original saved document *before* preparing any stage. A
        # historical compact receipt has no script/edit authority. Do not feed
        # it to today’s planner, renderer or generator even on startup replay.
        with self.store.tx(False) as cx:
            row = cx.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
            if not row:
                raise Conflict("The saved run is unavailable.")
            saved = dict(row)
            shape, shots = saved_contract.contract(saved["manifest"], live=saved["mode"] == "live")
            if shape == "unsupported" or (shape == "unplanned" and saved_contract.missing_paid_edit(cx,rid)):
                raise Conflict(saved_contract.UNSUPPORTED)
            if shape == "compact":
                # A saved receipt identifies what can be polled; it does not
                # grant an offline worker new permission to contact a provider.
                recovering = bool(saved["recovery_only"])
                if not self.allow_live and not recovering:
                    raise ProviderError("This workspace supports offline demos only.")
                if self.store.retired_video(cx,rid):
                    raise Conflict(RETIRED_PROVIDER)
                shot = saved_contract.compact_receipt(cx, saved, shots)
                if not shot:
                    raise Conflict(saved_contract.UNSUPPORTED)
                from .actions import original_pin
                key, models = original_pin(cx, saved, allow_legacy=self.store.allow_legacy_key)
                step = f"shot {shot['beat']}"
                receipt = cx.execute("SELECT request_id FROM steps WHERE run_id=? AND name=? AND state='accepted'",
                                     (rid, step)).fetchone()[0]
        if shape == "compact":
            original = Live(key=key, models=models)
            if not recovering and not original.enabled:
                raise ProviderError("Live generation isn't enabled for this studio.")
            cursor = self.recovery.ensure(rid,step,receipt)
            if cursor["phase"] != "poll":
                raise Conflict("Retained compact receipt already has a saved result. Restore the original edit; no replacement was purchased.")
            self.recovery.before_read(cursor,"poll")
            result = original.poll(receipt)
            if not isinstance(result,dict) or result.get("id",receipt) != receipt:
                raise Conflict("The response does not identify the original operation. Its receipt and exposure are retained.")
            # Collect status only. A compact record lacks the timings needed
            # to verify a downloaded clip, so leave the paid receipt intact.
            if result.get("status") in ("pending","processing","queued","running","in_progress"):
                raise Conflict("Original saved operation is still processing. Resume can check this same receipt.")
            raise Conflict("Original operation checked. Restore its full edit before collecting the result; no new purchase was made.")
        if not all(shutil.which(name) for name in ("ffmpeg","ffprobe")):
            raise media.MediaError("FFmpeg and FFprobe are required before any provider requests.")
        if shutil.disk_usage(self.store.root).free < 400_000_000:
            raise artifact_recovery.ArtifactStorageError()
        directory = self.store.root / rid
        directory.mkdir(mode=0o700,exist_ok=True)
        live = run["mode"] == "live"
        recovering=bool(run.get("recovery_only"))
        adapter, video_model = self.live, VIDEO_MODEL
        if live:
            if not self.allow_live and not recovering:
                raise ProviderError("This workspace supports offline demos only.")
            with self.store.tx(False) as cx:
                if self.store.retired_video(cx,rid):
                    raise Conflict(RETIRED_PROVIDER)
                needs_network=not recovering or bool(cx.execute("SELECT 1 FROM steps WHERE run_id=? AND state='accepted'",(rid,)).fetchone())
                if adapter is None and needs_network:
                    from .actions import original_pin
                    key, models = original_pin(cx, run, allow_legacy=self.store.allow_legacy_key)
                    adapter, video_model = Live(key=key, models=models), models["video"]
            if needs_network and not recovering and not adapter.enabled:
                raise ProviderError("Live generation isn't enabled for this studio.")
        if not (directory/"preflight.mp4").exists():
            def preflight(p):
                media.ff("-f","lavfi","-i","color=c=black:s=48x48:d=0.1","-c:v","libx264","-threads",1,p)
                media.probe(p)
            media.atomic(directory/"preflight.mp4",preflight)
        if live:
            preferences = script_preferences(run) if self.live is None else {}
            script = (lambda p: adapter.script(p,run["topic"],creative_context=preferences)
                      ) if preferences else (lambda p: adapter.script(p,run["topic"]))
        else:
            script = lambda p:p.write_text(json.dumps(media.FIXTURE))
        path = self.stage(run,directory,"script",0,"script.json",script,
                         provider="gemini" if live else None,ceiling=TEXT_CEILING if live else 0,validate=media.read_plan)
        beats = media.read_plan(path)
        for i,(text,_) in enumerate(beats,1):
            make = (lambda p:adapter.narrate(p,text,run["voice"],beat=i)) if live else (lambda p:media.voice_fixture(p,text))
            self.stage(run,directory,f"narration {i}",i,f"voice-{i}.wav",make,
                       provider="gemini" if live else None,ceiling=VOICE_CEILING if live else 0)
        with self.store.tx() as cx:
            pinned = cx.execute("SELECT manifest FROM runs WHERE id=?", (rid,)).fetchone()[0]
            manifest = json.loads(pinned) if pinned else media.edit_manifest(beats,directory,flexible=live)
            if not pinned or (live and not all("model" in shot for shot in manifest)
                              and not cx.execute("SELECT 1 FROM steps WHERE run_id=? AND name GLOB 'shot *'",(rid,)).fetchone()):
                guide = (live and not pinned and continuity.pilot_allowed(rid)
                         and all(prompt.startswith("Subject: ") for _, prompt in beats))
                for shot in manifest:
                    if live:
                        shot["seconds"] = max(3,shot["seconds"])
                        shot["model"] = video_model
                    shot["ceiling"] = shot["seconds"]*VIDEO_CENTS_PER_SECOND if live else 0
                    if guide and shot["beat"] > 1:
                        shot["reference_mode"] = "omni-reference-v1"
                        shot["ceiling"] += 2 * continuity.REFERENCE_CENTS
                if live:
                    try:
                        self.store.check_budget(cx,rid,run["cap"],sum(s["ceiling"] for s in manifest))
                    except Conflict as error:
                        raise Conflict(str(error)+" No video shots were purchased.") from None
                cx.execute("UPDATE runs SET manifest=? WHERE id=?", (json.dumps(manifest),rid))
                self.store.event(cx,rid,"edit","Narration paced locally; timeline and shot costs pinned"
                                 if any("pace" in s for s in manifest) else "Narration measured; timeline pinned")
        for shot in manifest:
            index = shot["beat"]
            if shot.get("reference_mode") and shot["reference_mode"] != "omni-reference-v1":
                raise media.MediaError("The saved visual reference format is not supported by this worker.")
            prepare_shot = (lambda: continuity.prepare(self.store,rid,directory,shot,manifest)
                            ) if live and shot.get("reference_mode") else None
            self.stage(run,directory,f"shot {index}",10+index,f"shot-{index}.mp4",lambda p:media.fixture_clip(p,shot),
                       provider=VIDEO_PROVIDER if live else None,ceiling=shot.get("ceiling",shot["seconds"]*VIDEO_CENTS_PER_SECOND if live else 0),
                       validate=lambda p:media.checked_clip(p,shot),shot=shot if live else None,adapter=adapter,prepare_shot=prepare_shot)
        self.stage(run,directory,"export",20,"video.mp4",lambda p:media.render(p,directory,manifest),
                   validate=lambda p:media.verify(p,manifest))
        def captions(p):
            frames = 0
            lines = ["WEBVTT",""]
            for s in manifest:
                start = frames
                frames += s["frames"]
                words = s["text"].replace("&","&amp;").replace("<","&lt;").replace(">","&gt;")
                lines.extend([f"{stamp(start)} --> {stamp(frames)}",words,""])
            p.write_text("\n".join(lines),encoding="utf-8")
        self.stage(run,directory,"captions",21,"captions.vtt",captions)
        if run.get("public_error")==artifact_recovery.WAITING_MESSAGE:
            # Unscoped folder/preflight/timing IO faults remain conservative
            # until this run has actually verified and published its outputs.
            artifact_recovery.recovered(self.store,rid)
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET state='review',public_error=NULL,updated=unixepoch() WHERE id=?", (rid,))
            self.store.event(cx,rid,"review","Verified export ready to review")


def stamp(frames):
    ms = frames * 1000 // media.FPS
    seconds, ms = divmod(ms,1000)
    minutes, seconds = divmod(seconds,60)
    return f"00:{minutes:02}:{seconds:02}.{ms:03}"

