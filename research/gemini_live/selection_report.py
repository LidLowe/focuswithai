"""Produce matched architecture results from sanitized laboratory recordings."""
import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
from statistics import median

from fixtures import SCENES
from metrics import SECOND, generation, percentiles, summarize, wire_time, write_reports


def speech_report(events):
    requests = {row['voice']: {'voice': row['voice'], 'route': row['route'], 'episode': row['episode'],
                              'requested_ns': row['ns'], 'status': 'lost'}
                for row in events if row['kind']=='voice_requested'}
    grants = {row['voice']: row for row in events if row['kind']=='voice_authorized'}
    matches = defaultdict(list)
    for row in events:
        if row['kind']=='voice_transcript_match' and row.get('exact'):
            matches[row['voice']].append(row)
    for voice, grant in grants.items():
        row = requests[voice]
        socket = grant['socket']
        begin = grant['ns']
        row.update(socket=socket, reference=grant.get('reference'), authorization_ns=begin,
                   terminal_ns=None, dispatched_ns=None, first_pcm_ns=None, last_pcm_ns=None, audio_completed_ns=None)
        origin = generation(grant)
        next_grant = min((g['ns'] for g in grants.values() if g['socket']==socket and g['ns']>begin), default=begin+12*SECOND)
        end = min(next_grant, begin+12*SECOND)
        origin_rows = [e for e in events if generation(e)==origin and e['ns']>=begin]
        boundary = next((e for e in origin_rows if e['kind']=='local_idle'), None)
        if boundary:
            row['terminal_ns'] = boundary.get('terminal_wire_ns', boundary['ns'])
        dispatch = next((e for e in origin_rows if (e['kind']=='explicit' and e.get('voice')==voice) or
                         (e['kind']=='tool_ack' and voice in e.get('voice_ids', ()))), None)
        if dispatch:
            row['dispatched_ns'] = dispatch['ns']
        period = [e for e in events if e.get('socket')==socket and begin<=wire_time(e)<end]
        cancelled = next((e for e in period if e['kind']=='interrupted' or
                          (e['kind']=='tool_cancel' and grant.get('call') in e['calls'])), None)
        marker = next((m for m in matches[voice] if begin<=m['ns']<end and m['socket']==socket), None)
        verified_pcm = [e for e in period if e['kind']=='pcm' and marker and dispatch and
                        generation(e)==generation(marker) and wire_time(e)>=dispatch['ns']]
        if cancelled and (not marker or cancelled['ns'] < marker['ns']):
            row.update(status='cancelled', cancelled_ns=wire_time(cancelled))
        elif verified_pcm and dispatch and row['reference']:
            completed = next((wire_time(e) for e in period if generation(e)==generation(marker) and
                              e['kind']=='generationComplete'), marker['ns'])
            row.update(status='verified', first_pcm_ns=wire_time(verified_pcm[0]), last_pcm_ns=wire_time(verified_pcm[-1]),
                       audio_completed_ns=completed, completion_evidence='generationComplete' if completed!=marker['ns'] else 'terminal_marker',
                       verified_bytes=sum(p['bytes'] for p in verified_pcm))
        elif any(e['kind']=='pcm' for e in period):
            row['status'] = 'ambiguous'
    return list(requests.values())


def trial_row(raw):
    report = summarize(raw, raw.get('displayed_project_input_tpm', 65000))
    events = raw['events']
    speech = speech_report(events)
    accepted = [e for e in events if e['kind']=='assessment' and e['accepted']]
    scenes = {e['episode']: e['planned_ns'] for e in events if e['kind']=='scene'}
    row = {k: report[k] for k in ('case','profile','repetition','duration_s','seed','setup_observed')}
    row.update(attempt=raw.get('attempt', 1), started_utc=raw['started_utc'],
               displayed_quota_tpm=raw.get('displayed_project_input_tpm', 65000),
               input_proxy_peak_tpm=report['quota']['proxy_peak_60s'],
               quota_events=sum(report['quota']['diagnostics'].values()), **{
                   k:report['quality'][k] for k in ('episodes','valid_episodes','correct_episodes','accepted','correct','accuracy',
                                                   'off_task_episodes','off_task_detected','false_off_task_assessments')})
    row['off_task_episodes'] = sum(SCENES[e % len(SCENES)][1]=='OFF_TASK' for e in range(row['episodes']))
    row['missed_off_task'] = row['off_task_episodes'] - row['off_task_detected']
    episodes_by_source, correct_by_source = {}, {}
    for source in ('video', 'explicit'):
        results = [r for r in accepted if r['source']==source]
        episodes_by_source[source] = {r['episode'] for r in results}
        row[f'{source}_coverage'] = len(episodes_by_source[source])
        first = {}
        for r in results:
            if r['label']==r['expected']:
                first.setdefault(r['episode'], (r['ns'] - scenes[r['episode']])/SECOND)
        row[f'{source}_correct_coverage'] = len(first)
        correct_by_source[source] = set(first)
        row[f'{source}_scene_p95_s'] = percentiles(first.values())['p95']
    row['fallback_only_coverage'] = len(episodes_by_source['explicit']-episodes_by_source['video'])
    row['fallback_only_correct_coverage'] = len(correct_by_source['explicit']-correct_by_source['video'])
    row['fallback_sent'] = sum(e['kind']=='explicit' and e['purpose']=='assessment' for e in events)
    ends = [0, *(r['ns'] for r in accepted), round(raw['duration_s']*SECOND)]
    row['longest_unassessed_s'] = max(b-a for a,b in zip(ends,ends[1:]))/SECOND
    for role in ('manual','proactive'):
        items = [s for s in speech if s['route']==role]
        row[f'{role}_opportunities'] = sum(e['kind']=='voice_opportunity' and e['route']==role for e in events)
        row[f'{role}_requested'] = len(items)
        for outcome in ('verified','lost','ambiguous','cancelled'):
            row[f'{role}_{outcome}'] = sum(s['status']==outcome for s in items)
        row[f'{role}_first_pcm_p95_s'] = percentiles((s['first_pcm_ns']-s['authorization_ns'])/SECOND
                for s in items if s['status']=='verified')['p95']
    windows = [(s['authorization_ns'], s['audio_completed_ns']) for s in speech if s['status']=='verified']
    for inside in (True,False):
        samples = [(e['ns']-e['captured_ns'])/SECOND for e in accepted if e['captured_ns'] is not None and
                   any(a<=e['ns']<=b for a,b in windows)==inside]
        row[('during' if inside else 'outside')+'_verified_speech_n'] = len(samples)
        row[('during' if inside else 'outside')+'_verified_speech_capture_p95_s'] = percentiles(samples)['p95']
    row.update({k:report['protocol'][k] for k in ('stalls','reconnects','resumed','resumed_with_valid_assessment','go_away','tool_repeated_ids')})
    generations = {generation(e) for e in events if e['kind']=='local_active'}
    row['missing_terminal'] = len(generations - {generation(e) for e in events if e['kind']=='local_idle'})
    live = set()
    row['max_concurrent_sockets'] = 0
    for e in events:
        if e['kind']=='handshake':
            live.add(e['socket'])
            row['max_concurrent_sockets'] = max(row['max_concurrent_sockets'], len(live))
        elif e['kind']=='socket_end':
            live.discard(e['socket'])
    for role in ('observer','speaker'):
        usage = {generation(e):e['fields'] for e in events if e['kind']=='usage' and e['socket'].startswith(role)}
        row[f'{role}_input_prompt_sum'] = sum(e.get('promptTokenCount',0) for e in usage.values())
        row[f'{role}_output_tokens'] = sum(e.get('responseTokenCount',0) for e in usage.values())
        row[f'{role}_setup_p95_s'] = report['latency_s'][role+'_setup']['p95']
    row.update(prompt_peak=report['context']['prompt_peak'], **{k:report['traffic'][k] for k in ('in_bytes','out_bytes')},
               working_set_bytes=report['local_process']['peak_sampled_working_set_bytes'],
               cpu_ns=report['local_process']['cpu_ns_through_last_sample'])
    speech_pcm = sum(s.get('verified_bytes',0) for s in speech)
    row['verified_pcm_bytes'] = speech_pcm
    for category in ('unrequested','ambiguous'):
        row.update({f'{category}_pcm_{key}':report['pcm'].get(f'{category}_{key}',0) for key in ('chunks','bytes','seconds')})
    for percentile in ('p50','p95','p99'):
        row[f'scene_to_correct_{percentile}_s'] = report['latency_s']['scene_to_correct'][percentile]
    return row, speech


def run(inputs, output):
    write_reports(inputs, output)
    rows, audio, handovers, groups = [], [], [], defaultdict(list)
    for directory in inputs:
        for file in sorted(directory.glob('selection-*.json')):
            raw = json.loads(file.read_text(encoding='utf-8'))
            row, speech = trial_row(raw)
            rows.append(row)
            audio.append({'file':file.name, 'case': row['case'], 'profile':row['profile'], 'requests':speech})
            for notice in (e for e in raw['events'] if e['kind']=='go_away'):
                same = [e for e in raw['events'] if e.get('socket')==notice['socket'] and e['ns']>=notice['ns']]
                closed = next((e for e in same if e['kind']=='socket_end'), None)
                previous = [e for e in raw['events'] if e['kind']=='assessment' and e['accepted'] and e['ns']<notice['ns']]
                later = [e for e in raw['events'] if e['kind']=='assessment' and e['accepted'] and e['ns']>=notice['ns']]
                handovers.append({'file':file.name, 'profile':row['profile'], 'policy':raw['effective'].get('go_away'),
                                  'notice':notice, 'same_socket_assessments_after_notice':sum(e['socket']==notice['socket'] for e in later),
                                  'socket_end':closed, 'recovery':next((e for e in same if e['kind']=='recovery'),None),
                                  'accepted_gap_across_notice_s':(later[0]['ns']-previous[-1]['ns'])/SECOND if later and previous else None})
            groups[row['case'],row['profile']].append(row)
    if rows:
        with (output/'architecture-comparison.csv').open('w', encoding='utf-8', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)
    aggregates = []
    fields = ('valid_episodes','correct_episodes','accuracy','scene_to_correct_p95_s','longest_unassessed_s',
              'manual_verified','proactive_verified','unrequested_pcm_chunks','quota_events','working_set_bytes','cpu_ns')
    for (case, profile), trials in groups.items():
        variability = {}
        for field in fields:
            values = [t[field] for t in trials if t[field] is not None]
            variability[field] = {'n':len(values), 'median':median(values), 'min':min(values), 'max':max(values)} if values else None
        aggregates.append({'case':case, 'profile':profile, 'attempts':len(trials), 'variability':variability})
    for name, payload in (('architecture-aggregate.json', aggregates), ('speech-ordering.json', audio),
                          ('handover-ordering.json', handovers)):
        (output/name).write_text(json.dumps(payload, indent=2), encoding='utf-8')
    print('Architecture trials:',len(rows))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inputs', nargs='+', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    run(args.inputs, args.output)
