"""Exercise the homepage toggle's markup and JS using an isolated DOM double."""
from html.parser import HTMLParser
import json
from pathlib import Path
import shutil
import subprocess
import unittest


class ToggleTags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.buttons = []

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "button" and attrs.get("id") == "mascot-toggle":
            self.buttons.append(attrs)


class MascotToggle(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_stable_name_preserves_state_tooltip_and_saved_preference(self):
        web = Path(__file__).resolve().parents[1] / "web"
        tags = ToggleTags()
        tags.feed((web / "home.html").read_text(encoding="utf-8"))
        self.assertEqual(len(tags.buttons), 1)
        button = tags.buttons[0]
        self.assertEqual(button.get("aria-label"), "Mascot")
        self.assertEqual(button.get("type"), "button")
        self.assertEqual(button.get("aria-controls"), "furnace-mascot")
        source = (web / "home.js").read_text(encoding="utf-8")
        start = 'const stage = document.querySelector("[data-furnace-stage]");'
        end = 'const header=document.querySelector(".topbar");'
        self.assertEqual(source.count(start), 1)
        self.assertEqual(source.count(end), 1)
        self.assertLess(source.index(start), source.index(end))
        block = source[source.index(start):source.index(end)]
        result = subprocess.run(
            ["node", "-e", NODE_TEST],
            input=json.dumps({"attributes": button, "source": block}),
            text=True, capture_output=True, timeout=10, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "mascot toggle: 3 scenarios passed")


NODE_TEST = r"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
const input = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const key = "reelfurnace.home-mascot-hidden";
function scenario(initial, denied) {
  const storage = new Map(initial === undefined ? [] : [[key, initial]]);
  let mounts = 0, cleanups = 0;
  function page() {
    const stage = {
      dataset: {}, attributes: {},
      setAttribute(name, value) { this.attributes[name] = value; },
      removeAttribute(name) { delete this.attributes[name]; },
    };
    const mascot = {};
    const toggle = {
      attributes: {...input.attributes},
      setAttribute(name, value) { this.attributes[name] = value; },
      addEventListener(name, listener) { assert.equal(name, "click"); this.click = listener; },
    };
    const context = {
      document: {querySelector(selector) {
        return {"[data-furnace-stage]": stage, "[data-furnace-mascot]": mascot, "#mascot-toggle": toggle}[selector];
      }},
      localStorage: {
        getItem(name) { assert.equal(name, key); if (denied) throw Error("storage denied"); return storage.get(name) ?? null; },
        setItem(name, value) { assert.equal(name, key); if (denied) throw Error("storage denied"); storage.set(name, value); },
      },
      mountFurnaceMascot(actualStage, actualMascot) {
        assert.equal(actualStage, stage); assert.equal(actualMascot, mascot);
        mounts++; return () => { cleanups++; };
      },
    };
    vm.runInNewContext(input.source, context, {timeout: 1000});
    return {stage, toggle};
  }
  function state(page, visible) {
    assert.equal(page.toggle.attributes["aria-label"], "Mascot");
    assert.equal(page.toggle.attributes["aria-pressed"], String(visible));
    assert.equal(page.toggle.title, visible ? "Hide furnace mascot" : "Show furnace mascot");
    assert.equal(page.stage.dataset.powered, String(visible));
    assert.equal(page.stage.inert, !visible);
    assert.equal(page.stage.attributes["aria-hidden"], visible ? undefined : "true");
  }
  const initiallyVisible = denied || initial !== "true";
  const first = page();
  state(first, initiallyVisible);
  assert.equal(mounts, Number(initiallyVisible));
  assert.equal(cleanups, 0);
  first.toggle.click();
  state(first, !initiallyVisible);
  assert.equal(mounts, 1);
  assert.equal(cleanups, Number(initiallyVisible));
  if (!denied) assert.equal(storage.get(key), String(initiallyVisible));
  const reloaded = page();
  state(reloaded, denied ? true : !initiallyVisible);
  reloaded.toggle.click();
  state(reloaded, denied ? false : initiallyVisible);
}
scenario(undefined, false);
scenario("true", false);
scenario(undefined, true);
console.log("mascot toggle: 3 scenarios passed");
"""
