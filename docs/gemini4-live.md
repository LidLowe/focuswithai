# Gemini 4 Live migration

The recovery tag is `pre-gemini4-e15d55d`. The migration branch is separate from
`master`. All protocol probes used generated JPEGs and the configured Gemini
credential from Windows Credential Manager. Microphone capture is disabled.

## Phase 0 evidence

| Check | Observed on Gemini 4 Live |
| --- | --- |
| Access | The existing credential received setupComplete for both Gemini 4 Live and Gemini 3.8 Live. |
| Video only | Twenty-two JPEGs sent at approximately 1 FPS produced five valid tool reports without an explicit request. Two reports carried the previous scene code. |
| Mixed input | Video continued across server responses. Explicit classification with an attached image worked. A delayed report still carried an old scene code. |
| Native audio | MINIMAL + BLOCKING produced an assessment followed by 80,642 bytes of PCM during the same response. |
| Proactive speech | A separate video-only probe sent 12 JPEGs and received four tool calls. One call proposed a current spoken recommendation and produced 122,880 bytes of PCM in its response. |
| Asynchronous speech | MINIMAL + NON_BLOCKING with WHEN_IDLE produced PCM after the first turnComplete. |
| Thinking levels | LOW, MEDIUM and HIGH opened sessions with NON_BLOCKING tools. Each sent intermediate audio with IN_PROGRESS. None produced a structured assessment in the 32-second observation period. |
| Preamble update | The tool result echoed the revised policy identifier after an in-session contextUpdate. |
| Resumption | A new WebSocket accepted a server-issued handle and retained the revised policy identifier. |
| Token accounting | The API provided promptTokenCount and modality details. The last video-only sample reported 2,114 prompt tokens, including 924 IMAGE tokens. These are provider-reported snapshots. |

The short probes establish the wire behavior. Use the soak test for 60-minute
stability and the six-scene benchmark for assessment coverage. Context size
snapshots show changes in token counts, with compression timing internal to
the provider.

## Runtime design derived from the probes

Use MINIMAL and BLOCKING tool declarations. The serialized WebSocket writer
sends JPEGs independently of any pending tool result or generation. The reader
continues to process server messages while audio is queued locally. A proactive
report must echo the short random reference rendered into the transmitted JPEG.
Capture deduplication runs before the encoder adds the ribbon to a transport copy.
An explicit request has its own reference and includes the current evidence.
References map to their original local capture and observation generation. Late,
unknown, expired and superseded references cannot initiate an intervention.
A report or speech chunk without a trusted association stays inaudible.

The sprint is part of the system instruction and changes through contextUpdate.
Foreground, browser and media metadata occupy bounded observation slots.
When current assessments are overdue the app requests one explicitly. A current
model response is allowed to finish before sending an explicit request that
could interrupt it. A timeout restores the session rather than assigning a
score to silence. The existing privacy checks run before sending visual input
and again before applying an assessment. Resume handles stay in memory.

## Benchmark method

Replay a repeating two-minute sequence with six synthetic scenes: engineering
textbook in Chrome, notes in Notepad, circuit solver in an IDE, LTspice
preferences, an arcade game in Chrome, and a lab checklist. Each scene lasts 20
seconds. Replay uses 1920×1080 JPEGs at quality 80 and a one-second capture tick.
The request-driven runs use the same reference implementation and a two-second
analysis setting. The streaming run uses a maximum of one image per second and
an eight-second fallback and static frame refresh. The replay measures network
and application scheduling with real Gemini. The separate Windows fixture
exercise adds actual window acquisition and reads unique calibration numbers
that exist only in rendered pixels.

Capture-to-assessment is sampled only for successfully correlated observations
that carry a frame. Coverage is the share of scene occurrences that produced a
valid assessment. Scene-change latency includes the local stabilization,
network, and provider response, and is reported only when a scene produces a
correct result. Report video-initiated results separately from explicit requests.
Local WebSocket send completion is a boundary for the application, and the
provider does not expose isolated inference time. WebSocket byte totals refer
to application payloads. `promptTokenCount` and its modality details describe
provider snapshots. Summing the snapshots counts recurring context repeatedly.
Recording-level latency percentiles come from the profiler's bounded
histogram. Resource summaries use the retained samples and identify their
sample count. The first audio-chunk timestamp measures delivery to the client.
Device playback timing comes from the separate fixture test with sound enabled.

## Initial ten-minute comparison

The first pair of request-driven runs uses `NON_BLOCKING` and `SILENT` in
both models. Native streaming uses `MINIMAL`, `BLOCKING`, and the eight-second
fallback. All three runs used real Gemini API sessions and the same scene
sequence.

| Mode | Exact matches | Scenes with an assessment | Capture to assessment P50 / P95 / P99 | Scene change to correct assessment P95 |
| --- | ---: | ---: | ---: | ---: |
| Gemini 3.8 Live, request | 303/304 | 30/30 | 1.73 / 2.82 / 3.43 s | 3.13 s |
| Gemini 4 Live, request | 280/280 | 30/30 | 1.73 / 3.27 / 3.97 s | 3.43 s |
| Gemini 4 Live, video + fallback | 66/68 | 30/30 | 3.11 / 4.60 / 5.43 s | 9.09 s |

The native run had 24 video-initiated and 44 explicit assessments. Fifteen
scenes first received a correct assessment through video and 14 through an
explicit request. Their respective P95 scene-change latencies were 4.67 s
and 11.15 s. One scene produced an assessment without a correct classification.
Both errors occurred on the same lab checklist scene, in explicit requests
that did not carry a JPEG. This establishes co-occurrence in that run.
All off-task scenes produced a correct `OFF_TASK` classification. The runtime
rejected nine known stale assessments and one uncorrelated call. It discarded
18 audio chunks that lacked a current, authorized speech association.

The native run sent 135 video messages and 31 explicit JPEGs. WebSocket
payloads totalled 16.82 MB outbound and 0.30 MB inbound. The run averaged 2.02%
of one CPU core and reached 73.9 MiB of working set in the recorded samples.
One server `GoAway` led to a successful resume and another assessment. The
largest reported prompt snapshot was 15,544 tokens. The final snapshot reported
12,149 prompt tokens, of which 5,582 were marked TEXT and 5,170 IMAGE.

## Stabilization baseline

The uninterrupted 2/2-second replay accepted assessment 158 at 116.441 s.
It recorded 24 duplicate-or-expired tool calls from 117.264 s to 140.537 s.
The watchdog triggered at 141.270 s, the resumed socket accepted setup at
143.103 s and the next correlated assessment arrived at 152.724 s. The old
timer held explicit work until a terminal event or its hard 25-second limit.
The older export groups duplicate references and expired evidence together.
It contains neither tool call IDs nor tool outcome details, so it cannot
identify the server-side cause of the repeated calls.

Protocol diagnostics now store opaque per-process call and frame references,
generation starts, acknowledgements and terminal event categories in the
existing bounded export. The diagnostics omit payload contents.

A second 2/2-second run with those diagnostics completed 600 s. It recorded a
generation timeout, one reconnect, and an assessment in 23 of 30 scenes. Two
frame references each appeared in two distinct tool call IDs. That confirms
that a repeated observation can arrive as new calls. The long series of 24
calls did not recur, and its server-side cause remains unverified. Four short
real API probes also tested the legacy acknowledgement and explicit accept,
reject, and speak outcomes. All four reached a terminal event. The three
silent trials emitted zero PCM and the authorized trial emitted 11 chunks.

## Stabilized runtime

The transport has one generation lifecycle. The writer may continue video
while a generation is active. Explicit assessments wait for `turnComplete`
or `IDLE`. A repeated call ID gets its cached acknowledgement and adds no
assessment. Rejected or duplicate calls and unauthorized PCM cannot extend the
5.5-second silent-progress deadline. Authorized PCM keeps a separate speech
deadline and an independent hard cap. The WebSocket `toolCallCancellation`
message is a server notification. Client activity start requires disabling
automatic activity detection, so this video configuration recovers by
resuming the socket and retries with a clean session if a resumed stall repeats.
[WebSocket generation and cancellation semantics](https://aistudio.google.com/api-reference/live#BidiGenerateContentServerContent)

The dispatcher schedules the first assessment with an 850 ms proactive grace
when video is available, plus separate overdue, confirmation, manual, and
recovery paths. Each explicit dispatch receives its own sequence and request
reference. A preliminary 120-second test exposed reuse of the scene event
sequence on later explicit requests. The dispatcher now allocates a new ID for
every dispatch. The replay compares the candidate at 6-second fallback and
8-second static refresh with the previous 8/8 and 2/2 settings.

Local capture maintains its configured cadence. Only changed frames and static
refreshes enter the video queue. A fresh verified frame remains available to
explicit assessments after deduplication. The dispatcher permits evidence up
to two seconds old and gives a capture request up to 1.5 seconds before reporting
visual evidence unavailable. It references the exact recently sent image when
that same verified capture is available. It bounds combined image sends at
one per second.

The semantic scene heuristic uses the existing downsampled fingerprint and
discounts uniform brightness shifts. A material scene change, foreground
transition, or validated browser context transition invalidates old work. A
Frame Code establishes the referenced frame's identity. Classification quality
still depends on the actual evidence and the model. The native Decision Engine
requires an independent assessment that reaches the persistence deadline before
intervention eligibility. Local commentary policy checks permission before
server speech and again before playback.

## Stabilization benchmark results

The two candidate repetitions used `fd85869`, Gemini 4 Live MINIMAL and
BLOCKING, 1920×1080 JPEG at quality 80, one-second capture, six-second fallback,
eight-second static video refresh, and the same 30 episodes in 600 seconds.
The test excludes real window capture and physical playback. Successful
latency samples include episodes with a correct result. Coverage retains all
30 episodes in each denominator.

| Run | Valid / correct coverage | Correct accepted assessments | Scene P50 / P95 / P99 | Capture P95 | Images | Missing assessments | Unrequested PCM chunks |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| Previous 8/8 | 30/30 / 29/30 | 66/68 | 2.83 / 9.09 / 11.32 s | 4.60 s | 166 | 0 | 18 |
| Previous 2/2 | 29/30 / 29/30 | 132/132 | 2.31 / 11.53 / 13.23 s | 3.60 s | 424 | 36 | 150 |
| 6/8, first repetition | 30/30 / 29/30 | 84/89 | 3.47 / 5.47 / 8.15 s | 4.83 s | 198 | 2 | 906 |
| 6/8, second repetition | 30/30 / 30/30 | 86/89 | 3.28 / 9.99 / 13.43 s | 3.97 s | 193 | 3 | 940 |

Both repetitions detected every off-task episode. The second contained one
false OFF_TASK result. Freshness gaps, measured with a common seven-second
validity window, were 135.73 s and 130.93 s versus 173.50 s with 2/2. Outbound
traffic fell from 42.37 MB to 19.99 MB and 19.52 MB. Inbound traffic increased
from 2.28 MB to 9.70 MB and 9.93 MB. The runtime discarded all 906 and 940
unauthorized PCM chunks. Each of those chunks followed a tool acknowledgement
in the active generation. That establishes ordering and leaves the provider's
reason for synthesizing speech unresolved. The watchdog activated three
times in each repetition. Neither repetition exhibited the baseline's single
25-second stall. Delays also included recovery and occasional handshake
timeouts. Three confirmations were recorded in the first replay, with a
9.91-second P95 from scene change. The second replay's confirmation P95 was
19.63 seconds.

The candidate reaches assessment coverage and reduces missing explicit
assessments compared with 2/2. Both runs exceed the scene P50 and capture P95
targets. The upper tail, accuracy, and return traffic leave the candidate
experimental. The stable Gemini 3.8 path remains the production choice.

## Targeted validation

- In the same-window replay, all six content changes received a correct
  assessment using one foreground handle and title. Scene-change P50 and P95
  were 4.06 and 7.22 seconds. The provider required recovery during this test.
- On the actual Windows desktop, Gemini read three distinct six-digit numbers
  visible only in the synthetic Notepad, IntelliJ LightEdit, and Chrome
  windows. The session sent 13 images and recovered from one interruption.
  The manually requested `NEXT_STEP` streamed through the default SDL device.
- In the separate video probe, four silent `BLOCKING` and four `NON_BLOCKING`
  `SILENT` turns each reached terminal with zero PCM. The `WHEN_IDLE` voice
  trial placed 29 PCM chunks after the originating tool generation's terminal
  event. This ordering would make the current voice association ambiguous.
  The probe with `proactiveAudio=false` produced no `setupComplete`.
  The candidate therefore keeps `BLOCKING` and AUDIO.
  [Gemini Live function scheduling](https://aistudio.google.com/docs/live-api/tools)
- Local protocol regression tests cover fast foreground transitions, pause,
  late PCM, cancelled tools, and disconnection during playback. Stopping the
  sprint during the recovery test initially leaked a client session. Shutdown
  now shields transport cleanup from sprint cancellation and the test asserts
  that the client session is closed.

## Continuous Windows replay

The final cleanup revision `e006e0f` ran for 3,600.39 seconds on Windows with
the same six synthetic scenes and 6/8-second settings. The recorder saw no
monitor gaps and the runner exited successfully. This replay used synthetic
frames and a timed PCM sink. The separate targeted validation exercised real
window acquisition and the physical Windows audio path.

- The application accepted 531 assessments, including 514 correct. It covered
  179 of 180 episodes with a valid assessment and 174 with a correct one.
  It detected 29 of 30 off-task episodes.
- Scene-change-to-correct-assessment P50/P95/P99 were 3.29/5.44/10.45 s.
  Capture-to-assessment P95 was 4.60 s. The longest interval between accepted
  assessments was 32.85 s. The runtime recorded 22 transitions to confirmed
  distraction. The corresponding scene-change P95 was 18.92 s.
- The watchdog fired 14 times and the application attempted 17 reconnects.
  Eleven resumed sessions subsequently produced an assessment. Three resumed
  attempts failed setup and exercised the fresh-session path. The profiler
  recorded 138 reductions in provider-reported prompt size. Those samples
  describe observed context size rather than exact compression events.
- The app submitted six manual commentary requests. Two reached the timed
  local sink, which consumed 369,120 bytes of authorized PCM. The transport
  dropped 2,121 unrequested chunks, including 2,026 after an acknowledgement.
  The physical audio check separately verified a manual response on the default
  SDL device.

The continuous run demonstrates one-hour test completion with recovery.
Connection churn, gaps between assessments, remaining classification errors,
and provider-generated PCM keep Gemini 4 Live at the experimental stage.
The repository includes 106 passing automated tests and four opt-in tests
skipped by the default run. The separate real API experiments and Windows
fixtures provide integration evidence.

## References

- [Live overview](https://aistudio.google.com/docs/live-api)
- [Capabilities](https://aistudio.google.com/docs/live-api/capabilities)
- [Session management](https://ai.google.dev/gemini-api/docs/live-session)
- [Tool use](https://aistudio.google.com/docs/live-api/tools)
- [WebSocket reference](https://aistudio.google.com/api-reference/live)
