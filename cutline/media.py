import json
import math
import os
from pathlib import Path
import subprocess
import shutil
import tempfile
import wave

FPS = 30
MIN_FRAMES, MAX_FRAMES = 24 * FPS, 36 * FPS
WIDTH, HEIGHT = 720, 1280
MAX_VISUAL_PROMPT_CHARS = 1500
MIN_NARRATION_CHARS, MAX_NARRATION_CHARS = 45, 185
FIXTURE = [
    ["Light from the Sun takes about eight minutes to reach Earth, traveling almost one hundred and fifty million kilometers.", "A cinematic orbital shot following a ray of light away from the surface of the Sun."],
    ["Every sunrise shows you the Sun as it was eight minutes before its light arrived at your horizon.", "A serene timelapse of sunrise spreading over the curved horizon of Earth."],
    ["The farther you look into space, the farther you look back in time, because every photon had to travel to reach you.", "A smooth forward flight through distant stars, nebulae, and galaxies."],
    ["The night sky is more than a map of places. It is a record of different moments arriving together.", "A slow camera move across a dark mountain landscape beneath the Milky Way."],
]


class MediaError(Exception):
    pass


def tool(name, *args, cwd=None):
    try:
        return subprocess.run([name,*map(str,args)], check=True, timeout=150,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd).stdout
    except (subprocess.SubprocessError, OSError):
        raise MediaError(f"{name} could not process this artifact. Check the media runtime.") from None


def ff(*args):
    return tool("ffmpeg","-nostdin","-hide_banner","-loglevel","error","-y",*args)


def probe(path):
    try:
        return json.loads(tool("ffprobe","-v","error","-show_streams","-show_format","-of","json",path))
    except ValueError:
        raise MediaError("The media inspection result was invalid.") from None


def atomic(dest, make):
    dest = Path(dest)
    with tempfile.TemporaryDirectory(dir=dest.parent) as work:
        candidate = Path(work) / dest.name
        make(candidate)
        with candidate.open("rb") as f:
            if not candidate.stat().st_size:
                raise MediaError("A generated artifact was empty.")
            os.fsync(f.fileno())
        os.replace(candidate,dest)
        fd = os.open(dest.parent,os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return dest


def wav_pcm(path, audio):
    if len(audio) < 48_000 or len(audio) % 2 or len(audio) > 72 * 48_000:
        raise MediaError("Narration returned an invalid PCM length.")
    with wave.open(str(path),"wb") as w:
        w.setparams((1,2,24000,0,"NONE","not compressed"))
        w.writeframes(audio)


def voice_fixture(path, text):
    notes = path.with_suffix(".txt")
    notes.write_text(text)
    safe_path = str(notes)
    if any(x in safe_path for x in "'\\:"):
        raise MediaError("Fixture workspace path is not supported.")
    ff("-f","lavfi","-i",f"flite=textfile={safe_path}:voice=slt",
       "-af","atempo=0.82","-ar",24000,"-ac",1,path)


def read_plan(path, *, expected_beats=4):
    try:
        return validate_plan(json.loads(path.read_text(encoding="utf-8")), expected_beats=expected_beats)
    except (OSError, UnicodeError, ValueError):
        raise MediaError("The saved script is missing or unreadable. Restore the original artifact; do not repurchase it.") from None


def validate_plan(data, *, expected_beats=4):
    if not isinstance(data,list) or len(data) != expected_beats:
        raise MediaError(f"The script must contain {expected_beats} narration beats.")
    for beat in data:
        if (not isinstance(beat,list) or len(beat)!=2 or
            not all(isinstance(x,str) and x.strip() and not any(ord(c)<32 for c in x) for x in beat)
            or not MIN_NARRATION_CHARS<=len(beat[0])<=MAX_NARRATION_CHARS or len(beat[1])>MAX_VISUAL_PROMPT_CHARS):
            raise MediaError("A narration or visual beat did not match the script contract.")
    return data


def wave_frames(path):
    try:
        with wave.open(str(path),"rb") as audio:
            if (audio.getframerate(),audio.getsampwidth(),audio.getnchannels())!=(24000,2,1):
                raise MediaError("Narration has an unexpected audio format.")
            return math.ceil(audio.getnframes()/800)
    except (OSError,EOFError,wave.Error):
        raise MediaError("A saved narration artifact is missing or unreadable.") from None


def edit_manifest(beats, directory, *, flexible=False, duration=None):
    source = [wave_frames(directory / f"voice-{i}.wav") for i in range(1,len(beats)+1)]
    if any(not 2*FPS<=frames<=14*FPS for frames in source):
        raise MediaError("A narration beat is outside the supported timing window. No video was purchased.")
    if duration:
        from .duration import measured_shot_seconds
        try:
            seconds = measured_shot_seconds(duration, source, fps=FPS)
        except ValueError as error:
            raise MediaError(str(error)) from None
        return [{"beat":i,"text":text,"prompt":prompt,"frames":frames,"seconds":secs}
                for i,((text,prompt),frames,secs) in enumerate(zip(beats,source,seconds),1)]
    total = sum(source)/FPS
    pace = 1.0
    minimum, maximum = (22*FPS,40*FPS) if flexible else (MIN_FRAMES,MAX_FRAMES)
    if flexible and not MIN_FRAMES<=sum(source)<=MAX_FRAMES:
        pace = min(1.12,total/35.8) if total>36 else max(.90,total/24.2)
    if not minimum/FPS-.1<=total/pace<=maximum/FPS+.1:
        raise MediaError("Narration cannot fit the Short within safe pacing limits. No video was purchased.")
    result = []
    for i,(text,prompt) in enumerate(beats,1):
        original = directory / f"voice-{i}.wav"
        frames = source[i-1]
        if pace!=1.0:
            adjusted = directory / f"voice-{i}-paced.wav"
            atomic(adjusted,lambda out:ff("-i",original,"-af",f"atempo={pace:.7f}",
                                            "-ar",24000,"-ac",1,"-c:a","pcm_s16le",out))
            frames = wave_frames(adjusted)
        if not 2*FPS <= frames <= (15*FPS if flexible else 14*FPS):
            raise MediaError(f"Narration beat {i} cannot fit a full-motion shot. No video was purchased.")
        result.append({"beat":i,"text":text,"prompt":prompt,"frames":frames,
                       "seconds":math.ceil(frames/FPS)})
        if pace!=1.0:
            result[-1]["pace"] = pace
    if not minimum<=sum(s["frames"] for s in result)<=maximum:
        raise MediaError("Narration cannot fit the Short within safe pacing limits. No video was purchased.")
    return result


def fixture_clip(path, shot):
    h = ["0x081920","0x291a11","0x14192f","0x252445"][shot["beat"]-1]
    ff("-f","lavfi","-i",f"color=c={h}:s=360x640:r={FPS}:d={shot['seconds']}",
       "-vf","geq=lum='lum(X,Y)+30*sin((X+Y)/75+T*3)':cb='cb(X,Y)':cr='cr(X,Y)',format=yuv420p",
       "-c:v","libx264","-threads",2,"-preset","ultrafast",path)


def checked_clip(path, shot):
    meta = probe(path)
    video = next((s for s in meta["streams"] if s["codec_type"]=="video" and not s.get("disposition",{}).get("attached_pic")),None)
    if not video or video.get("width",0)<240 or video.get("height",0)<320:
        raise MediaError("The provider result isn't a usable video.")
    try:
        duration = float(video.get("duration") or meta["format"]["duration"])
    except (ValueError,KeyError):
        raise MediaError("The clip did not have a usable duration.") from None
    if not math.isfinite(duration) or duration + 0.07 < shot["frames"]/FPS or duration > 20:
        raise MediaError("The saved clip does not cover its narration beat.")


def edit_video_filter():
    return (f"fps={FPS},scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={WIDTH}:{HEIGHT},setsar=1,format=yuv420p,tpad=stop_mode=clone:stop_duration=0.08")


def continuity_frame(path, source, shot, frame):
    if not 0 <= frame < shot["frames"]:
        raise MediaError("The continuity frame is outside the saved edit.")
    checked_clip(source, shot)
    ff("-filter_threads",2,"-i",source,"-map","0:v:0","-an","-vf",
       edit_video_filter()+f",select=eq(n\\,{frame}),scale=360:640",
       "-frames:v",1,"-q:v",3,"-threads",1,path)


def render(path, directory, shots):
    clips = []
    with tempfile.TemporaryDirectory(dir=path.parent) as work:
        work = Path(work)
        timeline = work / "narration.wav"
        with wave.open(str(timeline),"wb") as master:
            master.setparams((1,2,24000,0,"NONE","not compressed"))
            for shot in shots:
                i, n = shot["beat"], shot["frames"]
                source = directory / f"shot-{i}.mp4"
                checked_clip(source,shot)
                part = work / f"{i}.mp4"
                ff("-filter_threads",2,"-i",source,"-map","0:v:0","-an","-vf",
                   edit_video_filter(),
                   "-frames:v",n,"-c:v","libx264","-threads",2,"-preset","veryfast","-crf",21,part)
                video = next(s for s in probe(part)["streams"] if s["codec_type"]=="video")
                if int(video["nb_frames"])!=n:
                    raise MediaError("A rendered shot did not contain the expected number of frames.")
                audio_name = f"voice-{i}-paced.wav" if "pace" in shot else f"voice-{i}.wav"
                if wave_frames(directory / audio_name)!=n:
                    raise MediaError("Saved narration no longer matches the pinned edit.")
                with wave.open(str(directory / audio_name),"rb") as speech:
                    if (speech.getframerate(),speech.getsampwidth(),speech.getnchannels())!=(24000,2,1):
                        raise MediaError("The saved narration has an unexpected format.")
                    data = speech.readframes(speech.getnframes())
                if len(data)>n*1600 or len(data)<(n-1)*1600:
                    raise MediaError("Saved narration no longer matches the pinned edit.")
                master.writeframesraw(data.ljust(n*1600,b"\0"))
                clips.append(f"file {part.name}")
        listing = work / "concat.txt"
        listing.write_text("\n".join(clips)+"\n")
        ff("-f","concat","-safe",1,"-i",listing,"-i",timeline,"-map","0:v:0","-map","1:a:0",
           "-c:v","copy","-c:a","aac","-ar",48000,"-ac",1,"-movflags","+faststart",path)
    verify(path,shots)


def captioned_export(directory):
    """Produce a separate local export. The clean MP4 and caption track stay intact."""
    source = directory / "video.mp4"
    track = directory / "captions.vtt"
    dest = directory / "video-captioned-v1.mp4"
    if not source.is_file() or not track.is_file():
        raise MediaError("The saved export or caption track is missing.")
    if dest.is_file():
        return dest
    if shutil.disk_usage(directory).free < 400_000_000:
        raise MediaError("Free at least 400 MB of storage before exporting captions.")

    def burn(candidate):
        with tempfile.TemporaryDirectory(dir=directory) as work:
            shutil.copyfile(track, Path(work) / "captions.vtt")
            tool("ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                 "-filter_threads", 1, "-i", source.resolve(), "-map", "0:v:0", "-map", "0:a:0",
                 "-vf", "subtitles=captions.vtt:force_style='FontName=DejaVu Sans,Fontsize=19,Alignment=2,MarginV=40,MarginL=24,MarginR=24,Outline=2,Shadow=0'",
                 "-c:v", "libx264", "-threads", 2, "-preset", "veryfast", "-crf", 21,
                 "-c:a", "copy", "-movflags", "+faststart", candidate.resolve(), cwd=work)
        # Use the same stream, duration and decodability checks as the clean export.
        original = probe(source)
        frames = next((v.get("nb_frames","") for v in original.get("streams",[])
                       if v.get("codec_type")=="video"), "")
        if not str(frames).isdigit() or int(frames)<=0:
            raise MediaError("The saved video is missing its frame count.")
        verify(candidate, [{"frames":int(frames)}])
    return atomic(dest, burn)


def verify(path, shots):
    info = probe(path)
    video = [s for s in info["streams"] if s["codec_type"]=="video"]
    audio = [s for s in info["streams"] if s["codec_type"]=="audio"]
    expected = sum(s["frames"] for s in shots)/FPS
    if (len(video)!=1 or len(audio)!=1 or (video[0]["width"],video[0]["height"])!=(WIDTH,HEIGHT)
        or int(video[0].get("nb_frames",0))!=sum(s["frames"] for s in shots)
        or any(abs(float(s.get("duration",0))-expected)>0.12 for s in (video[0],audio[0]))):
        raise MediaError("The exported video did not pass duration and stream checks.")
    ff("-xerror","-threads",2,"-i",path,"-map","0:v:0","-map","0:a:0","-f","null","-")

