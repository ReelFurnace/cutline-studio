# Browser evidence for ordinary owner Review exports (#87)

The hosted Saved reader Browser check uses the existing authenticated offline
app and a real local worker to admit, render and verify an ordinary moving
narrated run. At mobile viewport widths of 320 and 390 CSS pixels, actual
Chrome opens the saved run from the Review index and clicks the standard clean
video and caption attachment links. It asserts that the two browser-downloaded
files match the committed artifact byte sizes and SHA-256 values, including a
nonempty WebVTT caption track. No special owner snapshot, mocked API response or
new app setting is required.

The smoke runs unprivileged in a loopback-only network namespace, with media
and downloads in a temporary directory and no media artifacts uploaded. The
browser is read-only during ordinary Review; the offline fixture creates its
real run through normal app admission before download. The check does not prove
in-player playback, human creative acceptance, public availability, live
provider input, or device-specific browser behavior. Broader export checks and
the scoped private native profiles are documented separately.
