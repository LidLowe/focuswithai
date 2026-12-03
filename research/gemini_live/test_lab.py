import unittest

from metrics import SECOND, percentiles, summarize
from protocol import case_config, setup, terminal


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


if __name__ == '__main__':
    unittest.main()
