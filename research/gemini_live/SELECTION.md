# Gemini 4 Live architecture comparison

The laboratory continues the protocol investigation at `b119681`. The
application source remains at the same reference revision. The recorded
project limit was 65,000 input TPM, from the operator's prior AI Studio chart.
The experiment used no quota prefill. The new replay uses the original six
synthetic scenes and samples one synthetic frame per second. Each scene
uses its static variant, with material changes at the scene boundaries.

## Compatibility probes

Each arm established its expected socket count and assessed all six scenes.
These first probes qualified the wire paths. The sustained configuration
places sprint context in the common session preamble, uses the same observer
preamble in all arms, and exports exact per-request transcript verification.

| Arm | Correct scenes | Correct-coverage P95 | Only assessed via fallback |
| --- | ---: | ---: | ---: |
| A, blocking with native speech | 6/6 | 4.29 s | 3 |
| B, silent observer | 6/6 | 2.22 s | 2 |
| C, explicit speech on observer | 5/6 | 3.09 s | 2 |
| D, separate speaker | 5/6 | 3.72 s | 2 |

The results show that the explicit fallback can recover coverage. They
have too few scenes to establish a latency or speech ranking.

## Sustained comparison

The seed-1831 plan has three 30-scene runs per architecture. The GoAway
comparison has a separate seed-1832 plan and longer 54-scene runs so a
provider notice can be followed through its announced deadline.

The research ranks full-scene coverage and OFF_TASK correctness before
successful-sample tail latency. PCM matched against the exact authorized
marker is counted separately from ambiguous PCM and definitively
unrequested PCM. Per-socket prompt snapshots and output-token samples are
provider observations. The project quota uses its own accounting.

The sustained trials are in progress. The short probes alone support no
production architecture selection.

The first sustained B repetition (`selection-b-2`) correctly covered all
30 scenes and detected all five OFF_TASK episodes. Nine scenes received an
assessment only via the fallback. Scene-to-correct latency was 1.20 / 2.87 /
6.68 seconds at P50 / P95 / P99. The longest assessment gap was 12.75 seconds.
There were zero reconnects, unrequested PCM chunks or explicit quota errors.
The rolling prompt-token proxy reached 150,037, which is a local estimate of
effective input processed across turns.
