# Gemini 4 Live migration

Recovery point: `pre-gemini4-e15d55d`. The migration branch is separate from
`master`. All protocol probes used generated JPEGs and the configured Gemini
credential from Windows Credential Manager. No microphone input was sent.

## Phase 0 evidence

| Check | Observed on Gemini 4 Live |
| --- | --- |
| Access | The existing credential received setupComplete for both Gemini 4 Live and Gemini 3.8 Live. |
| Video only | Twenty-two JPEGs sent at approximately 1 FPS produced five valid tool reports without an explicit request. Two reports carried the previous scene code. |
| Mixed input | Video continued across server responses. Explicit classification with an attached image worked. A delayed report still carried an old scene code. |
| Native audio | MINIMAL + BLOCKING produced an assessment followed by 80,642 bytes of PCM during the same response. |
| Asynchronous speech | MINIMAL + NON_BLOCKING with WHEN_IDLE produced PCM after the first turnComplete. |
| Thinking levels | LOW, MEDIUM and HIGH opened sessions with NON_BLOCKING tools. Each sent intermediate audio with IN_PROGRESS. None produced a structured assessment in the 32-second observation period. |
| Preamble update | The tool result echoed the revised policy identifier after an in-session contextUpdate. |
| Resumption | A new WebSocket accepted a server-issued handle and retained the revised policy identifier. |
| Token accounting | The API provided promptTokenCount and modality details. The last video-only sample reported 2,114 prompt tokens, including 924 IMAGE tokens. These are provider-reported snapshots. |

The short probes establish the wire behavior and do not measure 60-minute
stability, prove that every visual change generates an assessment, or establish
that Google applies compression at an exact observed promptTokenCount.

## Runtime design derived from the probes

Use MINIMAL and BLOCKING tool declarations. The serialized WebSocket writer
sends JPEGs independently of any pending tool result or generation. The reader
continues to process server messages while audio is queued locally. A proactive
report must echo the short random reference rendered into the transmitted JPEG.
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

Sources: [Live overview](https://aistudio.google.com/docs/live-api),
[capabilities](https://aistudio.google.com/docs/live-api/capabilities),
[session management](https://ai.google.dev/gemini-api/docs/live-session),
[tool use](https://aistudio.google.com/docs/live-api/tools),
[WebSocket reference](https://aistudio.google.com/api-reference/live).
