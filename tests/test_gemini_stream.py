import asyncio
import base64
import io
import time
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestServer
from PIL import Image

from activity_context import Frame
from gemini_live import REPORT, live_transport
from gemini_stream import AssessmentSchedule, Observation, Phase
from live_session import GenerationStalled, LiveSession
from context_stream import ContextStream, Stamp
from test_gemini_live import ASSESSMENT
from test_live_session import until


CONFIG = {'gemini_live_model': 'gemini-4-live', 'activity_allow_remote': True,
          'activity_send_remote_images': True, 'google_assistant_api_key': 'fixture',
          'live_analysis_seconds': 10}


def frame(colour):
    raw = io.BytesIO()
    Image.new('RGB', (640, 480), colour).save(raw, 'JPEG')
    return Frame(raw.getvalue(), colour.encode(), 640, 480, time.monotonic())


def facts(title):
    return {'application': 'editor.exe', 'window_title': title, 'activity_seconds': 1,
            'browser': None, 'media': None, 'user_apps': []}


class StreamingTests(unittest.IsolatedAsyncioTestCase):
    async def test_consecutive_explicit_assessments_have_new_ids_and_respect_mute(self):
        config = {**CONFIG, 'activity_send_remote_images': False, 'live_proactive': True}
        transport = live_transport(config)
        stream = ContextStream()
        stream.start('sprint', {})
        now = time.monotonic()
        transport.current = lambda stamp: stamp == stream.stamp
        transport.authorize_commentary = lambda *args: False
        transport.make_request = lambda data: stream.event('ASSESSMENT_REQUEST', data)
        transport._write = AsyncMock()
        await transport.send(stream.event('OBSERVATION', (1, 'foreground_change')))
        schedule = transport.schedule
        for offset in (1, 8):
            sent, _ = await transport.try_assessment(schedule, now + offset, now, now, 'overdue')
            self.assertTrue(sent)
            binding = transport.generation.request
            reply = transport.assess({'observation_ref': binding.ref, 'assessment': ASSESSMENT,
                                      'commentary_kind': 'START', 'commentary_text': 'Начнём.'}, str(offset))
            self.assertTrue(reply['accepted'])
            self.assertFalse(reply['speak'])
            self.assertEqual(transport.inbox.get_nowait().kind, 'ASSESSMENT')
            transport.finish_response()
            self.assertEqual(transport.inbox.get_nowait().kind, 'END')
        self.assertEqual(transport.assessment_sources['explicit'], 2)

    def test_scene_grace_and_urgent_requests_use_independent_deadlines(self):
        schedule = AssessmentSchedule(object(), 100, 'foreground_change', first_video=101)
        self.assertEqual(schedule.next(8), (101.85, 'foreground_change'))
        schedule.accepted_at = 102
        self.assertEqual(schedule.next(8), (110, 'overdue'))
        schedule.confirmation_at = 104
        schedule.manual, schedule.manual_at = 'NEXT_STEP', 103
        self.assertEqual(schedule.next(8), (103, 'manual'))
        schedule.manual = None
        self.assertEqual(schedule.next(8), (104, 'confirmation'))

    async def test_duplicate_calls_acknowledge_without_extending_generation(self):
        transport = live_transport(CONFIG)
        stamp = Stamp('sprint', 1, 2)
        transport.current = lambda value: value == stamp
        transport.latest_frame = object()
        transport.observations['frame'] = Observation(stamp, 1, 'frame', time.monotonic(), None, 'video')
        transport.begin_response()
        call = {'id': 'first', 'name': REPORT, 'args': {'observation_ref': 'frame', 'assessment': ASSESSMENT}}
        transport.tool_calls([call])
        initial = transport.acks.popleft()['toolResponse']['functionResponses'][0]['response']
        self.assertTrue(initial['accepted'])
        progress = transport.generation.progress

        transport.tool_calls([call, {**call, 'id': 'new-call-same-evidence'}])
        responses = transport.acks.popleft()['toolResponse']['functionResponses']
        self.assertEqual(responses[0]['response'], initial)
        self.assertEqual(responses[1]['response']['reason'], 'duplicate_assessment')
        self.assertEqual(transport.inbox.qsize(), 1)
        self.assertEqual(transport.generation.progress, progress)
        with self.assertRaises(GenerationStalled):
            transport.check_generation(progress + 5.6, 25)
        self.assertEqual(transport.generation.phase, Phase.RECOVERY)

    async def test_authorized_audio_has_separate_progress_allowance(self):
        transport = live_transport(CONFIG)
        transport.begin_response()
        generation = transport.generation
        generation.speech_call = 'authorized'
        generation.phase = Phase.AUDIO
        transport.check_generation(generation.progress + 7, 25)
        with self.assertRaises(GenerationStalled):
            transport.check_generation(generation.progress + 13, 25)

    def test_cancelled_tool_drops_late_pcm_after_sustained_utterance(self):
        transport = live_transport(CONFIG)
        stamp = Stamp('sprint', 1, 2)
        transport.current = lambda value: value == stamp
        blob = {'mimeType': 'audio/pcm;rate=24000', 'data': base64.b64encode(bytes(40)).decode('ascii')}
        with patch('gemini_stream.time.monotonic', return_value=10):
            transport.begin_response()
        generation = transport.generation
        generation.assessment = Observation(stamp, 1, 'fixture', 10, None, 'explicit')
        generation.speech_call = 'voice'
        for now in (10, 16, 22, 28, 34):
            with patch('gemini_stream.time.monotonic', return_value=now):
                transport.audio_parts({'modelTurn': {'parts': [{'inlineData': blob}]}})
                self.assertEqual(transport.inbox.get_nowait().kind, 'AUDIO')
                transport.check_generation(now + 6, 25)
        transport.cancel_tool_calls(['voice'])
        self.assertEqual(transport.inbox.get_nowait().kind, 'INTERRUPTED')
        transport.audio_parts({'modelTurn': {'parts': [{'inlineData': blob}]}})
        self.assertTrue(transport.inbox.empty())

    async def test_stalled_generation_recovers_cleanly_when_resume_is_rejected(self):
        config = {**CONFIG, 'activity_send_remote_images': False}
        setups, transports = [], []

        async def endpoint(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            setup = (await ws.receive_json())['setup']
            setups.append(setup['sessionResumption'])
            socket_number = len(setups)
            if socket_number == 2:
                await ws.close(code=1008)
                return ws
            await ws.send_json({'setupComplete': {}})
            if socket_number == 1:
                await ws.send_json({'sessionResumptionUpdate': {'resumable': True, 'newHandle': 'test-resume'}})
            async for message in ws:
                data = message.json()
                request_data = data.get('clientContent', {})
                if not request_data.get('turnComplete'):
                    continue
                ref = transports[-1].generation.request.ref
                await ws.send_json({'toolCall': {'functionCalls': [{'id': f'call-{socket_number}', 'name': REPORT,
                    'args': {'observation_ref': ref, 'assessment': ASSESSMENT}}]}})
                if socket_number == 3:
                    await ws.send_json({'serverContent': {'turnComplete': True}})
            return ws

        def factory():
            transport = live_transport(config)
            transports.append(transport)
            return transport

        app = web.Application()
        app.router.add_get('/live', endpoint)
        session = LiveSession(config, lambda _: None, lambda: None, factory)
        async with TestServer(app) as server:
            with patch('gemini_live.ENDPOINT', str(server.make_url('/live'))):
                session.start('sprint', {'goal': 'Circuit exercise'})
                try:
                    session.observe(facts('work'), None, 'work', time.monotonic())
                    await until(lambda: session.classifications == 1 and transports[0].generation.tool_sent is not None)
                    transports[0].generation.progress -= 6
                    await until(lambda: session.classifications == 2, timeout=5)
                    self.assertEqual(setups, [{}, {'handle': 'test-resume'}, {}])
                    self.assertEqual(session.result.classification.value, ASSESSMENT['classification'])
                finally:
                    await session.close()


    async def test_video_continues_before_terminal_and_rejects_old_reference(self):
        first_video, second_video, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        acknowledged = []
        sent = []
        transport = live_transport(CONFIG)
        outputs = []
        session = LiveSession(CONFIG, outputs.append, lambda: None, lambda: transport)

        async def next_video(ws):
            async for msg in ws:
                request = msg.json()
                sent.append(request)
                if 'video' in request.get('realtimeInput', {}):
                    return
            self.fail('fixture socket closed before next JPEG')

        async def endpoint(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            setup = (await ws.receive_json())['setup']
            self.assertTrue(setup['proactivity']['proactiveVideo'])
            self.assertEqual(setup['generationConfig']['thinkingConfig'], {'thinkingLevel': 'MINIMAL'})
            await ws.send_json({'setupComplete': {}})
            await next_video(ws)
            old = next(iter(transport.observations))
            await ws.send_json({'serverContent': {'turnComplete': True, 'interactionStatus': 'IN_PROGRESS'}})
            first_video.set()
            await next_video(ws)
            fresh = next(reversed(transport.observations))
            self.assertNotEqual(old, fresh)
            second_video.set()
            for key in (old, fresh):
                await ws.send_json({'toolCall': {'functionCalls': [{'id': key, 'name': REPORT,
                    'args': {'observation_ref': key, 'assessment': ASSESSMENT, 'commentary_kind': 'NONE',
                             'commentary_text': ''}}]}})
                async for message in ws:
                    value = message.json()
                    if 'toolResponse' in value:
                        acknowledged.append(value['toolResponse']['functionResponses'][0]['id'])
                        break
                self.assertIsNone(session.result if key == old else None)
                await ws.send_json({'serverContent': {'turnComplete': True}})
            await release.wait()
            return ws

        app = web.Application()
        app.router.add_get('/live', endpoint)
        async with TestServer(app) as server:
            with patch('gemini_live.ENDPOINT', str(server.make_url('/live'))):
                session.start('test-sprint', {'goal': 'Exercise'})
                try:
                    session.observe(facts('first'), frame('white'), 'first', time.monotonic())
                    await asyncio.wait_for(first_video.wait(), 2)
                    self.assertIsNone(session.result)
                    session.observe(facts('second'), frame('grey'), 'second', time.monotonic())
                    await asyncio.wait_for(second_video.wait(), 3)
                    await until(lambda: session.result is not None)
                    self.assertEqual(session.classifications, 1)
                    self.assertEqual(transport.assessment_sources['video'], 1)
                    await until(lambda: len(acknowledged) == 2)
                    self.assertFalse(any(x.get('clientContent', {}).get('turnComplete') for x in sent))
                finally:
                    release.set()
                    await session.close()

    async def test_pause_cancels_streaming_audio_and_rejects_late_pcm(self):
        await self.check_audio_invalidation('pause')

    async def test_fast_foreground_changes_cancel_audio_for_the_old_scene(self):
        await self.check_audio_invalidation('switch')

    async def test_socket_loss_during_audio_cancels_playback(self):
        await self.check_audio_invalidation('disconnect')

    async def check_audio_invalidation(self, action):
        config = {**CONFIG, 'live_proactive': True}
        outputs, cancellations = [], []
        allow_late_packet = asyncio.Event()
        transport = live_transport(config)
        session = LiveSession(config, outputs.append, lambda: cancellations.append(True), lambda: transport)

        def pcm(fill):
            data = base64.b64encode(fill * 20).decode('ascii')
            audio = {'mimeType': 'audio/pcm;rate=24000', 'data': data}
            return {'serverContent': {'modelTurn': {'parts': [{'inlineData': audio}]}}}

        async def endpoint(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await ws.receive_json()
            await ws.send_json({'setupComplete': {}})
            async for message in ws:
                if 'video' in message.json().get('realtimeInput', {}):
                    break
            ref = next(iter(transport.observations))
            tool = {'id': 'voice', 'name': REPORT, 'args': {'observation_ref': ref, 'assessment': ASSESSMENT,
                    'commentary_kind': 'NEXT_STEP', 'commentary_text': 'Сравни параметры цепи.'}}
            await ws.send_json({'toolCall': {'functionCalls': [tool]}})
            async for message in ws:
                if 'toolResponse' in message.json():
                    break
            await ws.send_json(pcm(b'\x00\x00'))
            await allow_late_packet.wait()
            if action == 'disconnect':
                await ws.close(code=1011)
                return ws
            await ws.send_json(pcm(b'\x01\x00'))
            await ws.send_json({'serverContent': {'turnComplete': True}})
            async for _ in ws:
                pass
            return ws

        app = web.Application()
        app.router.add_get('/live', endpoint)
        async with TestServer(app) as server:
            with patch('gemini_live.ENDPOINT', str(server.make_url('/live'))):
                session.start('test-sprint', {'goal': 'Exercise'})
                try:
                    session.observe(facts('first'), frame('white'), 'first', time.monotonic())
                    await until(lambda: any(event.kind == 'AUDIO' for event in outputs))
                    self.assertEqual([event.kind for event in outputs], ['COMMENTARY', 'AUDIO'])
                    already_cancelled = len(cancellations)
                    if action == 'pause':
                        session.hold('paused', paused=True)
                    elif action == 'switch':
                        session.observe(facts('second'), frame('grey'), 'second', time.monotonic())
                        session.observe(facts('third'), frame('black'), 'third', time.monotonic())
                    allow_late_packet.set()
                    if action == 'disconnect':
                        await until(lambda: session.connection_state == 'RECONNECTING')
                    else:
                        await until(lambda: transport.generation is None)
                    self.assertEqual([event.kind for event in outputs], ['COMMENTARY', 'AUDIO'])
                    self.assertGreater(len(cancellations), already_cancelled)
                    if action != 'disconnect':
                        self.assertEqual(session.connection_state, 'CONNECTED')
                    if action == 'pause':
                        self.assertEqual(session.analysis_state, 'PAUSED')
                finally:
                    allow_late_packet.set()
                    await session.close()
                    self.assertIsNone(transport.session)

    async def test_preamble_update_then_resume_restores_current_sprint(self):
        sessions, updates = [], []
        release = asyncio.Event()
        resumed = asyncio.Event()

        async def endpoint(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            setup = (await ws.receive_json())['setup']
            sessions.append(setup)
            await ws.send_json({'setupComplete': {}})
            if len(sessions) == 1:
                async for message in ws:
                    update = message.json().get('contextUpdate')
                    if update:
                        updates.append(update)
                        break
                await ws.send_json({'sessionResumptionUpdate': {'resumable': True, 'newHandle': 'fixture-handle'}})
                await ws.send_json({'goAway': {'timeLeft': '5s'}})
            else:
                resumed.set()
            await release.wait()
            return ws

        app = web.Application()
        app.router.add_get('/live', endpoint)
        session = LiveSession(CONFIG, lambda _: None, lambda: None, lambda: live_transport(CONFIG))
        async with TestServer(app) as server:
            with patch('gemini_live.ENDPOINT', str(server.make_url('/live'))):
                session.start('test-sprint', {'goal': 'First goal'})
                try:
                    await until(lambda: session.connection_state == 'CONNECTED')
                    session.observe(facts('first'), None, 'first', time.monotonic())
                    session.update_sprint({'goal': 'Revised goal'})
                    session.observe(facts('other'), None, 'other', time.monotonic())
                    await asyncio.wait_for(resumed.wait(), 4)
                    self.assertIn('Revised goal', updates[0]['systemInstruction']['parts'][0]['text'])
                    self.assertEqual(sessions[1]['sessionResumption'], {'handle': 'fixture-handle'})
                    self.assertIn('Revised goal', sessions[1]['systemInstruction']['parts'][0]['text'])
                finally:
                    release.set()
                    await session.close()
