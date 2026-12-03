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
connected and correctly assessed 29/30. The close code alone cannot identify
which quota or capacity constraint applied. These batches are stress evidence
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
It includes reused context and is timed at usage-message arrival. It neither
observes other clients nor reveals how many tokens the project quota debited
at a given instant. `quota-windows.csv` keeps the proxy separate from the
operator's chart. Google specifies that the TPM dimension uses input tokens
and is shared by the project. [Gemini 4 Live quota documentation](https://aistudio.google.com/docs/rate-limits#gemini-4-live)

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
