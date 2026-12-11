# #66: optional Orca recorder, not an accessibility verdict

For an authorized development PR on a disposable GitHub ubuntu-24.04 job only. No deployed app, no personal display, no published service, no product changes. Not a test pass until it actually runs and a reviewer hears the reason and recovery path in its exact-head clips.

1. Prepare the GitHub image before checking out any project code. From signed Ubuntu repositories verify/install orca (Noble 46.1), speech-dispatcher, speech-dispatcher-espeak-ng, espeak-ng, pulseaudio, pulseaudio-utils, xvfb, xauth, x11-utils, xdotool, dbus-x11, at-spi2-core, openbox, python3-cryptography; use the runner’s preinstalled Google Chrome and matching ChromeDriver. Record versions & runner image. No tooling installation or shared desktop session on a personal computer.
2. For the actual execution, only trusted job scaffolding may set up private mount/PID/IPC/network namespaces. Do not use a privileged action from the PR, Docker privileged mode, an inherited browser, or the host DISPLAY/PulseAudio/DBus. Use contents:read, persist-credentials:false, checkout the exact PR head. Arrange an output path outside /tmp, owned by the runner. Example scoped trusted job step, before any project Python runs:

```bash
set -eu
test "$(git rev-parse HEAD)" = "$EXPECTED_HEAD"
out="$(mktemp -d "$RUNNER_TEMP/qa66-audio.XXXXXXXX")/clips"
/usr/bin/timeout --kill-after=5s 195s sudo /usr/bin/unshare --net --mount --ipc --pid --fork --kill-child=KILL --mount-proc /bin/bash -ec '
  set -eu
  /usr/bin/mount --make-rprivate /
  /usr/bin/mount -t tmpfs -o mode=1777,size=768M,nosuid,nodev tmpfs /tmp
  /usr/bin/install -d -m 1777 /tmp/.X11-unix
  /usr/sbin/ip link set lo up
  exec /usr/bin/setpriv --reuid "$1" --regid "$2" --clear-groups /usr/bin/env -i PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 /usr/bin/python3 -B tools/qa66_speech_probe.py "$3"
' _ "$(id -u)" "$(id -g)" "$out"
```

3. The launcher refuses ordinary hosts (must be non-root PID 1, private /tmp tmpfs, only lo). It creates its own Xauthority cookie, Xvfb, window manager, DBus/AT-SPI, private Unix-socket PulseAudio with just sink qa66, speech-dispatcher and Orca. The short spd-say calibration is not in the measurement window. A 170s in-process deadline and namespace destruction bound and clean detached children; output only two WAVs & report.json on success. No whole home, AT debug logs, screenshots, raw credentials or route/driver traces should be uploaded.
4. The keyboard helper refuses to send any key unless the active X11 window PID is a descendant of its specific fresh ChromeDriver. First dismiss the open removal dialog from its Cancel button using Enter; open again and press Escape. Each path must return real browser focus to its same visible invoker, issue zero HTTP mutations and preserve the synthetic snapshot. Then confirm once; the fixture records exactly one removal POST in the entire witness. After the confirmation key, verify the surviving Settings input holds focus, the live message stays unfocused, and provider status/receipt/exposure remain unchanged except the removed current key. Independently, keyboard-enter the Library link, require exact missing-pin run URL, reason, recovery path and no available mutating control. Sample real Orca speech-output phrases, an identifiable eSpeak/Speech Dispatcher stream targeting the dedicated sink, non-silent PCM and a continuous near-silent tail; timeouts, unknown streams, wrong desktop/window, missing version or silent output fail. No fake TTS of expected phrases, network browser fallback, disabled browser sandbox or provider calls. These two scenarios do not cover every UI state; pair with separate API and keyboard tests.
5. Even a successful exit means **requires independent listening**: logs precede backend synthesis, and PCM alone lacks a transcript. Record exact test SHA/tree, hosted run, package versions, focus target, clip hashes and a listener's specific result for each clip: heard reason and next step / inaudible / other speech / interrupted. A truncated or conflated utterance, missing controls, unavailable infrastructure or no listening evidence is inconclusive. Bound job to 10 minutes; archive only whitelisted synthetic clips/report, not incomplete outputs.

Primary specifications: [runner browsers](https://github.com/actions/runner-images/blob/main/images/ubuntu/Ubuntu2404-Readme.md#browsers-and-drivers), [Ubuntu Orca](https://packages.ubuntu.com/en/noble/orca), [speech module](https://packages.ubuntu.com/en/noble/amd64/speech-dispatcher-espeak-ng), [Orca 46.1 speech logging before backend delivery](https://github.com/GNOME/orca/blob/ORCA_46_1/src/orca/speech.py), [PulseAudio null sink](https://wiki.freedesktop.org/Software/PulseAudio/Documentation/User/Modules/).
