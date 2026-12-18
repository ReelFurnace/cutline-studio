# #86: reject missing required FFmpeg features before normalization

The hosted normal-app test admits a five-shot, 1,801-frame private offline plan and runs the actual local producers and measured timeline. It then tests two independent failures against that same saved run: an unavailable `setpts` filter and an unavailable `libx264` encoder. The real bounded FFmpeg listing commands execute. The test hides exactly one existing row from the selected listing before returning it to the production preflight; the retained sources and timeline do not change.

Each Render attempt holds with `TOOL_CAPABILITY` before normalizing or muxing, leaves no derivative or advertised export, cleans its scratch directories, and writes no provider receipt or spend. Reopening the workspace preserves the exact source identities, bytes, and attempt history; the ordinary Resume route requeues the same run using the original inputs. This test ends at requeue. The successful same-input retry is exercised separately in #301 and #305.

The injected inventory models a missing required build feature, not a separately built reduced FFmpeg or an unsupported user-import codec. This private profile does not admit arbitrary external footage. No runtime/profile changes, provider requests, local CI, or deployments are introduced.
