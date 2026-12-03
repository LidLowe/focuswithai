"""Summarize monotonic laboratory event exports without raw audio or images."""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime, timedelta
import json
from pathlib import Path
from statistics import fmean

from quota import WINDOW_NS, rolling_prompt_proxy

SECOND = 1_000_000_000
ERROR_KINDS = ('setup_failed', 'provider_error', 'close', 'connection_error', 'http_error', 'lab_exception', 'clock_gap')


def percentiles(values):
    data = sorted(values)
    if not data:
        return {'n': 0, 'p50': None, 'p95': None, 'p99': None, 'max': None}
    result = {'n': len(data), 'max': round(data[-1], 4)}
    for p in (.50, .95, .99):
        index = p * (len(data)-1)
        lower = int(index)
        result[f'p{int(p*100)}'] = round(data[lower] + (index-lower) * (data[min(lower+1, len(data)-1)]-data[lower]), 4)
    return result


def diff_seconds(end, began):
    return (end-began) / SECOND


def generation(row):
    return row.get('socket'), row.get('generation')


def wire_time(row):
    return row.get('wire_ns', row['ns'])


def quota_window_samples(raw):
    prefill = raw.get('prefill')
    for sample in rolling_prompt_proxy(raw['events']):
        preceding = 0
        if prefill and 0 <= sample['ns'] - prefill['relative_to_workload_ns'] < WINDOW_NS:
            preceding = prefill['reported_input_tokens']
        yield {**sample, 'prefill_input_proxy_60s': preceding,
               'combined_input_proxy_60s': sample['input_proxy_60s'] + preceding}


def quota_summary(raw, kinds, first, valid_episodes, quota_tpm):
    samples = list(quota_window_samples(raw))
    thresholds = (quota_tpm * .60, quota_tpm * .80)
    windows = defaultdict(list)
    for sample in samples:
        if sample['kind'] != 'scene':
            continue
        count = sample['combined_input_proxy_60s']
        band = 'low' if count < thresholds[0] else 'near' if thresholds[1] <= count < quota_tpm else None
        if band:
            windows[band].append(sample['episode'])
    scene_types = {row['episode']: row['episode'] % 6 for row in kinds['scene']}
    shared_types = {scene_types[e] for e in windows['low']} & {scene_types[e] for e in windows['near']}
    by_band = {}
    for band, episodes in windows.items():
        matched = [episode for episode in episodes if scene_types[episode] in shared_types]
        by_band[band] = {'scenes': len(episodes), 'matched_scenes': len(matched),
                         'correct_matched_scenes': sum(e in first for e in matched),
                         'missing_matched_scenes': sum(e not in valid_episodes for e in matched),
                         'matched_scene_to_correct_s': percentiles(first[e] for e in matched if e in first)}
    first_five = {row['episode'] for row in kinds['scene'] if row['episode'] < 5}
    return {'project_quota_tpm_reference': quota_tpm, 'quota_tpm_is_measured': False,
            'arm': raw.get('quota_arm'), 'prefill': raw.get('prefill'),
            'proxy_peak_60s': max((r['input_proxy_60s'] for r in samples if r['kind'] == 'usage'), default=None),
            'combined_proxy_peak_60s': max((r['combined_input_proxy_60s'] for r in samples if r['kind'] in ('usage', 'scene')), default=None),
            'first_five_scenes': {'correct': sum(e in first for e in first_five),
                                  'missing': sum(e not in valid_episodes for e in first_five),
                                  'latency_s': percentiles(first[e] for e in first_five if e in first)},
            'samples': sum(row['kind'] == 'usage' for row in samples), 'matched_scenes_by_proxy_band': by_band,
            'diagnostics': {k: sum(r.get('reason_category') == 'rate_or_quota' for r in kinds[k]) for k in ERROR_KINDS}}


def summarize(raw, quota_tpm=65_000):
    kinds = defaultdict(list)
    for row in raw['events']:
        kinds[row['kind']].append(row)
    accepted = [row for row in kinds['assessment'] if row['accepted']]
    exact = [row for row in accepted if row['label'] == row['expected']]
    recording = raw['effective']
    duration = recording['episodes'] * recording['scene_seconds']
    onsets = {row['episode']: row['planned_ns'] for row in kinds['scene']}
    first = {}
    for row in exact:
        if row['episode'] in onsets and row['ns'] >= onsets[row['episode']]:
            first.setdefault(row['episode'], diff_seconds(row['ns'], onsets[row['episode']]))
    valid_episodes = {row['episode'] for row in accepted}
    off_expected = {row['episode'] for row in kinds['scene'] if row['expected'] == 'OFF_TASK'}
    off_detected = {row['episode'] for row in exact if row['label'] == 'OFF_TASK'}
    off_false = sum(row['label'] == 'OFF_TASK' and row['expected'] != 'OFF_TASK' for row in accepted)
    terminals = {generation(row): row for row in kinds['local_idle']}
    first_calls = {}
    for row in kinds['tool_call']:
        first_calls.setdefault(row['call'], wire_time(row))
    last_ack = {generation(row): row['ns'] for row in kinds['tool_ack']}
    ack_terminal, ack_after_terminal = [], 0
    for key, at in last_ack.items():
        end = terminals.get(key)
        arrived = end.get('terminal_wire_ns', end['ns']) if end else None
        if arrived is not None and arrived >= at:
            ack_terminal.append(diff_seconds(arrived, at))
    for row in kinds['tool_ack']:
        at = terminals.get(generation(row))
        if at and at.get('terminal_wire_ns', at['ns']) < row['ns']:
            ack_after_terminal += 1
    voice_by_id = {row['voice']: row for row in kinds['voice_requested']}
    voice_matches = {generation(row): row for row in kinds['voice_transcript_match']}
    grants = defaultdict(list)
    for row in kinds['voice_authorized']:
        grants[row['socket']].append(row)
    voice_first, voice_intervals = {}, []
    pcm_totals = Counter()
    unrequested_generations = set()
    for row in kinds['pcm']:
        match = voice_matches.get(generation(row))
        arrived = wire_time(row)
        if row['attention_audio']:
            category = 'classification'
        elif match and match['authorization_ns'] <= arrived <= match['authorization_ns'] + 20 * SECOND:
            category = 'authorized'
            if match['voice'] not in voice_first:
                voice_first[match['voice']] = (row, match)
        elif any(0 <= arrived - grant['ns'] <= 12 * SECOND for grant in grants[row['socket']]):
            category = 'ambiguous'
        else:
            category = 'unrequested'
            unrequested_generations.add(generation(row))
            if any(generation(ack) == generation(row) and ack['ns'] <= arrived for ack in kinds['tool_ack']):
                pcm_totals['unrequested_after_ack_chunks'] += 1
        pcm_totals[category + '_chunks'] += 1
        pcm_totals[category + '_bytes'] += row['bytes']
        pcm_totals[category + '_seconds'] += row['bytes'] / (2 * row['hz'])
    for match in voice_matches.values():
        end = terminals.get(generation(match), match)
        voice_intervals.append((match['authorization_ns'], end['ns']))
    voice_intervals.sort()
    merged_voice_intervals = []
    for begin, end in voice_intervals:
        if merged_voice_intervals and begin <= merged_voice_intervals[-1][1]:
            merged_voice_intervals[-1] = (merged_voice_intervals[-1][0], max(end, merged_voice_intervals[-1][1]))
        else:
            merged_voice_intervals.append((begin, end))
    voice = {}
    for route in ('manual', 'proactive'):
        requested = [row for row in kinds['voice_requested'] if row['route'] == route]
        received = [voice_first[row['voice']] for row in requested if row['voice'] in voice_first]
        near_grant, after_terminal = [], []
        for grant in (r for r in kinds['voice_authorized'] if r['route'] == route):
            later_input = min((r['ns'] for r in kinds['explicit'] if r['socket'] == grant['socket'] and
                               r.get('voice') != grant['voice'] and r['ns'] > grant['ns']),
                               default=grant['ns']+12*SECOND)
            audio = [wire_time(r) for r in kinds['pcm'] if r['socket'] == grant['socket'] and
                     grant['ns'] <= wire_time(r) < min(later_input, grant['ns']+12*SECOND)]
            if audio:
                first_pcm = min(audio)
                near_grant.append(diff_seconds(first_pcm, grant['ns']))
                end = terminals.get(generation(grant))
                if end and end.get('terminal_wire_ns', end['ns']) < first_pcm:
                    after_terminal.append(diff_seconds(first_pcm, end.get('terminal_wire_ns', end['ns'])))
        voice[route] = {'requested': len(requested), 'authorized': sum(row['route'] == route for row in kinds['voice_authorized']),
                        'verified_pcm': len(received), 'crossed_terminal': sum(m['crossed_terminal'] for _, m in received),
                        'pcm_observed_near_grant': len(near_grant), 'first_pcm_after_terminal': len(after_terminal),
                        'grant_to_first_candidate_pcm_s': percentiles(near_grant),
                        'terminal_to_first_candidate_pcm_s': percentiles(after_terminal),
                        'request_to_pcm_s': percentiles(diff_seconds(wire_time(voice_first[v['voice']][0]), v['ns'])
                                                      for v in requested if v['voice'] in voice_first),
                        'authorization_to_pcm_s': percentiles(diff_seconds(wire_time(p), m['authorization_ns']) for p, m in received)}
    rejected = Counter(row['reason'] for row in kinds['assessment'] if not row['accepted'])
    connected = {row['socket']: row for row in kinds['setup_complete']}
    starts = {row['socket']: row for row in kinds['connect_start']}
    resumed = {row['socket'] for row in raw.get('setups', ()) if row['socket'] in connected and
               row['options'].get('sessionResumption', {}).get('handle_present')}
    token_data = [row['fields'] for row in kinds['usage']]
    prompt = [fields['promptTokenCount'] for fields in token_data if 'promptTokenCount' in fields]
    latest_prompt, reductions = {}, []
    for row in kinds['usage']:
        current = row['fields'].get('promptTokenCount')
        if current is None:
            continue
        previous = latest_prompt.get(row['socket'])
        if previous and current < previous - max(512, previous // 10):
            reductions.append(row)
        latest_prompt[row['socket']] = current
    failures_by_context = Counter()
    by_age, by_recent_reduction, by_update = Counter(), Counter(), Counter()
    prompt_by_socket = {}
    recent_reduction, last_update = {}, {}
    reduction_ids = {id(row) for row in reductions}
    for row in raw['events']:
        socket = row.get('socket')
        if id(row) in reduction_ids:
            recent_reduction[socket] = row['ns']
        if row['kind'] == 'context_update':
            last_update[socket] = row['ns']
        if row['kind'] == 'usage' and 'promptTokenCount' in row['fields']:
            prompt_by_socket[socket] = row['fields']['promptTokenCount']
        if row['kind'] in ('assessment', 'stall'):
            size = prompt_by_socket.get(socket)
            bucket = 'unknown' if size is None else '<8192' if size < 8192 else '8192–16383' if size < 16384 else '>=16384'
            outcome = ('stall' if row['kind'] == 'stall' else 'rejected' if not row['accepted'] else
                       'correct' if row['expected'] == row['label'] else 'wrong')
            failures_by_context[bucket + ':' + outcome] += 1
            started = connected.get(socket)
            if started:
                age = diff_seconds(row['ns'], started['ns'])
                age_bucket = '<60s' if age < 60 else '60–119s' if age < 120 else '>=120s'
                by_age[age_bucket + ':' + outcome] += 1
            by_recent_reduction[('within_10s:' if row['ns']-recent_reduction.get(socket, -100*SECOND) <= 10*SECOND
                                else 'other:') + outcome] += 1
            by_update[('within_10s:' if row['ns']-last_update.get(socket, -100*SECOND) <= 10*SECOND else 'other:') + outcome] += 1
    first_protocol_pcm = [row for row in kinds['pcm'] if generation(row) not in last_ack]
    turn_complete_wire = {(generation(row), row['wire_ns']) for row in kinds['turnComplete'] if 'wire_ns' in row}
    terminal_by_audio = defaultdict(list)
    for key, at in last_ack.items():
        end = terminals.get(key)
        if end and end.get('terminal_wire_ns', end['ns']) >= at:
            label = 'unrequested_pcm_in_turn' if key in unrequested_generations else 'no_unrequested_pcm_in_turn'
            terminal_by_audio[label].append(diff_seconds(end.get('terminal_wire_ns', end['ns']), at))
    return {
        'case': raw['case'], 'repetition': raw['repetition'], 'profile': raw['profile'], 'duration_s': raw['duration_s'],
        'seed': raw.get('seed'), 'parallel_jobs': raw.get('parallel_jobs'),
        'settings': recording, 'continuous': duration-.1 <= raw['duration_s'] <= duration+3 and not kinds['clock_gap'] and not kinds['lab_exception'],
        'setup_observed': any(row['socket'].startswith('observer-') for row in kinds['setup_complete']),
        'quality': {'episodes': recording['episodes'], 'valid_episodes': len(valid_episodes),
                    'correct_episodes': len(first), 'missing_episodes': sorted(set(range(recording['episodes']))-valid_episodes),
                    'wrong_or_missing_episodes': sorted(set(range(recording['episodes']))-set(first)),
                    'accepted': len(accepted), 'correct': len(exact),
                    'accuracy': len(exact)/len(accepted) if accepted else None,
                    'off_task_episodes': len(off_expected), 'off_task_detected': len(off_detected),
                    'false_off_task_assessments': off_false, 'rejected': dict(rejected),
                    'tool_reference_categories': dict(Counter(r['reference_category'] for r in kinds['tool_call'])),
                    'temporal_only_assessments': sum(r['source'] == 'temporal' for r in accepted),
                    'expected_observed': Counter(f'{row["expected"]} -> {row["label"]}' for row in accepted)},
        'latency_s': {
            'scene_to_correct': percentiles(first.values()),
            'capture_to_assessment': percentiles(diff_seconds(row['ns'], row['captured_ns']) for row in accepted if row['captured_ns'] is not None),
            'all_linked_response_age': percentiles(diff_seconds(r['ns'], r['input_ns']) for r in kinds['assessment'] if r['input_ns'] is not None),
            'send_to_assessment': percentiles(diff_seconds(row['ns'], row['send_ns']) for row in accepted
                                             if row['send_ns'] is not None and row['ns'] >= row['send_ns']),
            'tool_call_to_ack': percentiles(diff_seconds(row['ns'], first_calls[call])
                                           for row in kinds['tool_ack'] for call in row['calls'] if call in first_calls),
            'ack_to_terminal': percentiles(ack_terminal),
            'assessment_interval': percentiles(diff_seconds(b['ns'], a['ns']) for a,b in zip(accepted, accepted[1:])),
            'tagging': percentiles(row['duration_ns']/SECOND for row in kinds['jpeg_tag']),
            'video_slot_delay': percentiles(row['delay_ns']/SECOND for row in kinds['video']),
            'observer_setup': percentiles(diff_seconds(r['ns'], starts[key]['ns']) for key,r in connected.items() if key.startswith('observer-')),
            'speaker_setup': percentiles(diff_seconds(r['ns'], starts[key]['ns']) for key,r in connected.items() if key.startswith('speaker-')),
        },
        'voice': voice, 'pcm': dict(pcm_totals),
        'ack_to_terminal_by_pcm_s': {label: percentiles(times) for label,times in terminal_by_audio.items()},
        'protocol': {'calls': len(kinds['tool_call']), 'ack_after_same_turn_terminal': ack_after_terminal,
                     'turn_complete_in_progress': sum(row['status'] == 'IN_PROGRESS' and
                         (generation(row), row.get('wire_ns')) in turn_complete_wire for row in kinds['interaction_status']),
                     'cancelled_tools': len(kinds['tool_cancel']), 'stalls': len(kinds['stall']),
                     'new_sockets': len(starts), 'reconnects': sum(r['socket'].split('-')[-1] != '1' for r in kinds['connect_start']),
                     'planned_reconnects': sum(r['reason'] in ('fresh_scene','paired_reconnect') for r in kinds['recovery']),
                     'resumed': len(resumed),
                     'resumed_with_valid_assessment': len({row['socket'] for row in accepted} & resumed),
                     'setup_failures': len(kinds['setup_failed']), 'go_away': len(kinds['go_away']),
                     'pcm_chunks_in_generation_without_ack': len(first_protocol_pcm),
                     'generation_ends': len(kinds['local_idle']),
                     'completion_without_assessment': len(set(terminals) - {generation(row) for row in accepted}),
                     'voice_window_assessments': sum(any(a <= row['ns'] <= b for a,b in voice_intervals) for row in accepted),
                     'voice_window_video_frames': sum(any(a <= row['ns'] <= b for a,b in voice_intervals) for row in kinds['video']),
                     'voice_window_seconds': sum(diff_seconds(b, a) for a,b in merged_voice_intervals),
                     'tool_repeated_ids': len(kinds['tool_call'])-len(first_calls),
                     'video_sent': len(kinds['video']), 'video_sent_during_busy': sum(row['busy'] for row in kinds['video']),
                     'video_suppressed': dict(Counter(row['reason'] for row in kinds['frame_suppressed'])),
                     'context_updates': len(kinds['context_update'])},
        'traffic': {'out_bytes': sum(row['bytes'] for kind in ('setup_sent','explicit','video','tool_ack','context_update') for row in kinds[kind]),
                    'in_bytes': sum(row['bytes'] for row in kinds['receive']),
                    'per_socket_in_bytes': dict(Counter({key: sum(r['bytes'] for r in kinds['receive'] if r['socket']==key) for key in starts})),
                    'per_role_out_bytes': {role: sum(r['bytes'] for k in ('setup_sent','explicit','video','tool_ack','context_update')
                                                        for r in kinds[k] if r['socket'].startswith(role)) for role in ('observer','speaker')}},
        'context': {'usage_events': len(token_data), 'prompt_peak': max(prompt, default=None),
                    'prompt_mean': round(fmean(prompt), 1) if prompt else None,
                    'observed_reductions': len(reductions), 'acceptance_vs_latest_reported_prompt': dict(failures_by_context),
                    'outcome_by_socket_age': dict(by_age), 'outcome_near_prompt_reduction': dict(by_recent_reduction),
                    'outcome_near_context_update': dict(by_update),
                    'last_provider_snapshot': token_data[-1] if token_data else None},
        'quota': quota_summary(raw, kinds, first, valid_episodes, quota_tpm),
        'local_process': {'shared_jobs': raw.get('parallel_jobs'), 'sample_count': len(kinds['process_sample']),
                          'peak_sampled_working_set_bytes': max((r['working_set_bytes'] for r in kinds['process_sample']), default=None),
                          'cpu_ns_through_last_sample': max((r['cpu_ns'] for r in kinds['process_sample']), default=None)},
        'errors': {kind: kinds[kind] for kind in ERROR_KINDS if kinds[kind]},
    }


def write_reports(inputs, output, quota_tpm=65_000):
    trials = [json.loads(path.read_text(encoding='utf-8')) for directory in inputs for path in sorted(directory.glob('*.json'))
              if not path.name.startswith('plan-')]
    summaries = [summarize(trial, quota_tpm) for trial in trials]
    output.mkdir(parents=True, exist_ok=True)
    (output/'summary.json').write_text(json.dumps(summaries, ensure_ascii=False, indent=2), encoding='utf-8')
    rows = []
    for row in summaries:
        base = {key: row[key] for key in ('case','repetition','profile','seed','parallel_jobs','duration_s','continuous','setup_observed')}
        base.update({key: value for key, value in row['quality'].items() if isinstance(value,(int,float)) or value is None})
        for name, values in row['latency_s'].items():
            base.update({f'{name}_{key}': values[key] for key in ('p50','p95','p99','n')})
        base.update({key: row['protocol'][key] for key in ('stalls','reconnects','video_sent','tool_repeated_ids')})
        base.update({f'pcm_{key}': row['pcm'].get(key,0) for key in ('unrequested_chunks','unrequested_bytes','unrequested_seconds','ambiguous_chunks')})
        base.update({key: row['traffic'][key] for key in ('in_bytes','out_bytes')})
        base['prompt_input_proxy_peak_60s'] = row['quota']['proxy_peak_60s']
        base['quota_arm'] = row['quota']['arm']
        base['prompt_input_combined_proxy_peak_60s'] = row['quota']['combined_proxy_peak_60s']
        base['rate_or_quota_diagnostic_events'] = sum(row['quota']['diagnostics'].values())
        for mode, info in row['voice'].items():
            base.update({f'{mode}_{key}': info[key] for key in ('requested','verified_pcm','crossed_terminal',
                                                              'pcm_observed_near_grant','first_pcm_after_terminal')})
        rows.append(base)
    if rows:
        with (output/'summary.csv').open('w', encoding='utf-8', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    timelines = []
    categories = {'local_active','tool_call','tool_ack','tool_cancel','assessment','generationComplete','turnComplete',
                  'interaction_status','interrupted','local_idle','stall','recovery','close','socket_end','setup_complete','pcm',
                  'voice_requested','voice_authorized','voice_transcript_match','context_update','usage',*ERROR_KINDS}
    quota_windows = []
    for trial, summary in zip(trials, summaries):
        events = trial['events']
        started = datetime.fromisoformat(trial['started_utc'])
        for sample in quota_window_samples(trial):
            quota_windows.append({'case': trial['case'], 'profile': trial['profile'], 'repetition': trial['repetition'],
                                  'seed': trial.get('seed'), 'quota_arm': trial.get('quota_arm'), 'started_utc': trial['started_utc'],
                                  'approx_event_utc': (started + timedelta(microseconds=sample['ns']//1000)).isoformat(),
                                  **sample})
        incidents = [(r, 'stall') for r in events if r['kind']=='stall']
        incidents += [(r, r.get('reason_category') or r['kind']) for r in events if r['kind'] in ERROR_KINDS][:6]
        silent_acks = {generation(r): r['ns'] for r in events if r['kind']=='tool_ack' and
                       all(not outcome.get('speak') for outcome in r['outcomes'])}
        incidents += [(r, 'pcm_after_silent_ack') for r in events if r['kind']=='pcm' and
                      generation(r) in silent_acks and silent_acks[generation(r)] <= wire_time(r)][:2]
        incidents += [(r, r['reason']) for r in events if r['kind']=='assessment' and r['reason'] in ('repeated_ref','expired_ref','repeated_call_id')][:4]
        incidents += [(r, 'voice_after_terminal') for r in events if r['kind']=='voice_transcript_match' and r['crossed_terminal']][:4]
        missing = set(summary['quality']['missing_episodes'])
        incidents += [(r, 'missing_scene') for r in events if r['kind']=='scene' and r['episode'] in missing][:3]
        if trial['profile'] == 'single-request':
            terminal_events = [r for r in events if r['kind']=='local_idle']
            pcm_after = next((r for r in events if r['kind']=='pcm' and terminal_events and
                              wire_time(r) > terminal_events[0].get('terminal_wire_ns', terminal_events[0]['ns'])), None)
            if pcm_after:
                incidents.append((pcm_after, 'pcm_after_terminal_without_new_input'))
        for incident, reason in incidents[:12]:
            before = incident['ns'] - 9*SECOND
            after = incident['ns'] + (trial['effective']['scene_seconds'] if reason == 'missing_scene' else 7)*SECOND
            timelines.append({'case': trial['case'], 'profile': trial['profile'], 'repetition':trial['repetition'], 'seed': trial.get('seed'),
                              'incident':reason,'anchor_ns':incident['ns'], 'episode': incident.get('episode'),
                              'events':[r for r in events if r['kind'] in categories and
                                        before <= r['ns'] < after]})
    (output/'failure-timelines.json').write_text(json.dumps(timelines, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    if quota_windows:
        with (output/'quota-windows.csv').open('w', encoding='utf-8', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(quota_windows[0]))
            writer.writeheader()
            writer.writerows(quota_windows)
    return summaries


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', nargs='+', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--quota-tpm', type=int, default=65_000)
    args = parser.parse_args()
    if args.quota_tpm <= 0:
        parser.error('--quota-tpm must be positive')
    print('Summarized trials:', len(write_reports(args.input, args.output, args.quota_tpm)))
