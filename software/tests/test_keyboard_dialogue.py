"""Synthetic turns only, including the live-mode dispatch boundary."""
import json
import time
import unittest
from unittest.mock import Mock, patch

from bmo_ai.features.contracts import FeatureError
from bmo_ai.features.host import FeatureHost, FeatureSimulatedClient, HostControl
from bmo_ai.features.runtime import RuntimePolicy
from bmo_ai.integration_profile import integration_config


class KeyboardDialogueTests(unittest.TestCase):
    def make_host(self, *, enabled=True):
        for target in ('bmo_ai.audio.record_wav', 'bmo_ai.audio.transcribe',
                       'bmo_ai.fish_tts.synthesize_wav', 'subprocess.Popen', 'socket.socket.connect'):
            self.enterContext(patch(target, side_effect=AssertionError('unexpected real IO')))
        host = FeatureHost(client=FeatureSimulatedClient(), character_life=enabled, expressive_voice=True,
                           config=integration_config(), runtime=RuntimePolicy(simulate=False),
                           completed_turn_store=Mock(snapshot=lambda: {}))
        self.addCleanup(host.close)
        self.listen = self.enterContext(patch.object(host.session.voice, 'listen',
                                                    side_effect=AssertionError('unexpected mic')))
        self.speak = self.enterContext(patch.object(host.session.voice, 'speak'))
        return host

    def finish(self, host, request):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            host.heartbeat()
            host.poll()
            receipt = host._records[request]['result']
            if not host.session.busy and receipt['status'] not in ('accepted', 'running'):
                return receipt['status']
            time.sleep(.005)
        self.fail('typed turn did not finish')

    def test_single_request_no_capture_and_no_text_in_public_receipts(self):
        host = self.make_host()
        text = '키보드 입력 확인 ' + 'x' * 490 + '\n마지막 조건'
        question = HostControl('typed_question', text)
        receipt = host.queue_command('typed_1', question)
        self.assertEqual(host.queue_command('typed_1', question), receipt)
        with self.assertRaises(FeatureError) as error:
            host.queue_command('typed_1', HostControl('typed_question', 'different'))
        self.assertEqual(error.exception.code, 'request_conflict')
        self.assertEqual(self.finish(host, receipt['request_id']), 'succeeded')
        self.assertEqual(len(host.client.requests), 1)
        self.assertEqual(host.client.requests[0]['input'][-1]['content'], text)
        self.assertEqual(host.snapshot()['character_life']['expression_trace']['input_kind'], 'text')
        timings = host.turn_diagnostics.snapshot()
        self.assertEqual(timings['timing_origin'], 'host_input_received')
        self.assertNotIn('stt_started', timings['markers_ms'])
        self.assertNotIn('키보드 입력', json.dumps([question.public(), host._records, host.snapshot()], ensure_ascii=False))
        self.listen.assert_not_called()
        self.speak.assert_called_once()
        self.assertIsNone(host.session._turn_input)
        self.assertIsNone(host._ptt_lease)
        self.assertIsNone(host.audio.owner)

    def test_validation_and_off_profile(self):
        for invalid in (None, ' ', 'a\x00b', '\ud800', '가' * 513, 3):
            with self.subTest(value=repr(invalid)[:12]), self.assertRaises(FeatureError):
                HostControl('typed_question', invalid)
        host = self.make_host(enabled=False)
        with self.assertRaises(FeatureError):
            host.queue_command('typed_off', HostControl('typed_question', 'a' * 512))
        self.assertFalse(host.client.requests)

    def test_cancel_before_poll_discards_question_and_next_turn_works(self):
        host = self.make_host()
        first = host.queue_command('typed_drop', HostControl('typed_question', 'first'))
        host.queue_command('cancel_typed', HostControl('cancel'))
        self.assertEqual(self.finish(host, first['request_id']), 'rejected')
        self.assertFalse(host.client.requests)
        followup = host.queue_command('typed_next', HostControl('typed_question', 'second'))
        self.assertEqual(self.finish(host, followup['request_id']), 'succeeded')
        self.assertEqual(len(host.client.requests), 1)
        self.listen.assert_not_called()
