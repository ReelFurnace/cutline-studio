"""Use the real authenticated export endpoint and real FFmpeg without AI."""
import base64
from io import BytesIO
import json
import shutil
from tempfile import TemporaryDirectory
import unittest

from cutline import media
from cutline.db import Store
from cutline.server import Studio


@unittest.skipUnless(shutil.which("ffmpeg"),"requires FFmpeg")
class CaptionExport(unittest.TestCase):
    def test_opt_in_burn_preserves_plain_export_and_spend(self):
        with TemporaryDirectory() as root:
            store=Store(root)
            rid=store.create("A synthetic caption check","Kore","fixture",0)
            work=store.root/rid
            work.mkdir()
            source=work/"video.mp4"
            media.ff("-f","lavfi","-i","color=black:s=720x1280:r=30:d=2",
                     "-f","lavfi","-i","sine=frequency=880:sample_rate=48000:d=2",
                     "-c:v","libx264","-threads",2,"-c:a","aac",source)
            (work/"captions.vtt").write_text("WEBVTT\n\n00:00:00.300 --> 00:00:01.500\nVisible captions\n")
            plain=source.read_bytes()
            studio=Studio(store,"test-only")
            base=f"/api/runs/{rid}"
            def hit(path,method="GET",login=True,**headers):
                auth="Basic "+base64.b64encode(b"owner:test-only").decode() if login else ""
                env={"PATH_INFO":path,"REQUEST_METHOD":method,"HTTP_AUTHORIZATION":auth,
                     "HTTP_X_CUTLINE_INTENT":"studio","CONTENT_TYPE":"application/json",
                     "CONTENT_LENGTH":"2","wsgi.input":BytesIO(b"{}"),**headers}
                result=[]
                body=b"".join(studio(env,lambda state,_:result.append(state)))
                return result[0][:3],body
            self.assertEqual(hit(base+"/video-captioned","POST",False)[0],"401")
            self.assertEqual(hit(base+"/video-captioned","POST")[0],"404")
            with store.tx() as cx:
                cx.execute("UPDATE runs SET state='review' WHERE id=?",(rid,))
            self.assertEqual(hit(base+"/video-captioned")[0],"404")
            self.assertEqual(hit(base+"/video"),("200",plain))
            status,body=hit(base+"/video-captioned","POST")
            self.assertEqual(status,"200")
            self.assertEqual(json.loads(body)["url"],base+"/video-captioned")
            self.assertEqual(hit(base+"/video-captioned",login=False)[0],"401")
            self.assertEqual(hit(base+"/video-captioned",HTTP_RANGE="bytes=0-9")[0],"206")
            converted=work/"video-captioned-v1.mp4"
            def white_pixels(path,when):
                raw=media.tool("ffmpeg","-v","error","-ss",when,"-i",path,"-frames:v",1,
                               "-pix_fmt","gray","-threads",1,"-f","rawvideo","-")
                return sum(x>180 for x in raw)
            self.assertEqual(white_pixels(source,"0.7"),0)
            self.assertEqual(white_pixels(converted,"0.0"),0)
            self.assertGreater(white_pixels(converted,"0.7"),150)
            self.assertEqual(white_pixels(converted,"1.8"),0)
            created=converted.stat().st_mtime_ns
            self.assertEqual(hit(base+"/video-captioned","POST")[0],"200")
            self.assertEqual(converted.stat().st_mtime_ns,created)
            self.assertEqual(hit(base+"/video"),("200",plain))
            self.assertEqual(store.view(rid)["exposure"],0)
