# F1/F3/F4 offline delta review

Exact parent: 3340e148b0e0d3f3ea84ffeca622a6cc486b96c2
Parent tree: 8036de677663aef2b68d7c29d951f2f5097f4390
Independent report: libfile_c51582cf40708191bf9f492b4fa56012, read completely.
The original candidate and all other work remain separate and unchanged.

F1: validate_one_clip requires both container and actual video stream duration
in 4.8–5.2 seconds. ffprobe show_frames decodes the video (not nb_frames) and
reports the presentation timeline. Require 72–312 decoded frames, each with a
finite positive duration <=100ms, starting at zero with <=2ms continuity error;
final decoded coverage must be 4.8–5.2s and agree with track duration within 50ms.
These are conservative fixed pilot acceptance bounds, not a provider frame-rate
promise. Missing timestamps/durations are refused; current duration_time and older
pkt_duration_time frame fields are supported. Audio is optional; if present, AAC
track duration must also be finite and within 4.8–5.2s; decoded sample counts
and timestamps must cover that interval with <=150ms codec-padding allowance
relative to the track, and no gaps above 2ms. Audio/container padding
cannot establish video coverage. Full ffmpeg -xerror decode of every stream stays.
Existing file-size, tool time/CPU/memory/output limits remain; no remote protocols.

F4: require H264 yuv420p, 1280x720, explicit SAR1:1 and DAR16:9; missing aspect
evidence is refused. Explicit stream rotation side-data is inspected and nonzero
rotation rejected. No transformation, re-encode or profile fallback is introduced.
Real FFmpeg fixtures cover 1-second video plus 5-second AAC, one frame plus AAC,
sparse video, too-short/too-long audio, yuv444p, nonsquare SAR, rotated media,
valid five-second silent and AAC media. The two reported truncated-video cases
also run through process_one_clip_job with fake provider/download and real media
validation, proving a hold with no artifact write or completed state.

F3: generic validate_model_id again rejects dots. Only FalQueueClient with literal
one_clip=True and the exact fixed model can accept wan/v2.6/text-to-video.
Legacy client, config and worker readiness regressions cover refusal. No generic
regex widening or environment-only one-clip selector; legacy models remain valid.
All existing readiness, reservation, authorization, single-submit, private storage
and receipt gates remain unchanged. No live provider call is made by these tests.

Deferred: F2 must be separately resolved/reviewed BEFORE the first live clip:
accepted POST identity can be lost if response URL/status binding fails. This
delta does not persist or resume that ID and does not clear that live gate.
F5 and F6 are unchanged, outside this approval. No settlement, monitoring exporter,
recovery, receipt, policy or live activation changes were made. No claim of live
fal schema/header/retention behavior, entitlement, billing, Azure access or browser
compatibility on real target devices. No further task starts after delivery.
