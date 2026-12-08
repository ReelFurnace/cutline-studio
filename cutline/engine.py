"""Small, restartable single-host worker. No dispatch occurs without a durable record."""
import fcntl
import json
import logging
import shutil
import time

from . import continuity, media
from .db import Conflict, RETIRED_PROVIDER
from .provider_settings import ProviderSettingsError, load_for_run
from .providers import AssetPending, DefiniteRejection, InvalidOutput, Live, ProviderError, TEXT_CEILING, VIDEO_CENTS_PER_SECOND, VIDEO_MODEL, VIDEO_PROVIDER, VOICE_CEILING

MAX_POLL_SECONDS = 10 * 60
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
    def __init__(self, store, live=None, poll_delay=5, *, allow_live=True):
        self.store, self.live, self.poll_delay = store, live, poll_delay
        self.allow_live=allow_live

    def serve(self, quit_event):
        with (self.store.root / "worker.lock").open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.store.tx() as cx:
                cx.execute("UPDATE runs SET state='queued' WHERE state='running'")
            while not quit_event.is_set():
                if not self.tick():
                    quit_event.wait(0.5)

    def tick(self):
        with self.store.tx() as cx:
            row = cx.execute("SELECT * FROM runs WHERE state='queued' ORDER BY created,rowid LIMIT 1").fetchone()
            if not row:
                return False
            rid = row["id"]
            cx.execute("UPDATE runs SET state='running',duration_claim=duration_claim+1,updated=unixepoch() WHERE id=?", (rid,))
            self.store.event(cx,rid,"worker","Worker picked up this Short")
        try:
            self.run(dict(row))
        except (Conflict,media.MediaError,ProviderError,ProviderSettingsError) as error:
            self.store.hold(rid,str(error))
        except Exception as error:
            logging.error("Run %s failed unexpectedly (%s)",rid,type(error).__name__)
            self.store.hold(rid,"A local processing error stopped this run. Saved outputs were kept.")
        return True

    def stage(self,run,directory,name,ordinal,filename,make,*,provider=None,ceiling=0,validate=None,shot=None,adapter=None,prepare_shot=None):
        rid = run["id"]
        slot = self.store.step(rid,name,ordinal,provider,ceiling)
        path = directory / filename
        state = slot["state"]
        if state == "done":
            if not path.is_file():
                raise media.MediaError(f"The saved output for {name} is unavailable. Restore it from backup; this step won't repurchase it.")
            if validate:
                validate(path)
            return path
        if slot["provider"] != provider:
            raise Conflict(RETIRED_PROVIDER)
        if state == "rejected":
            raise ProviderError("Provider reported failure; the previous request must be settled before replacing it.")
        if path.is_file():
            if validate:
                validate(path)
            self.store.transition(rid,name,"done",artifact=filename)
            return path
        if state == "dispatching":
            self.store.transition(rid,name,"uncertain",reason=UNCERTAIN)
            raise ProviderError(UNCERTAIN)
        if state == "uncertain":
            raise ProviderError(UNCERTAIN)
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
            if adapter is None:
                raise ProviderSettingsError("This run has no available Gemini adapter.")
            receipt = slot["request_id"]
            if state == "ready":
                if prepare_shot:
                    shot = prepare_shot()
                self.store.dispatch(rid,name)
                try:
                    receipt = adapter.submit(shot)
                except DefiniteRejection as error:
                    self.store.transition(rid,name,"rejected",reason=str(error))
                    raise
                except ProviderError:
                    self.store.transition(rid,name,"uncertain",reason=UNCERTAIN)
                    raise ProviderError(UNCERTAIN) from None
                self.store.transition(rid,name,"accepted",receipt=receipt)
            until = time.monotonic()+MAX_POLL_SECONDS
            while True:
                result = adapter.poll(receipt)
                status = result.get("status")
                if status == "completed":
                    def download(candidate):
                        adapter.download(candidate,result)
                        if validate:
                            validate(candidate)
                    try:
                        media.atomic(path,download)
                    except AssetPending:
                        if time.monotonic()>=until:
                            raise ProviderError("Gemini is still preparing the accepted video. Resume will check the same interaction.") from None
                        time.sleep(self.poll_delay)
                        continue
                    break
                if status in ("failed","cancelled","canceled"):
                    self.store.transition(rid,name,"rejected",reason="Provider reported failure for the saved request.")
                    raise ProviderError("A shot failed at the provider. Saved shots and narration were kept.")
                if status not in ("pending","processing","queued","running","in_progress"):
                    raise ProviderError("Unrecognized provider status. Resume will check the same request.")
                if time.monotonic()>=until:
                    raise ProviderError("The provider is still processing. Resume will check the same request.")
                time.sleep(self.poll_delay)
        self.store.transition(rid,name,"done",artifact=filename)
        if validate and provider:
            validate(path)
        return path

    def run(self, run):
        rid = run["id"]
        if not all(shutil.which(name) for name in ("ffmpeg","ffprobe")):
            raise media.MediaError("FFmpeg and FFprobe are required before any provider requests.")
        if shutil.disk_usage(self.store.root).free < 400_000_000:
            raise media.MediaError("Free at least 400 MB of workspace storage before resuming.")
        directory = self.store.root / rid
        directory.mkdir(mode=0o700,exist_ok=True)
        live = run["mode"] == "live"
        from .duration import load_plan
        try:
            duration = load_plan(run["duration_plan"]) if run.get("duration_plan") else None
        except ValueError as error:
            raise media.MediaError(str(error)) from None
        if duration and not live:
            raise media.MediaError("A saved minimum-duration plan requires the live video pipeline.")
        beats_expected = duration.beats if duration else 4
        read_plan = lambda path: media.read_plan(path, expected_beats=beats_expected)
        adapter, video_model = self.live, VIDEO_MODEL
        if live:
            if not self.allow_live:
                raise ProviderError("This workspace supports offline demos only.")
            with self.store.tx(False) as cx:
                if self.store.retired_video(cx,rid):
                    raise Conflict(RETIRED_PROVIDER)
                if adapter is None:
                    key, models = load_for_run(cx, run, allow_legacy=self.store.allow_legacy_key)
                    adapter, video_model = Live(key=key, models=models), models["video"]
            if not adapter.enabled:
                raise ProviderError("Live generation isn't enabled for this studio.")
        if not (directory/"preflight.mp4").exists():
            def preflight(p):
                media.ff("-f","lavfi","-i","color=c=black:s=48x48:d=0.1","-c:v","libx264","-threads",1,p)
                media.probe(p)
            media.atomic(directory/"preflight.mp4",preflight)
        if live:
            preferences = script_preferences(run) if self.live is None else {}
            kwargs = {"creative_context":preferences} if preferences else {}
            if duration:
                kwargs["duration"] = duration
            script = lambda p: adapter.script(p,run["topic"],**kwargs)
        else:
            script = lambda p:p.write_text(json.dumps(media.FIXTURE))
        path = self.stage(run,directory,"script",0,"script.json",script,
                         provider="gemini" if live else None,ceiling=TEXT_CEILING if live else 0,validate=read_plan)
        beats = read_plan(path)
        for i,(text,_) in enumerate(beats,1):
            direction = (1 if i==1 else 4 if i==len(beats) else 2 if i<=len(beats)//2 else 3) if duration else i
            make = (lambda p:adapter.narrate(p,text,run["voice"],beat=direction)) if live else (lambda p:media.voice_fixture(p,text))
            self.stage(run,directory,f"narration {i}",i,f"voice-{i}.wav",make,
                       provider="gemini" if live else None,ceiling=VOICE_CEILING if live else 0)
        with self.store.tx() as cx:
            pinned = cx.execute("SELECT manifest FROM runs WHERE id=?", (rid,)).fetchone()[0]
            manifest = json.loads(pinned) if pinned else media.edit_manifest(beats,directory,flexible=live,duration=duration)
            if duration and (len(manifest) != duration.beats or sum(shot["frames"] for shot in manifest) < duration.minimum_seconds * media.FPS):
                raise media.MediaError("The saved edit is shorter than the requested minimum; no additional video was purchased.")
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
        shot_base = max(10,len(beats)) if duration else 10
        export_ordinal = shot_base+len(beats)+1 if duration else 20
        for shot in manifest:
            index = shot["beat"]
            if shot.get("reference_mode") and shot["reference_mode"] != "omni-reference-v1":
                raise media.MediaError("The saved visual reference format is not supported by this worker.")
            prepare_shot = (lambda: continuity.prepare(self.store,rid,directory,shot,manifest)
                            ) if live and shot.get("reference_mode") else None
            self.stage(run,directory,f"shot {index}",shot_base+index,f"shot-{index}.mp4",lambda p:media.fixture_clip(p,shot),
                       provider=VIDEO_PROVIDER if live else None,ceiling=shot.get("ceiling",shot["seconds"]*VIDEO_CENTS_PER_SECOND if live else 0),
                       validate=lambda p:media.checked_clip(p,shot),shot=shot if live else None,adapter=adapter,prepare_shot=prepare_shot)
        self.stage(run,directory,"export",export_ordinal,"video.mp4",lambda p:media.render(p,directory,manifest),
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
        self.stage(run,directory,"captions",export_ordinal+1,"captions.vtt",captions)
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET state='review',public_error=NULL,updated=unixepoch() WHERE id=?", (rid,))
            self.store.event(cx,rid,"review","Verified export ready to review")


def stamp(frames):
    ms = frames * 1000 // media.FPS
    seconds, ms = divmod(ms,1000)
    minutes, seconds = divmod(seconds,60)
    return f"00:{minutes:02}:{seconds:02}.{ms:03}"

