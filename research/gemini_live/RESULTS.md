# Gemini 4 Live protocol investigation

The application reference was `2e9fb0d`. All inputs were synthetic. The lab sent
no live desktop, microphone or local application data.

## Confirmed protocol behavior

Twenty-seven short arms reached `setupComplete`. The uncompressed video arm
ran for 72 seconds, within the documented two-minute limit. The benchmark uses
the full application classification schema; the preliminary screen used the
same fields with a narrower label enum for the synthetic scenes. The two
configuration snapshots and exact wire options are included with the exports.

### PCM after a silent acknowledgement

This occurs independently of continuous video, visual code extraction, or the
application scheduler. In the initial screen, explicit text-only `a-text`
produced 22 unrequested chunks after a silent acknowledgement. Explicit JPEG
`a-jpeg` produced 36. The minimal prompt and minimal schema in `e-minimal`
produced 117 unrequested chunks, including 67 after an acknowledgement. This
establishes that video, long application instructions and full schema are
each unnecessary for the phenomenon. The additional `e-minimal` chunks
preceding an acknowledgement or in a generation without an acknowledgement
show that post-tool continuation alone also cannot explain every chunk.

### PCM after a terminal response

The single-input control used exactly one text request and one function result
per socket. Both asynchronous arms delivered their first PCM after the
originating `turnComplete` in all three repetitions. All three blocking trials
delivered PCM before it. The request for speech was accepted in all nine
cases. The exact three-word marker was recognized in one blocking trial and
none of the asynchronous trials, so the latter demonstrate where PCM arrived
without proving its spoken wording.

| Tool mode | PCM after originating terminal | Example order (seconds after connect start) |
| --- | ---: | --- |
| BLOCKING | 0/3 | ACK 3.106, PCM 3.652, terminal 5.687 |
| NON_BLOCKING default | 3/3 | ACK 1.437, terminal 1.483, PCM 1.961 |
| NON_BLOCKING WHEN_IDLE | 3/3 | ACK 1.487, terminal 1.530, PCM 2.119 |

No video or subsequent explicit request was needed. An implementation that
clears voice authorization at this terminal would drop the continuation.
This explains losses when attempting to use asynchronous tool speech with a
same-generation PCM gate. The old one-hour FocusWithAI run used `BLOCKING`,
so this finding cannot identify the causes of the other voice losses in that run.
[Documented asynchronous tool scheduling](https://aistudio.google.com/docs/live-api/tools#async-function-calling)

### Synchronized WebSocket failures

The initial six-worker benchmark wave overlapped short diagnostic connections.
All six observer sockets received `1011` at 40.60–42.17 seconds into their trials,
across different tool and transmission settings. Four exhausted their initial
reconnection schedule. All 30 episodes remain in each of those recordings.
In a second overlapping batch, 23 setup attempts failed with a `1011` reason
classified as capacity or limits. Two arms never reached `setupComplete`.
`b-silent` completed 30/30 scenes in that batch; `b-default-voice` eventually
connected and correctly assessed 29/30. The close code leaves the specific
quota or capacity constraint unknown. These batches are stress evidence
with an uncontrolled project load. The serial replays use a 75-second
cooldown, with one socket during the quota measurements.

## Project TPM and failure timing

On December 3, 2026, the operator's Google AI Studio screenshots showed a
65,000 input TPM limit, 76,130 peak TPM, and two peaks above the limit. The
chart uses UTC−8. The visual time labels give minute-level alignment; the
socket timestamps below come from the exported monotonic measurements
anchored by trial UTC start. The screenshot is separate project telemetry.

| AI Studio local time | Windows local time (UTC+5) | Observed diagnostics |
| --- | --- | --- |
| ~05:16, first peak above limit | ~18:16 | Five distinct active sockets closed at 05:15:55.728–55.915; `1011` retries continued to 05:16:12.749. |
| ~05:19:54, between peaks | ~18:19:54 | Six active observer sockets closed at 05:19:53.530–55.104; the chart around this time is below the limit. |
| ~05:31, second peak above limit | ~18:31 | Sixteen `1011` setup failures at 05:31:43.931–56.592; seven more in the following minute. The saved reason indicated capacity or limits. |

The two coincident clusters support project TPM saturation as a contributor
to at least some missing assessments and reconnects. No structured quota
error was preserved by those collectors. The 05:19 cluster falls outside the
visible peaks. Minute aggregation, delayed enforcement and competing
connections limit attribution. None of these early isolated replay files
recorded a 25-second generation watchdog event; the app's one-hour watchdog
counts cannot be directly attributed to TPM from these records.

The old `b-silent` full trial reached a local prompt proxy of 76,799 and still
completed all 30 scenes without reconnecting. The proxy measures the sum of
the last effective prompt reported per locally observed turn over 60 seconds.
It includes reused context and is timed at usage-message arrival. The project
chart also includes any other clients and uses Google's accounting.
`quota-windows.csv` keeps the proxy separate from the operator's chart.
Google specifies that the TPM dimension uses input tokens
and is shared by the project. [Gemini 4 Live quota documentation](https://aistudio.google.com/docs/rate-limits#gemini-4-live)

### Serial ten-minute control

An isolated `b-silent` trial ran from 18:49:40 to 18:59:40 local time with
one active socket at a time. It correctly covered 27/30 scenes and 31/31 received
assessments, with scene-to-correct P50 2.29 s, P95 6.14 s and P99 9.30 s. The
P95 local send-to-assessment was 3.53 s. The longest gap between accepted
assessments was 48.16 s. Each of the three missing scenes sent its 20 frames
and elicited zero tool calls. Their preceding 60-second prompt proxies were
30,575, 42,569 and 29,246; no contemporaneous quota error, transport loss or
watchdog event was observed. The proxy occasionally reached 78,764 elsewhere.
Both a large proxy and isolated missing assessments occurred without a
reported quota rejection. The unrequested PCM count was zero.

At 488.36 seconds Gemini emitted `GoAway` with `timeLeft: 300s`. The lab
closed the connection immediately and received the same advisory on its
first two replacement connections. All three reconnects were initiated by
the lab in response to notifications. There was no remote close or failed
handshake. These notifications arrived well after the three missing scenes.
[Documented GoAway behavior](https://aistudio.google.com/docs/live-api/session-management#goaway-message)

### Direct quota error with one socket

At 19:01:20.72 local time, after a 75-second cooldown and with one laboratory
socket, Gemini closed the synthetic `45000`-word prefill with WebSocket `1011`
and the reason `You exceeded your current quota, please check your plan and
billing details.` The rejection came approximately 0.43 s after local send
completion, before any usage snapshot. The reason confirms quota enforcement
for this call. The numeric debit and quota dimension remain unknown.
The paired video workload was skipped for that rejected condition.

### Identical workloads after cooldown and after prefill

Two randomized pairs used the same six synthetic visual scenes, one-second
frame cadence, model, tool behavior, and 75-second cooldown. The separate
prefill socket closed before the video workload opened. Both successful
prefills reported 35,139 input tokens. Only the prefill condition changed.

| Pair | Condition | 60-second input proxy peak | Scenes assessed / correct | Scene-to-correct P50 / P95 | Quota closes |
| --- | --- | ---: | ---: | ---: | ---: |
| 1 | Cooled | 16,782 | 6/6 | 2.34 / 3.76 s | 0 |
| 1 | Prefilled | 47,541 | 6/5 | 2.02 / 5.26 s | 0 |
| 2 | Cooled | 17,031 | 6/6 | 2.62 / 5.78 s | 0 |
| 2 | Prefilled | 43,091 | 4/3 | 1.55 / 2.94 s | 1 |

At 19:13:55.75 local time, 49.14 seconds into the second prefilled workload,
Gemini returned `1011` with the same explicit quota message. It had already
assessed four scenes. The quota cooldown ran through the remaining duration,
and the final two scenes received no result. The rate limit thus reproduced
coverage loss with serial requests and fully defined synthetic context. At
the disconnect the local proxy was 43,091, which emphasizes that the proxy
tracks a different quantity from the project's enforced limit. The session
reported no HTTP 429 and no structured `RESOURCE_EXHAUSTED`; the evidence
comes from the WebSocket reason. The shorter percentiles in the failed arm
come from only three successful scenes. The paired measurements are too few
to establish an effect on P95 or model stalls.

The follow-up AI Studio chart shows two comparable peaks of approximately
60,000–61,000 input TPM against the displayed 65,000 limit. The positions and
values are read from the axes at minute-level precision. The first peak, near
06:09 on the UTC−8 axis (19:09 local), overlaps the end of prefilled pair 1.
That run received assessments for all six scenes. The second peak, near
06:14 (19:14 local), aligns with the quota close at 06:13:55.75 in prefilled
pair 2. The chart shows little usage near the separate prefill rejection at
06:01:20.72. The WebSocket reasons confirm quota enforcement in both failures.
This chart supports the timing of the second failure, while the specific
quota dimension and Google's accounting value for the rejected turns remain
unresolved. Both later peaks sit below the visible 65,000 line.

### What the metrics can establish

- Coverage counts all scheduled scenes. Accuracy uses accepted assessments.
  An empty scene with successfully sent frames captures missing proactive
  classification, which is a different event from an active turn hitting the
  watchdog. Response percentiles include observed successful samples only.
- Local send-to-assessment starts when aiohttp returns from sending. It
  includes network, buffering, provider-side scheduling and processing, and
  delivery back to the client. The protocol exposes a composite duration.
- `RESOURCE_EXHAUSTED`, HTTP 429 and structured `QuotaFailure` are rate-limit
  evidence. The exact TPM dimension still needs the provider's reason or
  project telemetry. Backoff follows an explicit provider hint when available.
  The older category `capacity_or_limit` grouped generic overload and quota
  phrases, so it does not retroactively imply `RESOURCE_EXHAUSTED`.

## Protocol hypotheses under the observed load

| Hypothesis | Supporting and contrary evidence | Confidence |
| --- | --- | --- |
| H7, terminal interpretation | The three asynchronous default and three `WHEN_IDLE` single-input runs all had PCM after the originating terminal, whereas all three blocking runs produced PCM first. Same-generation authorization can discard that continuation. The previous application run used blocking. | High for the asynchronous ordering and the conditional failure mechanism. |
| H1, unwanted audio after blocking tools | Text-only, explicit JPEG, and minimal-schema probes produced PCM after silent blocking acknowledgements. Nonblocking default also produced unwanted PCM. Both tool semantics and scheduling matter; blocking or continuous video is unnecessary for some audio. | High for post-ACK occurrence, unproven as the sole cause. |
| H5, frame correlation | The baseline visual code arm correctly identified all six scenes. Explicit JPEG had one duplicate reference. The stressed `b-default` benchmark rejected 25 repeats and one stale scene. Untagged coverage was 6/6 by temporal assignment, which cannot validate correlation accuracy. | High for occurrence of repeats; low that visual tags cause them. |
| H2, video during generation | The short continuous, generation-pause and ACK-pause arms all had 6/6 correct scenes. The generation-pause arm transmitted 62 frames vs 71 continuous and emitted 16 unwanted chunks vs zero. This establishes different evidence delivery and fails to show that silencing video prevents audio. | Low for a causal impact on stalls. |
| H3, context retention | The clean paired reconnect and one actual resume each covered 6/6 scenes, with a valid assessment on the resumed handle. Fresh sessions and repeated instruction updates each had 5/6. Prompt drops in compressed runs identify reductions without proving a failure mechanism. | Low for a causal impact on errors or stability. |
| H4, instruction complexity | Minimal schema and prompt produced 117 unwanted PCM chunks, whereas the full application-style prompt produced 61. Both covered 6/6 explicit JPEG scenes. Complexity is unnecessary for the failure and the concurrent short trials cannot quantify its effect. | High that a complex prompt is unnecessary; low on incremental impact. |
| H6, observer/speaker contention | Both separated speech approaches verified manual and proactive delivery in the resource probe. Scene coverage reversed between the two short comparisons. The isolated resource pair showed 0.47 MiB higher process peak for two sockets and reached both setups. The later dual-socket batch had two setup failures per retry attempt under project pressure. | Low that the dual-socket architecture improves general reliability. |

For future runtime work, prioritize unambiguous quota diagnostics and
explicit attribution of asynchronous audio to the authorized comment.
Keep strict observation identity and the separation of terminal and audio
authorization. A single-socket `NON_BLOCKING` + `SILENT` observer merits
further comparison; these results do not justify deploying dual sessions.

The real short probes accepted the tested `MINIMAL` setups, including
blocking, asynchronous default, `SILENT`, `WHEN_IDLE`, visual proactivity,
compression and a live resumption handle. Higher thinking levels and
alternative scheduling combinations were outside this investigation. The
uncompressed visual arm stopped before the documented duration limit. CSV
and JSON exports keep preliminary, overlapping-pressure, resource and serial
cohorts separate by profile, seed and concurrency.

The serial quota controls and the isolated ten-minute `b-silent` trial are
complete. The sustained protocol comparison across A–G remains partial.
The earlier overlapping attempts establish failure timing and coverage under
project pressure; matched serial repetitions are required to rank their
long-run latency and accuracy. All seven laboratory unit tests passed.
The existing application suite passed 105 tests and skipped five opt-in or
optional tests. The live samples above came from the standalone lab.
