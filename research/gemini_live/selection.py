"""Common scheduling and identifiers for the final architecture arms."""
import asyncio
import re
import secrets
import time

from fixtures import SCENES, blob, tag


CADENCE = {'frame_seconds': 1, 'static_seconds': 8, 'scene_grace_seconds': .850,
           'fallback_seconds': 6, 'handover_margin_seconds': 5}
WORDS = ('amber', 'birch', 'cobalt', 'delta', 'echo', 'fern', 'garnet', 'hazel', 'iris', 'jade')


def selection_marker(record):
    pair = divmod(record['episode'], len(WORDS))
    return ' '.join(('manual' if record['route'] == 'manual' else 'proactive', *(WORDS[i] for i in pair)))


def handover_at(now, time_left):
    if not isinstance(time_left, str) or not re.fullmatch(r'\d{1,9}(?:\.\d{1,9})?s', time_left):
        return now
    return now + max(0, float(time_left[:-1])-CADENCE['handover_margin_seconds'])


def fallback_due(now, scene_start, accepted_at, last_request, last_video):
    if accepted_at is None and last_request is None:
        return last_video is not None and now-max(last_video, scene_start) >= CADENCE['scene_grace_seconds']
    latest = max(t for t in (accepted_at, last_request) if t is not None)
    return now-latest >= CADENCE['fallback_seconds']


async def feed_selection(trial):
    observer = trial.observer
    scene_seconds = trial.config['scene_seconds']
    scene = -1
    slot = -1
    socket_id = None
    last_video = last_request = None
    last_pulse = trial.elapsed()
    while trial.elapsed() < trial.seconds:
        now = trial.elapsed()
        if now-last_pulse > 3:
            trial.event('clock_gap', seconds=now-last_pulse)
            return
        last_pulse = now
        episode = trial.episode()
        if episode != scene:
            scene = episode
            last_video = last_request = None
            trial.event('scene', episode=scene, expected=SCENES[scene % 6][1], planned_ns=scene*scene_seconds*1_000_000_000)
            if trial.config['voice_mode'] != 'none' and scene % 6 in (2, 4):
                trial.event('voice_opportunity', episode=scene, route='manual' if scene % 6 == 2 else 'proactive')
        if observer.id != socket_id:
            socket_id = observer.id
            last_video = None
        scene_start = scene*scene_seconds
        latest = next((row for row in reversed(trial.events) if row['kind']=='assessment' and
                       row['episode']==scene and row['accepted']), None)
        if trial.config['voice_mode'] != 'none' and scene % 6 == 2 and now-scene_start >= 5:
            trial.queue_voice('manual', scene)
        pending = next((voice for voice, row in trial.voices.items() if row['episode']==scene and 'dispatched' not in row), None)
        if pending and latest and trial.voices[pending]['route']=='manual':
            trial.voices[pending]['reference'] = latest['reference']
        for socket in {observer, trial.speaker}:
            if socket.busy_since is not None and now-socket.busy_since >= 25 and not socket.force_close:
                socket.event('stall', seconds=now-socket.busy_since)
                socket.force_close = 'stall'
        if int(now) > slot:
            slot = int(now)
            if last_video is None or now-last_video >= CADENCE['static_seconds']-.075:
                reason = observer.video_suppression()
                if reason:
                    trial.event('frame_suppressed', episode=scene, slot=slot, reason=reason)
                else:
                    ref = 'V'+secrets.token_hex(4).upper()
                    captured = time.perf_counter_ns()-trial.started
                    jpeg, latency = await asyncio.to_thread(tag, trial.images[scene % 6, 0], ref)
                    trial.event('jpeg_tag', episode=scene, reference=ref, duration_ns=latency, bytes=len(jpeg))
                    if await observer.write({'realtimeInput': {'video': blob(jpeg)}}, 'video', episode=scene, slot=slot,
                                            reference=ref, captured_ns=captured, busy=observer.busy,
                                            delay_ns=max(0, captured-slot*1_000_000_000), voice_active=trial.speaker.voice_active()):
                        last_video = trial.elapsed()
            else:
                trial.event('frame_suppressed', episode=scene, slot=slot, reason='unchanged')
            if slot % 5 == 0:
                trial.sample_resources()
        if observer.ready and not observer.busy and fallback_due(
                now, scene_start, latest['ns']/1e9 if latest else None, last_request, last_video):
            voice = pending if trial.config['voice_mode']=='tool' else None
            captured = time.perf_counter_ns()-trial.started
            data = {'request': 'Assess the current attached frame. Use request_ref exactly and call the assessment tool.'}
            if voice:
                data['requested_commentary'] = True
            await observer.request(data, blob(trial.images[scene % 6, 0]), episode=scene, voice=voice,
                                   purpose='assessment', captured_ns=captured)
            last_request = trial.elapsed()
        elif pending and latest and trial.config['voice_mode'] in ('separate_turn', 'separate_socket'):
            await trial.voice_turn(pending)
        await asyncio.sleep(.05)
