import io
import json
from http.client import IncompleteRead
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from cutline import media, providers
from cutline.db import Conflict, Store
from cutline.engine import Engine


class ProviderContracts(unittest.TestCase):
    def test_http_400_is_distinct_from_timeout_and_does_not_echo_body(self):
        err=HTTPError("https://example.invalid",400,"sensitive header",{},io.BytesIO(b"sensitive provider body"))
        with patch("cutline.providers.build_opener") as opener:
            opener.return_value.open.side_effect=err
            with self.assertRaisesRegex(providers.DefiniteRejection,"HTTP 400") as ctx:
                providers.body("https://example.invalid",{"prompt":"test"})
            self.assertNotIn("sensitive",str(ctx.exception))
            opener.return_value.open.side_effect=IncompleteRead(b"private incomplete response")
            with self.assertRaises(providers.ProviderError) as ctx:
                providers.body("https://example.invalid",{"prompt":"test"})
            self.assertNotIsInstance(ctx.exception,providers.DefiniteRejection)
            self.assertNotIn("private",str(ctx.exception))

    def test_gemini_structured_response_is_converted_to_render_contract(self):
        text=json.dumps({"beats":[{"narration":n,"visual":v} for n,v in media.FIXTURE]})
        response={"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":"ignored thought","thought":True},{"text":text}]}}]}
        with TemporaryDirectory() as d, patch("cutline.providers.json_body",return_value=response) as call:
            p=Path(d)/"script.json"
            providers.Live().script(p,"test brief")
            self.assertEqual(media.read_plan(p),media.FIXTURE)
            config=call.call_args.args[1]["generationConfig"]
            self.assertEqual(config["responseJsonSchema"]["properties"]["beats"]["minItems"],4)

    def test_truncated_gemini_output_reports_provider_finish_reason(self):
        response={"candidates":[{"finishReason":"MAX_TOKENS","content":{"parts":[{"text":"partial private output"}]}}]}
        with TemporaryDirectory() as d, patch("cutline.providers.json_body",return_value=response):
            p=Path(d)/"script.json"
            with self.assertRaisesRegex(providers.InvalidOutput,"MAX_TOKENS"):
                providers.Live().script(p,"test brief")
            self.assertFalse(p.exists())

    def test_gemini_definite_response_retains_exposure_and_cannot_auto_retry(self):
        for error in (providers.DefiniteRejection("HTTP 429: provider quota or rate limit was reached."),
                      providers.InvalidOutput("Gemini did not complete generation (MAX_TOKENS).")):
            with self.subTest(error=error), TemporaryDirectory() as d:
                store=Store(d)
                rid=store.create("Why tides change","Kore","live",550)
                path=store.root/rid
                path.mkdir()
                with store.tx() as cx:
                    cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
                def failed(_):
                    raise error
                with self.assertRaises(type(error)):
                    Engine(store).stage({"id":rid},path,"script",0,"script.json",failed,provider="gemini",ceiling=10)
                store.hold(rid,str(error))
                view=store.view(rid)
                self.assertEqual(view["steps"][0]["state"],"rejected")
                self.assertEqual(view["exposure"],10)
                self.assertEqual(view["public_error"],str(error))
                with self.assertRaises(Conflict):
                    store.resume(rid)
                with self.assertRaises(Conflict):
                    store.replace_rejected(rid,10)


if __name__=="__main__":
    unittest.main()
