import unittest

from metrics import SECOND, percentiles, quota_window_samples, summarize
from protocol import case_config, setup, terminal
from quota import provider_diagnostics, reason_category, rolling_prompt_proxy, safe_message


class ProtocolTests(unittest.TestCase):
    def test_terminal_uses_interaction_status(self):
        self.assertFalse(terminal({'turnComplete': True, 'interactionStatus': 'IN_PROGRESS'}))
        self.assertFalse(terminal({'generationComplete': True}))
        self.assertTrue(terminal({'interactionStatus': 'IDLE'}))
        self.assertTrue(terminal({'turnComplete': True}))

    def test_resume_and_speaker_have_distinct_options(self):
        observer = setup(case_config('d-resume', 'probe'), 'observer', 'fixture')
        self.assertEqual(observer['sessionResumption'], {'handle': 'fixture'})
        self.assertTrue(observer['proactivity']['proactiveVideo'])
        speaker = setup(case_config('g-dual', 'probe'), 'speaker')
        self.assertNotIn('tools', speaker)
        self.assertNotIn('proactivity', speaker)

    def test_uncompressed_case_stays_inside_session_limit(self):
        cfg = case_config('d-no-compression', 'benchmark')
        self.assertLess(cfg['scene_seconds'] * cfg['episodes'], 120)
        self.assertNotIn('contextWindowCompression', setup(cfg, 'observer'))


class MetricsTests(unittest.TestCase):
    def test_failed_episodes_and_native_audio_after_terminal(self):
        socket = 'observer-1'
        e = [
            {'kind': 'scene', 'ns': 0, 'episode': 0, 'planned_ns': 0, 'expected': 'ON_TASK'},
            {'kind': 'voice_requested', 'ns': SECOND, 'voice': '0:manual', 'route': 'manual'},
            {'kind': 'voice_authorized', 'ns': SECOND, 'socket': socket, 'voice': '0:manual', 'route': 'manual', 'generation': 0},
            {'kind': 'local_idle', 'ns': 2*SECOND, 'socket': socket, 'generation': 0},
            {'kind': 'pcm', 'ns': 3*SECOND, 'socket': socket, 'generation': 1, 'bytes': 48000, 'hz': 24000, 'attention_audio': False},
            {'kind': 'voice_transcript_match', 'ns': 4*SECOND, 'socket': socket, 'generation': 1, 'voice': '0:manual',
             'authorization_ns': SECOND, 'crossed_terminal': True},
            {'kind': 'pcm', 'ns': 17*SECOND, 'socket': socket, 'generation': 2, 'bytes': 24000, 'hz': 24000, 'attention_audio': False},
        ]
        data = {'case': 'fixture', 'repetition': 1, 'profile': 'probe', 'effective': {'episodes': 6, 'scene_seconds': 12},
                'duration_s': 72, 'events': e}
        result = summarize(data)
        self.assertEqual(result['quality']['missing_episodes'], list(range(6)))
        self.assertEqual(result['voice']['manual']['crossed_terminal'], 1)
        self.assertEqual(result['voice']['manual']['request_to_pcm_s']['p50'], 2)
        self.assertEqual(result['pcm']['authorized_seconds'], 1)
        self.assertEqual(result['pcm']['unrequested_seconds'], .5)
        self.assertIsNone(percentiles([])['p95'])

    def test_quota_windows_use_one_usage_snapshot_per_turn(self):
        def usage(at, socket, turn, prompt):
            return {'kind': 'usage', 'ns': at*SECOND, 'socket': socket, 'generation': turn,
                    'fields': {'promptTokenCount': prompt}}

        events = [usage(0, 'observer-1', 0, 1_000), usage(1, 'observer-1', 0, 1_100),
                  usage(59, 'observer-1', 1, 2_000), {'kind': 'stall', 'ns': 61*SECOND},
                  {'kind': 'close', 'ns': 120*SECOND}]
        rows = rolling_prompt_proxy(events)
        self.assertEqual([row['input_proxy_60s'] for row in rows], [1_100, 3_100, 2_000, 0])
        self.assertEqual([row['usage_samples_60s'] for row in rows], [1, 2, 1, 0])

    def test_prefill_expires_independently_of_the_measured_workload(self):
        raw = {'prefill': {'reported_input_tokens': 42_000, 'relative_to_workload_ns': -2*SECOND},
               'events': [{'kind': 'scene', 'ns': 0, 'episode': 0},
                          {'kind': 'usage', 'ns': SECOND, 'generation': 0,
                           'fields': {'promptTokenCount': 2_000}},
                          {'kind': 'stall', 'ns': 58*SECOND}]}
        rows = list(quota_window_samples(raw))
        self.assertEqual([row['combined_input_proxy_60s'] for row in rows], [42_000, 44_000, 2_000])
        self.assertEqual([row['input_proxy_60s'] for row in rows], [0, 2_000, 2_000])

    def test_quota_diagnostics_redact_details_and_preserve_signal(self):
        diagnostic = provider_diagnostics({'status': 'RESOURCE_EXHAUSTED', 'code': 429,
            'message': 'Quota exceeded for projects/private-name using private-secret. Retry later.',
            'details': [{'@type': 'type.googleapis.com/google.rpc.QuotaFailure', 'violations': [{'subject':'private-name'}]},
                        {'@type': 'type.googleapis.com/google.rpc.RetryInfo', 'retryDelay': '65.5s'}]}, 'private-secret')
        self.assertTrue(diagnostic['quota_failure_detail'])
        self.assertEqual(diagnostic['reason_category'], 'rate_or_quota')
        self.assertEqual(diagnostic['retry_delay'], '65.5s')
        self.assertNotIn('private', str(diagnostic))
        self.assertEqual(reason_category('Too much load or your request has exceeded service limits'),
                         'capacity_or_unspecified_limit')
        self.assertIsNone(reason_category('', code=1011))
        self.assertEqual(reason_category(None, code=429), 'rate_or_quota')
        self.assertEqual(safe_message('See https://example.test/?key=secret'), 'See [redacted]')


if __name__ == '__main__':
    unittest.main()
