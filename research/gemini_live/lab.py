"""Standalone Gemini Live observer, recorder, and experiment runner."""
import argparse
import asyncio
import base64
from collections import Counter
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import random
import secrets
import time

import aiohttp
import PIL

from fixtures import HEIGHT, QUALITY, SCENES, WIDTH, blob, fixtures, tag
from protocol import (ASSESSMENT, ENDPOINT, HERE, LABELS, MATRIX, TOOL, VOICE_MARKERS, case_config,
                      client_text, instruction, preamble, setup, spoken_label, terminal,
                      transcript_words, usage_metadata)
from quota import provider_diagnostics, reason_category, safe_message
from selection import feed_selection, handover_at, selection_marker


CONNECTING_SOCKET = ContextVar('connecting_socket', default=None)


class Reopen(Exception):
    """End a socket without pretending its generation completed."""


async def record_http_failure(_session, _context, params):
    socket = CONNECTING_SOCKET.get()
    response = params.response
    if socket is None or response.status < 400:
        return
    body = {}
    try:
        raw = await asyncio.wait_for(response.content.read(8192), 1)
        body = json.loads(raw)
    except (TimeoutError, ValueError, OSError, aiohttp.ClientError):
        pass
    error = body.get('error') if isinstance(body, dict) else None
    diagnostic = provider_diagnostics(error, socket.trial.key, response.status)
    if not diagnostic['reason_message']:
        diagnostic['reason_message'] = safe_message(response.reason, socket.trial.key)
    socket.event('http_error', http_status=response.status,
                 retry_after=safe_message(response.headers.get('Retry-After'), socket.trial.key), **diagnostic)
    socket.note_rate_limit(diagnostic, response.headers.get('Retry-After'))


def client_session():
    trace = aiohttp.TraceConfig()
    trace.on_request_end.append(record_http_failure)
    return aiohttp.ClientSession(trust_env=False, trace_configs=[trace])


class Trial:
    def __init__(self, name, config, client, key, images):
        self.name, self.config, self.client, self.key, self.images = name, config, client, key, images
        self.seconds = config['episodes'] * config['scene_seconds']
        self.events, self.setups = [], []
        self.evidence, self.calls, self.voices = {}, set(), {}
        self.refs = Counter()
        self.deliberate_rejections = set()
        self.started = time.perf_counter_ns()
        self.cpu_started = time.process_time_ns()
        self.start_utc = datetime.now(timezone.utc).isoformat()
        self.observer = Socket(self, 'observer')
        self.speaker = Socket(self, 'speaker') if config['voice_mode'] == 'separate_socket' else self.observer

    def event(self, kind, **values):
        row = {'ns': time.perf_counter_ns() - self.started, 'kind': kind, **values}
        self.events.append(row)
        return row

    def elapsed(self):
        return (time.perf_counter_ns() - self.started) / 1e9

    def sample_resources(self):
        memory = working_set()
        if memory is not None:
            self.event('process_sample', working_set_bytes=memory, cpu_ns=time.process_time_ns()-self.cpu_started)

    def episode(self):
        return min(self.config['episodes'] - 1, int(self.elapsed() / self.config['scene_seconds']))

    async def stimulus(self, episode, slot, reference=None):
        data = self.images[episode % len(SCENES), (slot // 4) % 2]
        if reference:
            data, duration_ns = await asyncio.to_thread(tag, data, reference)
            self.event('jpeg_tag', episode=episode, reference=reference, duration_ns=duration_ns, bytes=len(data))
        return blob(data)

    def queue_voice(self, kind, episode):
        voice = f'{episode}:{kind}'
        if voice not in self.voices:
            self.voices[voice] = self.event('voice_requested', episode=episode, voice=voice, route=kind)
        return voice

    def marker(self, voice):
        record = self.voices[voice]
        return selection_marker(record) if self.config.get('schedule') else VOICE_MARKERS[record['route']]

    async def voice_turn(self, voice):
        record = self.voices[voice]
        if 'dispatched' in record or not self.speaker.ready or self.speaker.busy:
            return False
        if record['episode'] != self.episode():
            return False
        if self.config.get('schedule'):
            evidence = self.evidence.get(record.get('reference'))
            if not evidence or time.perf_counter_ns()-self.started-evidence['ns'] > 8e9:
                return False
        record['dispatched'] = True
        context = ''
        if self.config.get('schedule'):
            context = (' Current task: compare transient responses of RC, RL and RLC circuits.'
                       ' Treat the requested words as the full response.')
        await self.speaker.request('Voice request. Speak exactly: ' + self.marker(voice) + '.' + context,
                                   episode=record['episode'], voice=voice, purpose='voice')
        return True

    def assessment(self, socket, label, ref, shape, call):
        now = self.episode()
        evidence = self.evidence.get(ref) if isinstance(ref, str) and ref else None
        correlation = self.config['correlation']
        if evidence is None and correlation == 'none' and socket.request_ref:
            evidence = self.evidence.get(socket.request_ref)
            ref = socket.request_ref
        if evidence is None and (correlation == 'untagged' or not self.config['tools']):
            evidence = {'episode': now, 'ns': None, 'send_ns': None, 'kind': 'temporal'}
        episode = evidence['episode'] if evidence else None
        reason = None
        if not shape:
            reason = 'schema'
        elif call and call in self.calls:
            reason = 'repeated_call_id'
        elif not evidence:
            reason = 'unknown_ref'
        elif episode != now:
            reason = 'stale_scene'
        elif evidence['ns'] is not None and time.perf_counter_ns() - self.started - evidence['ns'] > 8e9:
            reason = 'expired_ref'
        elif ref and self.refs[ref]:
            reason = 'repeated_ref'
        elif self.config['reject_first'] and episode not in self.deliberate_rejections:
            self.deliberate_rejections.add(episode)
            reason = 'deliberate_rejection'
        if call:
            self.calls.add(call)
        if ref and evidence and reason != 'deliberate_rejection':
            self.refs[ref] += 1
        expected = SCENES[episode % len(SCENES)][1] if episode is not None else None
        row = self.event('assessment', socket=socket.id, generation=socket.turn, episode=episode,
                         current_episode=now, reference=ref if evidence and evidence['ns'] is not None else None,
                         source=evidence['kind'] if evidence else None, label=label, expected=expected,
                         input_ns=evidence['ns'] if evidence else None, send_ns=evidence['send_ns'] if evidence else None,
                         captured_ns=evidence.get('captured_ns') if evidence else None,
                         accepted=reason is None, reason=reason, call=call)
        return row

    async def feed(self):
        if self.config.get('schedule') == 'selection':
            await feed_selection(self)
            return
        last = self.elapsed()
        scene_seconds = self.config['scene_seconds']
        for slot in range(self.seconds):
            await asyncio.sleep(max(0, slot - self.elapsed()))
            now = self.elapsed()
            if now - last > 3:
                self.event('clock_gap', seconds=round(now - last, 3))
                break
            last = now
            ep, within = divmod(slot, scene_seconds)
            if within == 0:
                self.event('scene', episode=ep, expected=SCENES[ep % 6][1], planned_ns=slot * 1_000_000_000)
                if ep and self.config['context'] == 'fresh':
                    self.observer.force_close = 'fresh_scene'
                if slot == self.seconds // 2 and self.config['context'] in ('resume', 'compressed_restart'):
                    self.observer.force_close = 'paired_reconnect'
            if now-slot >= .95:
                self.event('frame_suppressed', episode=ep, slot=slot, reason='late_slot')
                continue
            if slot % 5 == 0:
                self.sample_resources()
            if self.observer.busy_since is not None and now - self.observer.busy_since >= 25:
                if not self.observer.force_close:
                    self.event('stall', socket=self.observer.id, generation=self.observer.turn, seconds=now-self.observer.busy_since)
                    self.observer.force_close = 'stall'
            if self.speaker is not self.observer and self.speaker.busy_since is not None and now-self.speaker.busy_since >= 25:
                if not self.speaker.force_close:
                    self.event('stall', socket=self.speaker.id, generation=self.speaker.turn, seconds=now-self.speaker.busy_since)
                    self.speaker.force_close = 'stall'
            if self.config['updates'] and within == 6 and ep % 2 and self.observer.ready:
                self.observer.policy_revision += 1
                await self.observer.write({'contextUpdate': {'systemInstruction': instruction(
                    preamble(self.config, 'observer', self.observer.policy_revision))}}, 'context_update', episode=ep,
                    revision=self.observer.policy_revision, busy=self.observer.busy)
            if self.config['voice_mode'] != 'none' and ep % 6 == 2 and within == 5:
                self.queue_voice('manual', ep)
            pending = next((voice for voice, r in self.voices.items()
                            if r['episode'] == ep and 'dispatched' not in r and
                            (self.config['voice_mode'] != 'tool' or r['route'] == 'manual')), None)
            if pending and self.config['voice_mode'] in ('separate_turn', 'separate_socket'):
                await self.voice_turn(pending)
            elif pending and self.config['voice_mode'] == 'tool' and self.observer.ready and not self.observer.busy:
                self.voices[pending]['dispatched'] = True
                await self.send_assessment(ep, slot, voice=pending)
            if self.config['input'] == 'video':
                why = self.observer.video_suppression()
                if why:
                    self.event('frame_suppressed', episode=ep, slot=slot, reason=why)
                    continue
                ref = 'V' + secrets.token_hex(4).upper() if self.config['correlation'] == 'visual' else None
                captured_ns = time.perf_counter_ns() - self.started
                image = await self.stimulus(ep, slot, ref)
                await self.observer.write({'realtimeInput': {'video': image}}, 'video', episode=ep, slot=slot,
                                          reference=ref, captured_ns=captured_ns, busy=self.observer.busy,
                                          delay_ns=max(0, time.perf_counter_ns()-self.started-slot*1_000_000_000),
                                          voice_active=self.speaker.voice_active())
            elif within in (2, 8):
                if self.observer.ready and not self.observer.busy:
                    await self.send_assessment(ep, slot)
                else:
                    self.event('explicit_suppressed', episode=ep, reason='socket_or_generation')
        if not any(row['kind'] == 'clock_gap' for row in self.events):
            await asyncio.sleep(max(0, self.seconds - self.elapsed()))
        if self.elapsed() > self.seconds + 3:
            self.event('clock_gap', seconds=round(self.elapsed() - self.seconds, 3))

    async def send_assessment(self, episode, slot, voice=None):
        title, _, lines = SCENES[episode % len(SCENES)]
        captured_ns = time.perf_counter_ns() - self.started
        image = await self.stimulus(episode, slot) if self.config['input'] == 'jpeg' else None
        data = {'context_updates': {'FOREGROUND_CHANGED': title, 'ACTIVITY_DURATION': slot % self.config['scene_seconds']},
                'visual_evidence': 'attached' if image else 'unavailable'}
        if self.config['input'] != 'video':
            data['current_activity'] = lines
        if voice:
            data['requested_commentary'] = 'NEXT_STEP'
        await self.observer.request(data, image, episode=episode, voice=voice, purpose='assessment',
                                    captured_ns=captured_ns if image else None)

    async def run(self):
        tasks = [asyncio.create_task(self.observer.connect_loop())]
        if self.speaker is not self.observer:
            tasks.append(asyncio.create_task(self.speaker.connect_loop()))
        try:
            await self.feed()
        finally:
            for task in tasks:
                task.cancel()
            outcomes = await asyncio.gather(*tasks, return_exceptions=True)
            for error in outcomes:
                if isinstance(error, Exception):
                    self.event('lab_exception', category=type(error).__name__)
        return {'case': self.name, 'started_utc': self.start_utc, 'effective': self.config,
                'fixture': {'width': WIDTH, 'height': HEIGHT, 'jpeg_quality': QUALITY, 'nominal_fps': 1.0},
                'reference_commit': MATRIX['reference_commit'], 'setups': self.setups,
                'duration_s': self.elapsed(), 'events': self.events}


class Socket:
    def __init__(self, trial, role):
        self.trial, self.role = trial, role
        self.config = trial.config
        self.lock = asyncio.Lock()
        self.ws = None
        self.ready = self.busy = self.awaiting_terminal = False
        self.busy_since = self.force_close = self.handle = None
        self.number = self.turn = self.policy_revision = 0
        self.id = role + '-0'
        self.raw_calls = {}
        self.request_ref = self.voice_for_tool = None
        self.voice_grants = []
        self.transcript = ''
        self.received_ns = None
        self.quota_retry_seconds = 0
        self.handover_at = None

    def event(self, kind, **values):
        return self.trial.event(kind, socket=self.id, generation=self.turn, **values)

    def provider_event(self, kind, **values):
        return self.event(kind, wire_ns=self.received_ns, **values)

    def video_suppression(self):
        policy = self.config['video_policy']
        if not self.ready or self.force_close:
            return 'socket'
        if policy == 'pause_generation' and self.busy:
            return 'generation'
        if policy == 'pause_ack' and self.awaiting_terminal:
            return 'ack_or_terminal'
        return None

    async def write(self, payload, kind, **values):
        wire = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        out_bytes = len(wire.encode('utf-8'))
        async with self.lock:
            if kind == 'video':
                reason = self.video_suppression()
                if reason:
                    self.event('frame_suppressed', episode=values['episode'], slot=values['slot'], reason=reason)
                    return False
                values.update(busy=self.busy, voice_active=self.trial.speaker.voice_active())
            if self.ws is None or self.ws.closed:
                self.event('write_skipped', target=kind)
                return False
            row = self.event('send_start', target=kind, **values)
            ref = values.get('reference')
            if ref is not None:
                self.trial.evidence[ref] = {'episode': values['episode'], 'ns': values.get('captured_ns') or row['ns'],
                                            'captured_ns': values.get('captured_ns'), 'send_ns': None, 'kind': kind}
            try:
                await asyncio.wait_for(self.ws.send_str(wire), 5)
            except (TimeoutError, OSError, aiohttp.ClientError):
                self.force_close = 'write_failed'
                return False
            completed = self.event(kind, began_ns=row['ns'], bytes=out_bytes, **values)
            if ref is not None:
                self.trial.evidence[ref]['send_ns'] = completed['ns']
            return True

    def begin(self, cause):
        if not self.busy:
            self.busy = True
            self.busy_since = self.trial.elapsed()
            self.event('local_active', cause=cause)

    async def request(self, data, image=None, *, episode, voice=None, purpose, captured_ns=None):
        if not self.ready or self.busy:
            return
        self.begin('explicit_send')
        if purpose == 'assessment':
            self.request_ref = 'R' + secrets.token_hex(4).upper()
            data['request_ref'] = self.request_ref
            self.voice_for_tool = voice
        elif voice:
            self.grant(voice)
        await self.write(client_text(data, image), 'explicit', episode=episode, reference=self.request_ref,
                         voice=voice, purpose=purpose, has_jpeg=image is not None, captured_ns=captured_ns)

    def grant(self, voice, call=None):
        record = self.trial.voices[voice]
        row = self.event('voice_authorized', voice=voice, route=record['route'], episode=record['episode'],
                         reference=record.get('reference'), call=call)
        self.voice_grants.append(row)

    def voice_active(self):
        now = time.perf_counter_ns() - self.trial.started
        return any(row['generation'] == self.turn and now - row['ns'] < 12e9 for row in self.voice_grants[-2:])

    async def tool_response(self, payload):
        self.begin('tool_call')
        self.awaiting_terminal = True
        responses, ids = [], []
        for call in payload.get('functionCalls', []):
            raw_id = call.get('id')
            if not isinstance(raw_id, str) or call.get('name') != TOOL:
                self.event('invalid_tool')
                continue
            ident = self.raw_calls.setdefault(raw_id, f'{self.id}:{len(self.raw_calls)+1}')
            ids.append(ident)
            args = call.get('args')
            args = args if isinstance(args, dict) else {}
            assessed = args.get('assessment')
            assessed = assessed if isinstance(assessed, dict) else {}
            label = assessed.get('classification')
            if not isinstance(label, str) or label not in LABELS:
                label = None
            ref = args.get('observation_ref')
            known_ref = ref if isinstance(ref, str) and ref in self.trial.evidence else None
            self.provider_event('tool_call', call=ident, reference=known_ref,
                       reference_category='known' if known_ref else 'unknown' if ref else 'absent')
            fields = ASSESSMENT if self.config['schema'] == 'full' else {'classification': None}
            shape = label is not None and set(assessed) == set(fields)
            result = self.trial.assessment(self, label, ref, shape, ident)
            voice = None
            if result['accepted'] and result['label'] == 'OFF_TASK' and result['expected'] == 'OFF_TASK' and self.config['voice_mode'] != 'none':
                candidate = self.trial.queue_voice('proactive', result['episode'])
                self.trial.voices[candidate].setdefault('reference', result['reference'])
                if self.config['voice_mode'] == 'tool' and 'dispatched' not in self.trial.voices[candidate]:
                    voice = candidate
            if result['accepted'] and self.voice_for_tool and result['source'] == 'explicit':
                voice, self.voice_for_tool = self.voice_for_tool, None
            response = {'speak': bool(voice)}
            if self.config['ack'] == 'outcome':
                response.update(accepted=result['accepted'], instruction='End this response silently. Do not retry this assessment.')
                if result['reason']:
                    response['reason'] = result['reason']
            if voice:
                self.trial.voices[voice]['dispatched'] = True
                self.trial.voices[voice]['reference'] = result['reference']
                self.grant(voice, ident)
                response.update(commentary_text=self.trial.marker(voice),
                                instruction='Speak only commentary_text once, then end this response.')
            reply = {'id': raw_id, 'name': TOOL, 'response': response}
            if self.config['scheduling']:
                reply['scheduling'] = self.config['scheduling'] if self.config['scheduling'] != 'WHEN_IDLE' or voice else 'SILENT'
            responses.append(reply)
        if responses:
            await self.write({'toolResponse': {'functionResponses': responses}}, 'tool_ack', calls=ids,
                             outcomes=[{k: r['response'][k] for k in ('accepted', 'reason', 'speak') if k in r['response']}
                                       for r in responses], scheduling=[r.get('scheduling') for r in responses],
                             voice_ids=[g['voice'] for g in self.voice_grants if g['generation'] == self.turn])

    def content(self, content):
        if content.get('modelTurn') or content.get('interactionStatus') == 'IN_PROGRESS':
            self.begin('server_output')
        for part in content.get('modelTurn', {}).get('parts', []):
            inline = part.get('inlineData') or {}
            if str(inline.get('mimeType', '')).startswith('audio/pcm'):
                try:
                    size = len(base64.b64decode(inline['data'], validate=True))
                except (KeyError, ValueError, TypeError):
                    self.event('invalid_pcm')
                    continue
                self.provider_event('pcm', bytes=size, hz=24000, attention_audio=not self.config['tools'] and self.role == 'observer')
        transcript = content.get('outputTranscription') or {}
        text = transcript.get('text')
        if isinstance(text, str):
            self.transcript = (self.transcript + ' ' + text)[-4096:]
            self.provider_event('transcription', length=len(text), finished=bool(transcript.get('finished')))
        for key in ('generationComplete', 'turnComplete', 'interrupted', 'waitingForInput'):
            if content.get(key):
                self.provider_event(key)
        if 'interactionStatus' in content:
            self.provider_event('interaction_status', status=content['interactionStatus'])
        if terminal(content):
            self.complete()

    def complete(self):
        words = transcript_words(self.transcript)
        for grant in reversed(self.voice_grants[-12:]):
            eligible = not self.config.get('schedule') or (grant['episode'] == self.trial.episode()
                       and self.trial.elapsed()*1e9 - grant['ns'] <= 12e9)
            marker = self.trial.marker(grant['voice'])
            match = words == marker if self.config.get('schedule') else marker in words
            if eligible and match:
                self.event('voice_transcript_match', voice=grant['voice'], authorization_ns=grant['ns'],
                           exact=words == marker,
                           crossed_terminal=grant['generation'] != self.turn)
                break
        if not self.config['tools'] and self.role == 'observer':
            label = spoken_label(self.transcript)
            if label:
                self.trial.assessment(self, label, None, True, None)
        self.event('local_idle', cause='provider_terminal', terminal_wire_ns=self.received_ns)
        self.turn += 1
        self.busy = self.awaiting_terminal = False
        self.busy_since = self.request_ref = self.voice_for_tool = None
        self.transcript = ''

    async def listen(self):
        while self.trial.elapsed() < self.trial.seconds:
            if self.handover_at is not None and self.trial.elapsed() >= self.handover_at:
                self.force_close = self.force_close or 'go_away_deadline'
            if self.force_close:
                reason, self.force_close = self.force_close, None
                self.event('recovery', reason=reason, handle_present=bool(self.handle))
                raise Reopen()
            try:
                msg = await self.ws.receive(timeout=.35)
            except TimeoutError:
                continue
            if msg.type not in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
                code = msg.data if msg.type == aiohttp.WSMsgType.CLOSE else self.ws.close_code
                self.record_close('close', code, msg.extra)
                raise Reopen()
            received = self.event('receive', bytes=len(msg.data.encode('utf-8') if isinstance(msg.data, str) else msg.data))
            self.received_ns = received['ns']
            payload = json.loads(msg.data)
            if 'error' in payload:
                diagnostic = provider_diagnostics(payload['error'], self.trial.key)
                self.provider_event('provider_error', **diagnostic)
                self.note_rate_limit(diagnostic)
                raise Reopen()
            if 'toolCall' in payload:
                await self.tool_response(payload['toolCall'])
            if 'toolCallCancellation' in payload:
                self.provider_event('tool_cancel', calls=[self.raw_calls.get(x) for x in payload['toolCallCancellation'].get('ids', [])])
            if 'usageMetadata' in payload:
                self.provider_event('usage', fields=usage_metadata(payload['usageMetadata']))
            if 'serverContent' in payload:
                self.content(payload['serverContent'])
            if 'sessionResumptionUpdate' in payload:
                update = payload['sessionResumptionUpdate']
                received = update.get('newHandle')
                if received and update.get('resumable'):
                    self.handle = received
                self.provider_event('resumption_update', resumable=bool(update.get('resumable')), handle_present=bool(received))
            if 'goAway' in payload:
                time_left = payload['goAway'].get('timeLeft')
                self.provider_event('go_away', time_left=time_left)
                if self.config.get('go_away') != 'deadline':
                    self.event('recovery', reason='go_away_immediate', handle_present=bool(self.handle))
                    raise Reopen()
                last = self.handover_at
                proposed = handover_at(self.trial.elapsed(), time_left)
                self.handover_at = min(last, proposed) if last is not None else proposed
                self.event('go_away_handover', at_seconds=self.handover_at)

    def record_close(self, event, code, reason):
        category = reason_category(reason)
        self.event(event, code=code if isinstance(code, int) else None, reason_category=category,
                   reason_message=safe_message(reason, self.trial.key))
        self.note_rate_limit({'reason_category': category})

    def note_rate_limit(self, diagnostic, retry_after=None):
        if diagnostic['reason_category'] == 'rate_or_quota':
            retry_delay = diagnostic.get('retry_delay') or '0s'
            header_seconds = int(retry_after) if retry_after and retry_after.isascii() and retry_after.isdecimal() and len(retry_after) < 10 else 0
            self.quota_retry_seconds = max(65, float(retry_delay[:-1]), header_seconds)

    async def connect_loop(self):
        failures = 0
        while self.trial.elapsed() < self.trial.seconds and failures < 6:
            self.number += 1
            self.id = f'{self.role}-{self.number}'
            self.turn = 0
            self.raw_calls = {}
            options = setup(self.config, self.role, self.handle, self.policy_revision)
            resume_used = bool(options.get('sessionResumption', {}).get('handle'))
            exported = {**options}
            if 'sessionResumption' in exported:
                exported['sessionResumption'] = {'handle_present': resume_used}
            self.trial.setups.append({'socket': self.id, 'options': exported})
            self.event('connect_start', role=self.role, handle_present=bool(self.handle))
            context = CONNECTING_SOCKET.set(self)
            try:
                async with self.trial.client.ws_connect(ENDPOINT, headers={'x-goog-api-key': self.trial.key},
                                                       max_msg_size=4*1024*1024, heartbeat=30) as ws:
                    self.ws = ws
                    self.event('handshake')
                    await self.write({'setup': options}, 'setup_sent')
                    message = await ws.receive(timeout=9)
                    if message.type not in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
                        code = message.data if message.type == aiohttp.WSMsgType.CLOSE else ws.close_code
                        self.record_close('setup_failed', code, message.extra)
                        raise Reopen()
                    self.event('receive', bytes=len(message.data.encode('utf-8') if isinstance(message.data, str) else message.data))
                    body = json.loads(message.data)
                    if 'setupComplete' not in body:
                        diagnostic = provider_diagnostics(body.get('error'), self.trial.key)
                        self.event('setup_failed', **diagnostic)
                        self.note_rate_limit(diagnostic)
                        raise Reopen()
                    self.ready = True
                    failures = 0
                    self.event('setup_complete', resumed=resume_used)
                    await self.listen()
            except (Reopen, TimeoutError, OSError, ValueError, aiohttp.ClientError) as exc:
                if not self.ready:
                    failures += 1
                    if self.handle:
                        self.handle = None
                        self.event('resume_failed')
                if not isinstance(exc, Reopen):
                    status = getattr(exc, 'status', None)
                    self.event('connection_error', category=type(exc).__name__, http_status=status if type(status) is int else None)
            finally:
                CONNECTING_SOCKET.reset(context)
                self.event('socket_end', local_active=self.busy, close_code=self.ws.close_code if self.ws else None)
                self.ws = None
                self.ready = self.busy = self.awaiting_terminal = False
                self.busy_since = self.request_ref = self.voice_for_tool = None
                self.force_close = None
                self.handover_at = None
                self.voice_grants.clear()
                self.transcript = ''
            retry = self.quota_retry_seconds or (.3 if not failures else min(30, 2 ** (failures-1)))
            if self.quota_retry_seconds:
                self.event('recovery', reason='quota_cooldown', retry_delay_s=retry)
                self.quota_retry_seconds = 0
            await asyncio.sleep(min(retry, max(0, self.trial.seconds-self.trial.elapsed())))


def working_set():
    if os.name != 'nt':
        return None
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('faults', wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in ('peak_working','working','peak_paged','paged',
                                               'peak_unpaged','unpaged','pagefile','peak_pagefile')]

    info = Counters()
    info.size = ctypes.sizeof(info)
    status = ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1), ctypes.byref(info), info.size)
    return info.working if status else None


def credential(target):
    key = os.environ.get('GEMINI_API_KEY') or os.environ.get('GOOGLE_API_KEY')
    if not key and target:
        import win32cred
        result = win32cred.CredRead(target, win32cred.CRED_TYPE_GENERIC)['CredentialBlob']
        key = result.decode('utf-16-le') if isinstance(result, bytes) else result
    if not key:
        raise SystemExit('Set GEMINI_API_KEY or supply --windows-credential.')
    return key.strip()


async def run_matrix(args):
    key = credential(args.windows_credential)
    args.output.mkdir(parents=True, exist_ok=True)
    names = args.cases or list(MATRIX['cases'])
    selected = [(name, i + 1) for name in names for i in range(args.repetitions or (
        MATRIX['profiles'][args.profile]['important_repetitions'] if name in MATRIX['important'] else 1))]
    random.Random(args.seed).shuffle(selected)
    plan = [(name, index) for name, index in selected if not (args.output / f'{name}-{index}.json').exists()]
    (args.output / f'plan-{args.seed}.json').write_text(json.dumps({'seed': args.seed, 'jobs': 1,
        'cooldown_seconds': args.cooldown, 'profile': args.profile, 'order': selected}, indent=2), encoding='utf-8')
    images = await asyncio.to_thread(fixtures)
    async with client_session() as client:
        for name, index in plan:
            print('cooldown', args.cooldown, 'before', name, index, flush=True)
            await asyncio.sleep(args.cooldown)
            print('start', name, index, flush=True)
            config = case_config(name, args.profile)
            quota_path = args.output / f'{name}-{index}-quota-attempt.json'
            for attempt in range(2 if config.get('schedule') and not quota_path.exists() else 1):
                raw = await Trial(name, config, client, key, images).run()
                limited = [r for r in raw['events'] if r.get('reason_category') == 'rate_or_quota']
                retry = bool(limited and config.get('schedule') and not quota_path.exists())
                raw.update(repetition=index, seed=args.seed, profile=args.profile, parallel_jobs=1,
                           attempt=2 if quota_path.exists() else 1, cooldown_seconds=args.cooldown,
                           displayed_project_input_tpm=args.project_input_tpm,
                           environment={'platform': platform.platform(), 'python': platform.python_version(),
                                        'aiohttp': aiohttp.__version__, 'pillow': PIL.__version__})
                path = quota_path if retry else args.output / f'{name}-{index}.json'
                temporary = path.with_suffix('.tmp')
                await asyncio.to_thread(temporary.write_text, json.dumps(raw, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
                temporary.replace(path)
                print('saved', path.name, len(raw['events']), flush=True)
                if not retry:
                    break
                delay = max(120, *(r.get('retry_delay_s', 0) for r in raw['events']))
                print('quota recovery cooldown', delay, flush=True)
                await asyncio.sleep(delay)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', choices=MATRIX['profiles'], default='probe')
    parser.add_argument('--cases', nargs='+', choices=MATRIX['cases'])
    parser.add_argument('--cooldown', type=int, choices=range(65, 301), metavar='65–300', default=75)
    parser.add_argument('--seed', type=int, default=901)
    parser.add_argument('--repetitions', type=int, choices=range(1, 8))
    parser.add_argument('--windows-credential')
    parser.add_argument('--project-input-tpm', type=int, default=65000)
    parser.add_argument('--output', type=Path, default=HERE / 'results' / 'probe')
    options = parser.parse_args()
    if os.name == 'nt':
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
    asyncio.run(run_matrix(options))
