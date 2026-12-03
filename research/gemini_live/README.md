# Gemini 4 Live protocol laboratory

This laboratory runs against the Gemini Live WebSocket with six generated
FocusWithAI benchmark scenes. The test runner is independent of the app's
transport, scheduler, context stream, operating-system acquisition, decision
engine and audio playback. The reference application revision is `2e9fb0d`.

## Reproduce

From this directory, install the dependencies in an isolated Python 3.12
environment and set `GEMINI_API_KEY` through your local secret manager. The
runner also accepts `--windows-credential` with a Credential Manager target
name. Credentials are read only at runtime and sent in the WebSocket header.

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s . -p 'test_*.py'
python lab.py --profile probe --seed 901 --output results/probe
python lab.py --profile benchmark --seed 1712 --output results/benchmark --cases b-original b-outcome b-silent b-default c-pause-generation c-pause-ack g-blocking g-single g-dual
python quota_replay.py --pairs 3 --seed 1713 --output results/quota-pairs
python metrics.py results/probe results/benchmark results/quota-pairs --output results/reports
python voice_order.py --output results/voice-order
python metrics.py results/voice-order --output results/voice-report
```

`matrix.json` defines individual arms and repetition counts. Supply additional
case names to the benchmark command after their setup succeeds in the probe.
The full matrix includes controls for every research question. The runner
shuffles its seeded trial list and persists the order. Individual repetitions
use independent WebSockets. Reusing an output directory skips completed files.
Raw JSON and derived CSV/JSON are kept in the ignored `results` directory. The
`focuswithai-preamble.txt` fixture is a static snapshot of the synthetic form of
the application instructions as of `2e9fb0d`.

`voice_order.py` sends a single assessment that requests speech and then
listens without further application messages. It repeats blocking, asynchronous
default and asynchronous `WHEN_IDLE` three times each. PCM after a terminal
event is observable independently of marker recognition in the transcript.

## Experimental controls

- The six-scene order and labels come from the established circuit-study replay.
  JPEG fixtures are 1920×1080 at quality 80. The runner plans one frame slot per
  second. A paused slot is discarded and recorded. The receiver and writer run
  independently and only documented terminal events release the explicit-turn
  gate. All trials use Gemini 4 Live, MINIMAL, AUDIO and Charon.
- Short probes use six 12-second scenes. Full trials use 30 20-second scenes.
  The uncompressed video arm stays at 72 seconds because Google documents a
  two-minute limit for uncompressed audio-video sessions. Intentional fresh
  connections and paired reconnects in Experiment D are counted separately.
  [Live session lifetime](https://aistudio.google.com/docs/live-api/session-management#maximum-session-duration)
- The B silent control varies the scheduling field against the same asynchronous
  declaration without an explicit schedule. The B authorized voice control uses
  `WHEN_IDLE` versus default scheduling with matched voice opportunities. The
  rejection arms deliberately reject the first otherwise eligible tool result
  of each scene and retain those cases in the coverage denominator.
- C suppresses frames only after the client can observe an active generation or
  a tool-to-terminal window. This is a measurable wire-protocol boundary. It
  does not expose the instant at which provider inference started.
- E adds the full schema, explicit reference, synthetic sprint and then the
  application prompt. F's untagged video arm uses an explicitly marked temporal
  assignment. Its coverage and accuracy are provisional because the wire does
  not identify the image used for a result.
- In G, manual opportunities occur in the circuit solver scene. A proactive
  opportunity follows the first correctly classified arcade-game observation
  in its scene. A known spoken marker in the transcript and PCM in the same
  generation are required for verified delivery. The timed measurements do
  not require a device or play sound. A single-socket and dual-socket comparison
  shares the same observer declaration, speech request and frame cadence.
- The runner randomizes order and runs one trial at a time, with 75 seconds of
  recovery before each trial by default. Close other clients using the same
  Gemini project during the run. The deliberate dual-socket voice arm opens
  two sockets within its own trial. Run quota comparisons separately with a
  single socket. Role-specific bytes and setup latency come from the wire trace.

## Quota comparison

`quota_replay.py` runs the same six scenes with the same settings after a
cooldown in both arms. In the prefilled arm, one synthetic text turn precedes
the measured workload on a separate socket; that socket is closed before the
workload opens. Only the estimated preceding project load changes. The first
three scenes start while the prefill may still contribute to the 60-second
window. The prefill uses a bounded number of synthetic words and the service
reports the actual effective prompt size. A quota-specific error in the
prefill aborts that arm and the next arm still waits for a cooldown.

`quota-windows.csv` contains UTC-aligned estimates at usage, assessment, scene
and failure events. The input proxy sums the latest reported `promptTokenCount`
per locally observed turn whose usage arrived during the preceding 60 seconds.
Earlier history can appear again in later prompt sizes, missing usage is
unobserved, and arrival of metadata can lag quota accounting. The prefill is
visible separately and expires from the combined estimate after 60 seconds.
Compare these estimates with timed project telemetry from AI Studio. A summary
peak without a timestamp does not identify the minute of a failure. The lab
records a sanitized WebSocket reason, HTTP status and error body when reported,
`RESOURCE_EXHAUSTED`, `QuotaFailure`, and available retry hints. A generic 1011
or a reference to service capacity does not identify a quota dimension.
[Project rate limits](https://aistudio.google.com/docs/rate-limits#gemini-4-live)

## Read the exports

Each trial contains effective setup, fixture parameters, monotonically timed
events, case ID and anonymized correlation IDs. The full runs record inbound
message time independently of local processing. The socket never exports a
raw server tool ID, resume handle, credential, image, PCM content or transcript.
The original internal model time is unknown. The send-to-assessment metric
starts at local WebSocket completion. Capture latency starts at creation of
synthetic evidence. Missing scenes remain in coverage; percentile samples
cover successful observations only. The report distinguishes authorized,
ambiguous, unrequested and expected classification PCM. Usage fields are
provider snapshots. Changes in token counts do not by themselves identify
compression or billed usage.

The report generator produces per-trial metrics and compact event timelines
for stalls, duplicate/expired calls and late verified speech. Raw events
separate vendor `turnComplete`, `generationComplete`, `interactionStatus`,
`interrupted` and tool cancellation from the lab's local active/idle state.

## Protocol references

- [WebSocket request and response fields](https://aistudio.google.com/api-reference/live)
- [Blocking tools and asynchronous scheduling](https://aistudio.google.com/docs/live-api/tools#async-function-calling)
- [Gemini Live capabilities and proactivity](https://aistudio.google.com/docs/live-api/capabilities)
- [Context updates and session resumption](https://aistudio.google.com/docs/live-api/session-management)
