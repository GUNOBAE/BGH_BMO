"""One persistent conversation and a bounded, relative-time face snapshot.

The existing ConversationWorker owns turn admission, queue pressure, cooperative
cancellation and late results. This adapter never creates hardware at import.
"""
from collections import deque
import math
import json
from threading import Event, Lock, Thread
from types import SimpleNamespace
import time
from uuid import uuid4

from .app import ConversationApp
from .audio import AudioPlaybackError
from .conversation import ConversationWorker, TurnCancelled
from .captions import caption_pair, clean_caption, MODES as CAPTION_MODES
from .cloud import CloudError
from .core import BrainResponseError
from .provider_evidence import observed_call, exception_evidence
from .expression_contract import ExpressionClient, ExpressionFormatError
from .hardware import FaceState
from .integration_face import wav_cues, MOUTHS
from .integration_profile import policy_brain
from .integration_voice import IntegrationVoice
from .turn_diagnostics import CODES, PLAYBACK_PATHS, ANSWER_ONSET_EVIDENCE

EMOTIONS = frozenset({"neutral", "happy", "angry", "sad", "crying", "surprised"})
_PLAYBACK_TRACE_FIELDS = {
    'playback_path': PLAYBACK_PATHS,
    'answer_onset_evidence': ANSWER_ONSET_EVIDENCE,
    'reaction_cache_status': frozenset({'none', 'selected_stream', 'selected_full_wav',
        'format_omitted', 'unavailable_or_off', 'too_long_inline', 'too_long_omitted'}),
}


def _playback_trace(fields):
    return {name: fields[name] for name, values in _PLAYBACK_TRACE_FIELDS.items()
            if type(fields.get(name)) is str and fields[name] in values}


class SimulatedClient:
    """Synthetic responses, including real BMOBrain history handling, no SDK."""
    def __init__(self):
        self.requests = []
        self.responses = self

    def create(self, **request):
        self.requests.append(request)
        text = "We can have a little adventure together."
        if request.get("text", {}).get("format", {}).get("type") == "json_schema":
            text = json.dumps({"speech": text, "emotion": "happy"})
        return SimpleNamespace(status="completed", incomplete_details=None,
                               error=None, output_text=text)

    def close(self):
        pass


class IntegrationApp(ConversationApp):
    """Keep existing fixed unavailability notices on the same owned output."""
    stage_reply = None
    input_provider = None
    trace_stage = None

    def _trace(self, stage, code="ok", outcome="ok"):
        if self.trace_stage is not None:
            metrics = getattr(self.brain, "last_call_metrics", None) if stage == "ai" and outcome != "started" else {}
            if type(metrics) is not dict:
                metrics = getattr(self, '_answer_metrics', {})
            self.trace_stage(stage, code, outcome=outcome, **metrics)
    def _notice(self, error):
        if self.config.offline_voice and error.code in ("connection", "timeout", "server", "rate_limit"):
            try:
                self.voice.offline_notice(on_playback_start=lambda: self._state(FaceState.SPEAKING))
            except TurnCancelled:
                raise
            except Exception:
                pass  # Preserve the primary public cloud error, never raw text.

    def voice_input(self):
        try:
            if self.input_provider is not None:
                self._record_end_monotonic = None
                self._state(FaceState.LISTENING)
                self._check_cancelled()
                message = self.input_provider(self._check_cancelled)
                self._check_cancelled()
                return message
            return super().voice_input()
        except CloudError as error:
            self._notice(error)
            raise

    def answer(self, message):
        self._answer_metrics = {}
        previous = [dict(item) for item in self.brain.history]
        self._trace("ai", "started", "started")
        try:
            answer = super().answer(message)
            if self.stage_reply is not None:
                try:
                    metrics = getattr(self.brain, 'last_call_metrics', None)
                    observed_call(lambda: self.stage_reply(answer),
                        metrics if type(metrics) is dict else self._answer_metrics, 'reply_apply')
                except TurnCancelled:
                    raise
                except (CloudError, BrainResponseError):
                    raise  # Preserve an already classified fixed public cause.
                except ExpressionFormatError:
                    raise CloudError('expression_format', 'The reply did not match the expression contract.') from None
                except Exception:
                    # A completed provider envelope is not an applied reply.
                    # Keep the original safe exception class in evidence while
                    # exposing a distinct fixed terminal cause to the worker.
                    raise BrainResponseError('The completed reply could not be applied.', 'reply_apply_failed') from None
            self._check_cancelled()
            self._trace("ai")
            return answer
        except TurnCancelled:
            # A synchronous provider may return after cancel. Its answer must
            # enter neither playback nor the next turn's retained context.
            self.brain.history = previous
            self._trace("ai", "cancelled", "cancelled")
            raise
        except CloudError as error:
            self.brain.history = previous
            self._trace("ai", error.code, "error")
            self._notice(error)
            raise
        except Exception as error:
            self.brain.history = previous
            evidence = getattr(self.brain, 'last_call_metrics', None)
            if type(evidence) is dict and 'exception_class' not in evidence:
                evidence.update(exception_evidence(error))
            self._trace("ai", getattr(error, "code", "operation_failed"), "error")
            raise

    def playback(self, answer):
        try:
            return super().playback(answer)
        except TurnCancelled:
            self._trace("playback", "cancelled", "cancelled")
            raise
        except Exception as error:
            stage = "playback" if isinstance(error, AudioPlaybackError) else "fish"
            self._trace(stage, getattr(error, "code", "operation_failed"), "error")
            raise


class RepeatApp(ConversationApp):
    """Worker-compatible cached playback: no pretend listening or brain call."""
    def voice_input(self):
        self._check_cancelled()
        self._state(FaceState.THINKING)
        return "cached-audio"  # Internal worker stage token, never a transcript.

    def answer(self, message):
        self._check_cancelled()
        return message

    def playback(self, answer):
        try:
            self._check_cancelled()

            def started():
                self._check_cancelled()
                self._state(FaceState.SPEAKING)
                self._check_cancelled()

            if not self.voice.repeat(on_playback_start=started):
                raise AudioPlaybackError("No cached session audio is available.", "no_cached_audio")
        finally:
            self.idle()


class FeedbackApp(ConversationApp):
    """Host-verified outcome on the same worker/player, without a brain call."""
    cached_event = None
    cached_candidate = None
    def voice_input(self):
        self._check_cancelled()
        return self.voice.message
    def answer(self, message):
        self._check_cancelled()
        return message

    def playback(self, answer):
        if self.cached_event is None and self.cached_candidate is None:
            return super().playback(answer)
        try:
            self._check_cancelled()
            def started():
                self._check_cancelled()
                self._state(FaceState.SPEAKING)
                self._check_cancelled()
            play = getattr(self.voice, 'play_candidate' if self.cached_candidate is not None else 'play_event', None)
            args = self.cached_candidate if self.cached_candidate is not None else (self.cached_event,)
            if not callable(play) or not play(*args, on_playback_start=started):
                raise AudioPlaybackError('No individually approved event audio is available.', 'no_cached_event')
        finally:
            self.idle()


class IntegrationSession:
    def __init__(self, config, client, *, simulate=False, voice=None, brain=None,
                 clock=time.monotonic, timeout=90.0, disconnect_timeout=3.0,
                 emotion_mode="manual", fish_api_key=None, reply_client=None,
                 on_reply=None, on_playback_event=None, diagnostics=None,
                 expressive_voice=False, character_life=False, one_turn_diagnostic=None):
        if emotion_mode not in ("auto", "manual"):
            raise ValueError("unknown emotion mode")
        self.config, self.client, self.simulate = config, client, simulate
        self.character_life = bool(character_life)
        self.expression_client = ExpressionClient(client) if reply_client is None else reply_client
        self._on_reply, self._on_playback_event = on_reply, on_playback_event
        self.diagnostics = diagnostics
        self._one_turn_diagnostic = one_turn_diagnostic
        self.brain = brain if brain is not None else policy_brain(
            client, config, expression_client=self.expression_client if emotion_mode == "auto" else None)
        self.clock, self.disconnect_timeout = clock, disconnect_timeout
        self.session_id = uuid4().hex
        self._lock = Lock()
        self._closed = self._active = self._pending_reset = False
        self._cleanup_done, self._cleanup_failed = Event(), False
        self._repeat = False
        self._feedback = None
        self._feedback_event = None
        self._feedback_candidate = None
        self._subtitle_mode, self._subtitle_previous = "off", "en"
        self._pending_subtitle_mode = None
        self._subtitle_generation = 0
        self._turn_subtitle_generation = 0
        self._active_captions = {}
        self._active_caption_asset = None
        self._pending_subtitle_mode = None
        self._turn_input = None
        self._input_kind = "text"
        self._emotion_generation = 0
        self._turn_mode = emotion_mode
        self._turn_emotion_generation = 0
        self._staged_expression = self._notice_restore = None
        self._retained_expression_trace = None
        self._started = self._browser_seen = None
        self._confirmation_playback = None
        self._turn = 0
        self._data = dict(session_id=self.session_id, turn_id=None,
                          utterance_id=None, sequence=0, phase="idle",
                          emotion="neutral", emotion_mode=emotion_mode,
                          emotion_validation="none", playback="idle", position=0.0,
                          cues=[], source=None)
        if self.character_life:
            self._data["character"] = None
            self._data["expression_trace"] = None
        self.events = deque(maxlen=128)
        voice_credentials = {} if fish_api_key is None else {"fish_api_key": fish_api_key}
        self.voice = voice if voice is not None else IntegrationVoice(
            config, client, simulate=simulate, emit=lambda *a, **kw: None,
            cancel_check=lambda: None, **voice_credentials,
            **({"expressive": True} if expressive_voice else {}),
            **({"character_life": True} if self.character_life else {}))
        if isinstance(self.voice, IntegrationVoice) and self.character_life:
            self.voice.character_life = True
        self.worker = ConversationWorker(self._factory, timeout=timeout,
                                         queue_size=32, clock=clock, synthetic=simulate)

    def _record(self, kind):
        self._data["sequence"] += 1
        self.events.append({key: self._data[key] for key in
                            ("session_id", "turn_id", "utterance_id", "sequence",
                             "phase", "emotion", "emotion_mode", "emotion_validation",
                             "playback", "source")} | {"kind": kind})
        if self._one_turn_diagnostic is not None:
            trace = dict(self._data.get('expression_trace') or {})
            trace.update(character_life_enabled=self.character_life, emotion_mode=self._data['emotion_mode'],
                input_kind=self._input_kind)
            if 'emission_status' not in trace:
                trace['emission_status'] = self._data['playback']
            self._one_turn_diagnostic.record_trace(self._data['turn_id'], trace)

    def _invalidate_expression(self, *, neutral=False):
        """Invalidate candidates without clearing the last displayed emotion.

        Continuity v2 keeps emotion across activities and ordinary terminal
        states. Only an explicit reset requests neutral here.
        """
        self._emotion_generation += 1
        self._staged_expression = self._notice_restore = None
        if neutral:
            self._data.update(emotion="neutral", emotion_validation="none")
            if self.character_life:
                self._data["character"] = None

    def _restore_notice_expression(self):
        """A fixed notice is neutral only while playing, including repeats.

        Completion, error or cancellation restores the prior dialogue display.
        A reset/manual override/mode change invalidates this scoped restoration,
        so its late terminal event cannot overwrite an explicit newer choice.
        """
        restore, self._notice_restore = self._notice_restore, None
        if (restore is not None and self._current_expression_turn()
                and restore[0] == self._emotion_generation and restore[1] == self._turn):
            self._data.update(emotion=restore[2], emotion_validation=restore[3])
            if self.character_life:
                self._data["character"] = dict(restore[4]) if restore[4] is not None else None

    def _current_expression_turn(self):
        return (self._data["emotion_mode"] == "auto" and self._turn_mode == "auto"
                and self._turn_emotion_generation == self._emotion_generation)

    def _idle(self, playback):
        if playback in ("ended", "cancelled", "error"):
            self._restore_notice_expression()
        if playback in ("cancelled", "error"):
            self._invalidate_expression()
        self._active_captions = {}
        self._active_caption_asset = None
        self._pending_subtitle_mode = None
        self._data.update(phase="idle", playback=playback, cues=[], position=0.0,
                          utterance_id=None)
        self._started = None
        if self.character_life and self._data.get("expression_trace") is not None:
            self._data["expression_trace"]["emission_status"] = playback

    @property
    def busy(self):
        return self.worker.busy

    def subtitle_snapshot(self):
        with self._lock:
            return dict(mode=self._subtitle_mode, previous_language=self._subtitle_previous)

    def set_subtitles(self, mode):
        with self._lock:
            if mode not in (*CAPTION_MODES, 'on'):
                raise ValueError('invalid subtitle mode')
            self._subtitle_generation += 1
            self._pending_subtitle_mode = None
            return self._set_subtitles_locked(mode)

    def _set_subtitles_locked(self, mode):
        if mode == 'on':
            mode = self._subtitle_previous
        if mode not in CAPTION_MODES:
            raise ValueError('invalid subtitle mode')
        self._subtitle_mode = mode
        if mode != 'off':
            self._subtitle_previous = mode
        return mode

    def start_feedback(self, speech, captions=None):
        if not clean_caption(speech):
            return False
        return self._start_turn(message=speech, feedback=caption_pair(speech, captions))

    def start_cached_event(self, event):
        """Same worker and audio lifecycle, approved cache only, no brain/TTS.

        The Host admits a current observed event and owns AudioFocus. A missing
        asset reports no_cached_event rather than a silent successful action.
        This utility playback does not replace the last dialogue repeat WAV.
        """
        from .voice_pack import EVENT_CANDIDATES
        if event not in EVENT_CANDIDATES:
            return False
        return self._start_turn(message='Local voice event.', feedback={}, feedback_event=event)

    def start_cached_candidate(self, candidate_id, sha256):
        """Admit one explicitly requested per-SHA audition on the same worker."""
        import re
        if (type(candidate_id) is not str or re.fullmatch(r'[A-Za-z0-9_-]{1,96}', candidate_id) is None
                or type(sha256) is not str or re.fullmatch(r'[a-f0-9]{64}', sha256) is None):
            return False
        return self._start_turn(message='Local voice review.', feedback={},
                                feedback_candidate=(candidate_id, sha256))

    def confirmation_playback_event(self, kind, *, utterance_id, cues=()):
        """Scoped input ACK lip cues, without promoting a dialogue expression.

        The input provider owns this playback on the existing voice/player.
        It must retire the overlay in a finally block, including cancellation
        before player-start. Dialogue events, repeat state and diagnostics are
        deliberately untouched by this input confirmation.
        """
        if kind not in ("prepared", "started", "ended", "cancelled", "error"):
            raise ValueError("unknown confirmation playback event")
        with self._lock:
            if kind == "prepared":
                if self._closed or not self._active:
                    return
                self._confirmation_playback = dict(utterance_id=utterance_id,
                    source="cached_wake_ack", playback="prepared", cues=[dict(cue) for cue in cues],
                    dialogue_utterance_id=self._data["utterance_id"], started=None)
            elif (self._confirmation_playback is not None
                    and self._confirmation_playback["utterance_id"] == utterance_id):
                if kind == "started":
                    self._confirmation_playback.update(playback="started", started=self.clock())
                else:
                    # The face adapter retires an identity when another one
                    # appears. Do not restore the pre-ACK listening identity:
                    # that would also reject this turn's later reply lip cues.
                    if self._data["utterance_id"] == self._confirmation_playback["dialogue_utterance_id"]:
                        self._data["utterance_id"] = f"{self._data['turn_id']}:after_wake_ack"
                    self._confirmation_playback = None

    def snapshot(self):
        with self._lock:
            value = dict(self._data)
            value["cues"] = [dict(cue) for cue in self._data["cues"]]
            if self.character_life and value.get("character") is not None:
                value["character"] = dict(value["character"])
            if self.character_life and value.get("expression_trace") is not None:
                value["expression_trace"] = dict(value["expression_trace"])
            if self._started is not None and self._data["playback"] == "started":
                value["position"] = max(0.0, self.clock() - self._started)
            confirmation = self._confirmation_playback
            if confirmation is not None:
                value.update(utterance_id=confirmation["utterance_id"], source=confirmation["source"],
                    playback=confirmation["playback"],
                    phase="speaking" if confirmation["playback"] == "started" else "listening",
                    cues=[dict(cue) for cue in confirmation["cues"]],
                    position=max(0., self.clock() - confirmation["started"])
                        if confirmation["started"] is not None else 0.)
            mode = self._subtitle_mode
            visible = (value['playback'] == 'started' and value['phase'] == 'speaking'
                and confirmation is None)
            value['caption'] = dict(mode=mode, language=mode if mode != 'off' else '',
                text=self._active_captions.get(mode, '') if visible and mode != 'off' else '')
            if visible and mode != 'off' and self._active_caption_asset is not None:
                value['caption_asset'] = dict(self._active_caption_asset)
            return value

    def browser_snapshot(self):
        # Called only by the allowlisted HTTP state endpoint, never an audio API.
        with self._lock:
            self._browser_seen = self.clock()
        return self.snapshot()

    def set_emotion(self, emotion):
        if emotion not in EMOTIONS and emotion not in ("auto", "manual"):
            raise ValueError("unknown emotion")
        with self._lock:
            self._data["emotion_mode"] = "auto" if emotion == "auto" else "manual"
            self._invalidate_expression()
            if self.character_life:
                self._data["expression_trace"] = None
            if emotion in EMOTIONS:
                self._data["emotion"] = emotion
            if self._data["emotion_mode"] == "manual":
                self._data["emotion_validation"] = "manual"
                if self.character_life:
                    self._data["character"] = None
            self._record("emotion")
        # A busy turn keeps its original brain-only view. Generation checks
        # discard its provisional metadata; the next turn chooses a new view.
        self.expression_client.reset()

    def _factory(self, queue_face, cancellation):
        turn = self.worker.turn
        mode, generation = self._turn_mode, self._turn_emotion_generation

        def check():
            from .conversation import TurnCancelled
            if cancellation.is_set() or self._closed:
                raise TurnCancelled()

        session = self

        def stage_reply(answer):
            check()
            if mode != "auto" and not self.character_life:
                return
            with self._lock:
                if (not self._active or turn != self._turn or cancellation.is_set()
                        or generation != self._emotion_generation
                        or self._data["emotion_mode"] != mode):
                    return
                reply = self.expression_client.last_reply
                if reply is None or reply.speech != answer:
                    # No raw envelope or unmatched provisional reply reaches TTS.
                    raise CloudError("expression_format", "The reply did not match the expression contract.")
                value = dict(emotion=reply.emotion if mode == 'auto' else self._data['emotion'],
                             emotion_validation=('degraded' if reply.degraded else 'validated') if mode == 'auto' else 'manual')
                if hasattr(reply, "reaction"):
                    value["reaction"] = reply.reaction
                if self.character_life and getattr(reply, "character_plan", None) is not None:
                    if mode == 'auto':
                        value["character_plan"] = reply.character_plan.public()
                    resolution = getattr(self.expression_client, "last_resolution", None)
                    if type(resolution) is dict:
                        # Fixed enums only. A custom reply view cannot smuggle
                        # transcripts, paths, tags or provider errors into state.
                        trace = {key: resolution.get(key) if type(resolution.get(key)) is str
                                 and resolution.get(key) in EMOTIONS else None
                                 for key in ("requested_emotion", "model_emotion", "resolved_emotion")}
                        trace.update(resolved_source=resolution.get("resolved_source")
                            if resolution.get("resolved_source") in ("dialogue", "acting") else "dialogue",
                            validation="degraded" if reply.degraded else "validated",
                            emitted_emotion=None, emission_status="staged", replayed=False,
                            turn=turn, contains_text=False)
                        reasons = {'none', 'invalid_emotion', 'invalid_character', 'invalid_request',
                            'stale_request', 'request_denied', 'character_repaired', 'emotion_repaired',
                            'no_current_user', 'quoted_request', 'informational_request', 'past_request',
                            'future_request', 'capability_question', 'negated_request', 'confirmation_missing'}
                        reason = resolution.get('degradation_reason')
                        trace.update(turn_id=self._data['turn_id'], character_life_enabled=self.character_life,
                            emotion_mode=mode, input_kind=self._input_kind,
                            degradation_reason=reason if reason in reasons else 'unknown',
                            manual_override=mode != 'auto',
                            request_validation=resolution.get('request_validation') if resolution.get('request_validation') in reasons|{'legacy','validated'} else 'unknown',
                            delivery_id=reply.character_plan.delivery_id,
                            expressive_voice_enabled=bool(getattr(self.voice, 'expressive', False)),
                            tts_requested_emotion=None,
                            tts_mechanism=None, tts_override_soft=None, tts_backend=None)
                        from .character_director import (REACTION_IDS, GESTURE_IDS, GESTURE_CONTEXTS,
                            REACTION_REASONS, GESTURE_REASONS)
                        for key, allowed in (('model_reaction', REACTION_IDS), ('resolved_reaction', REACTION_IDS),
                                ('reaction_reason', REACTION_REASONS), ('model_gesture', GESTURE_IDS),
                                ('resolved_gesture', GESTURE_IDS), ('gesture_context', GESTURE_CONTEXTS),
                                ('gesture_reason', GESTURE_REASONS)):
                            trace[key] = resolution.get(key) if resolution.get(key) in allowed else None
                        self._data["expression_trace"] = trace
                interpretation = getattr(reply, 'request_interpretation', None)
                if (not reply.degraded and type(interpretation) is dict
                        and interpretation.get('kind') == 'subtitles'
                        and interpretation.get('disposition') == 'execute'):
                    if self._turn_subtitle_generation == self._subtitle_generation:
                        self._pending_subtitle_mode = (interpretation.get('subtitle_mode'), self._subtitle_generation)
                value['caption_payload'] = caption_pair(answer, getattr(reply, 'captions', None))
                self._staged_expression = dict(turn=turn, generation=generation, **value)
                self.voice.expression_metadata = value
                if self._on_reply is not None:
                    # Feature host callbacks only enqueue bounded metadata. They
                    # never perform resource transitions on the provider thread.
                    if mode != 'auto':
                        from dataclasses import replace
                        reply = replace(reply, gesture='none', character_plan=None)
                    self._on_reply(reply, self._data["turn_id"], self._data["utterance_id"])
            check()

        class SessionFace:
            def set_state(self, state):
                queue_face.set_state(state)
                with session._lock:
                    if not session._active or turn != session._turn or cancellation.is_set():
                        return
                    # SPEAKING is committed by the owned player-start boundary,
                    # not by synthesis completion or an older queued UI event.
                    if state in (FaceState.LISTENING, FaceState.THINKING):
                        session._data["phase"] = state.value
                        session._record("phase")
                    elif state in (FaceState.IDLE, FaceState.ERROR):
                        if state == FaceState.ERROR:
                            session._idle("error")
                        elif session._data["playback"] == "started":
                            session._idle("ended")
                        else:
                            session._data["phase"] = "idle"
                        session._record("phase")

        def emit(kind, **fields):
            check()
            cues = None
            if kind == "prepared":
                cues = fields.get("cues")
                if cues is None:  # Compatibility for an injected voice adapter.
                    cues = wav_cues(fields["path"])
            check()
            if self.diagnostics is not None:
                if kind == "prepared":
                    self.diagnostics.record("playback", "prepared", turn=turn,
                        **_playback_trace(fields))
                elif kind in ("started", "ended", "error", "cancelled"):
                    code = fields.get('code') if kind == 'error' else None
                    code = code if type(code) is str and code in CODES else 'operation_failed'
                    self.diagnostics.record("playback", "playback_started" if kind == "started"
                        else code if kind == 'error' else kind,
                        outcome="error" if kind == "error" else "cancelled" if kind == "cancelled" else "ok",
                        turn=turn, **_playback_trace(fields))
            with self._lock:
                if not self._active or turn != self._turn:
                    return
                trace = self._data.get('expression_trace')
                if type(trace) is dict:
                    trace.update(_playback_trace(fields))
                if kind == "prepared":
                    self._data.update(playback="prepared", phase="thinking", cues=cues,
                                      source=fields.get("source"), position=0.0)
                elif kind == "progress":
                    # Streaming audio extends the same utterance envelope. Never
                    # reset its clock, captions, expression or arm-start event.
                    incoming = fields.get('cues')
                    if self._data['playback'] != 'started' or type(incoming) is not list or len(incoming) > 10000:
                        return
                    if any(type(cue) is not dict or set(cue) != {'time', 'mouth'}
                           or type(cue['time']) not in (int, float) or not math.isfinite(cue['time'])
                           or cue['time'] < 0 or cue['mouth'] not in MOUTHS
                           for cue in incoming):
                        return
                    if any(a['time'] > b['time'] for a, b in zip(incoming, incoming[1:])):
                        return
                    self._data['cues'] = [dict(cue) for cue in incoming]
                    return
                elif kind == "started":
                    self._started = self.clock()
                    if self._pending_subtitle_mode is not None:
                        selected_mode, selected_generation = self._pending_subtitle_mode
                        if selected_generation == self._subtitle_generation:
                            self._set_subtitles_locked(selected_mode)
                        self._pending_subtitle_mode = None
                    self._active_captions = dict(fields.get('caption_payload') or {})
                    self._active_caption_asset = dict(fields['caption_asset']) if fields.get('caption_asset') else None
                    self._data.update(playback="started", phase="speaking",
                                      source=fields.get("source", self._data["source"]))
                    trace = self._data.get('expression_trace')
                    if type(trace) is dict:
                        from .character_director import REACTION_IDS
                        from .expressive_voice import REACTION_POLICY_REASONS
                        from .voice_pack import EVENT_CANDIDATES
                        reaction_clips = {clip for event, clips in EVENT_CANDIDATES.items()
                                          if event.startswith('reaction_') for clip in clips}
                        reaction_clips.update(('reaction_01', 'reaction_02', 'reaction_03', 'reaction_04'))
                        trace.update(proposed_reaction=fields.get('proposed_reaction') if fields.get('proposed_reaction') in REACTION_IDS else None,
                            reaction_policy_reason=fields.get('reaction_policy_reason') if fields.get('reaction_policy_reason') in REACTION_POLICY_REASONS else None,
                            played_reaction=fields.get('played_reaction', fields.get('reaction')) if fields.get('played_reaction', fields.get('reaction')) in REACTION_IDS else None,
                            cached_reaction=fields.get('cached_reaction') is True,
                            cached_reaction_id=fields.get('cached_reaction_id') if type(fields.get('cached_reaction_id')) is str and fields['cached_reaction_id'] in reaction_clips else None)
                        from .character_director import DELIVERIES
                        for key, allowed in (('tts_model', {'s2.1-pro-free', 's2.1-pro', 'drama-3'}),
                                ('tts_delivery_id', DELIVERIES),
                                ('tts_fallback_reason', {'none', 'offline', 'unsupported_model', 'unvalidated', 'invalid_plan', 'plain_policy'})):
                            trace[key] = fields.get(key) if fields.get(key) in allowed else None
                        trace['tts_soft_applied'] = fields.get('tts_soft_applied') if type(fields.get('tts_soft_applied')) is bool else None
                        mechanisms = {'plain_fallback','fish_s2_allowlist_v1','fish_character_drama3_v1','fish_character_s2_v1'}
                        trace.update(tts_requested_emotion=fields.get('tts_requested_emotion') if fields.get('tts_requested_emotion') in EMOTIONS else None,
                            tts_mechanism=fields.get('tts_mechanism') if fields.get('tts_mechanism') in mechanisms else None,
                            tts_override_soft=fields.get('tts_override_soft') if type(fields.get('tts_override_soft')) is bool else None,
                            tts_backend=fields.get('tts_backend') if fields.get('tts_backend') in ('fish','synthetic','piper') else None,
                            emitted_emotion=self._data['emotion'], emission_status='started')
                    if self._current_expression_turn():
                        notice = fields.get("notice") is True
                        self._notice_restore = (
                            self._emotion_generation, turn, self._data["emotion"],
                            self._data["emotion_validation"]) if notice else None
                        if notice and self.character_life:
                            prior = self._data.get("character")
                            self._notice_restore += (dict(prior) if prior is not None else None,)
                        emotion = "neutral" if notice else fields.get("emotion", "neutral")
                        validation = "notice" if notice else fields.get("emotion_validation", "none")
                        if emotion not in EMOTIONS:
                            emotion, validation = "neutral", "none"
                        if validation not in ("none", "manual", "validated", "degraded", "notice"):
                            emotion, validation = "neutral", "none"
                        self._data.update(emotion=emotion, emotion_validation=validation)
                        if self.character_life and self._data.get("expression_trace") is not None:
                            self._data["expression_trace"].update(emitted_emotion=emotion,
                                emission_status="started")
                        if self.character_life:
                            from .character_director import CharacterPlan
                            try:
                                plan = CharacterPlan.from_public(fields.get("character_plan"))
                                self._data["character"] = plan.public() if plan.face_emotion == emotion and not notice else None
                            except ValueError:
                                self._data["character"] = None
                elif kind in ("ended", "cancelled", "error"):
                    if kind == "ended":
                        self._staged_expression = None
                    self._idle(kind)
                self._record(kind)
                if self._on_playback_event is not None:
                    self._on_playback_event(kind, self._data["turn_id"], self.clock())

        self.voice.cancel_check, self.voice.emit = check, emit
        if (isinstance(self.voice, IntegrationVoice) and self.diagnostics is not None
                and (self.character_life or self.diagnostics.enabled)):
            def timing(stage, code, *, at=None, **metrics):
                # Cancel/error observations are allowed through the old worker's
                # turn gate; they cannot change its face or a newer receipt.
                if self._closed or cancellation.is_set() and metrics.get('outcome') not in ('cancelled', 'error'):
                    return
                self.diagnostics.record(stage, code, turn=turn, at=at, **metrics)
                with self._lock:
                    trace = self._data.get('expression_trace')
                    if self._active and turn == self._turn and type(trace) is dict:
                        trace.update(_playback_trace(metrics))
            self.voice.on_timing, self.voice.timing_clock = timing, self.clock
        with self._lock:
            self.voice.expression_metadata = dict(
                emotion=self._data["emotion"] if mode == "manual" else "neutral",
                emotion_validation="manual" if mode == "manual" else "none")
        if self._feedback is not None:
            self.voice.expression_metadata.update(caption_payload=dict(self._feedback),
                emotion=self._data['emotion'], emotion_validation='manual')
        app = FeedbackApp if self._feedback is not None else RepeatApp if self._repeat else IntegrationApp
        instance = app(self.brain, self.client, self.config,
                       face=SessionFace(), voice=self.voice, cancel_check=check)
        if self._feedback_event is not None and isinstance(instance, FeedbackApp):
            instance.cached_event = self._feedback_event
        if self._feedback_candidate is not None and isinstance(instance, FeedbackApp):
            instance.cached_candidate = self._feedback_candidate
        if not self._repeat and self._feedback is None:
            instance.stage_reply = stage_reply
            instance.input_provider = self._turn_input
            if self.diagnostics is not None:
                instance.trace_stage = lambda stage, code="ok", **kw: self.diagnostics.record(
                    stage, code, turn=turn, **kw)
        return instance

    def start(self, message="A synthetic question"):
        return self._start_turn(message=message)

    def start_typed(self, message):
        """Bypass live voice.listen for exactly one turn, keeping normal cancellation and speech."""
        if type(message) is not str or not message.strip() or len(message) > 512:
            return False

        def typed(check):
            check()
            return message.strip()

        return self._start_turn(input_provider=typed, typed=True)

    def start_with_input(self, provider):
        """One request-local input provider in the SAME worker, brain and voice.

        Provider receives the current cancellation check. It may return an
        empty transcript; it must never call start() or create another engine.
        Ordinary start/repeat clear this provider, preventing stale reuse.
        """
        if not callable(provider):
            return False
        return self._start_turn(input_provider=provider)

    def repeat(self):
        """Admit one cached playback turn; empty/closed/busy returns False."""
        if not getattr(self.voice, "has_cache", False):
            return False
        return self._start_turn(repeat=True)

    def _start_turn(self, *, message=None, repeat=False, input_provider=None, typed=False, feedback=None, feedback_event=None,
                    feedback_candidate=None):
        if self._closed or self.worker.busy:
            return False
        self._repeat = repeat
        self._turn_subtitle_generation = self._subtitle_generation
        self._feedback = feedback
        self._feedback_event = feedback_event
        self._feedback_candidate = feedback_candidate
        self._active_captions = {}
        self._active_caption_asset = None
        self._turn_input = input_provider
        self._input_kind = "voice" if input_provider is not None and not typed else "text"
        with self._lock:
            self._invalidate_expression()
            self._turn_mode = self._data["emotion_mode"]
            self._turn_emotion_generation = self._emotion_generation
            self._turn = self.worker.turn + 1
            if self.character_life:
                trace = self._retained_expression_trace
                self._data["expression_trace"] = (
                    dict(trace, emitted_emotion=None, emission_status="waiting", replayed=True, turn=self._turn)
                    if repeat and trace is not None and self._data["emotion_mode"] == "auto" else None)
            if self.diagnostics is not None:
                self.diagnostics.begin(self._turn, turn_id=f"{self.session_id}:{self._turn}")
            self._active = True
            self._started = None
            self._data.update(turn_id=f"{self.session_id}:{self._turn}",
                              utterance_id=f"{self.session_id}:{self._turn}:1",
                              phase="idle", playback="idle", position=0.0, cues=[])
            self._record("turn_started")
        self.expression_client.reset()
        self.brain.client = self.expression_client if self._turn_mode == "auto" or self.character_life else self.client
        if not repeat:
            self.voice.message = message
        return self.worker.start()

    def cancel(self):
        if hasattr(self.voice, "invalidate_pending"):
            result = self.voice.invalidate_pending(self.worker.cancel)
        else:
            result = self.worker.cancel()
        with self._lock:
            self._active = False
            self._idle("cancelled")
            self._record("cancelled")
        return result

    def poll(self):
        items = self.worker.poll()
        if self._browser_seen is not None and self.busy and self.clock() - self._browser_seen > self.disconnect_timeout:
            self.cancel()
        for item in items:
            if item.kind == "cancel_requested":
                with self._lock:
                    self._active = False
                    self._idle("cancelled")
                    self._record(item.code or "cancelled")
            if item.kind == "finished":
                if self.diagnostics is not None:
                    self.diagnostics.finish(item.code)
                self._turn_input = None
                with self._lock:
                    self._active = False
                    status = self._data["playback"]
                    if (self.character_life and item.code == "ok" and not self._repeat
                            and self._data.get("expression_trace") is not None
                            and self._data["expression_trace"]["emitted_emotion"] is not None
                            and getattr(self.voice, "has_cache", False) is True):
                        # Only the worker's completed success can promote the
                        # diagnostic associated with the retained repeat WAV.
                        # A staged/cancelled replacement must not overwrite it.
                        self._retained_expression_trace = dict(self._data["expression_trace"])
                    if item.code not in ("ok", "empty_stt", "cancelled"):
                        status = "error"
                    elif item.code == "cancelled":
                        status = "cancelled"
                    self._idle(status)
                    self._record("finished")
                if self._pending_reset:
                    self._reset_now()
        return items

    def _reset_now(self):
        self.brain.reset()
        self.expression_client.reset()
        if hasattr(self.voice, "clear_cache"):
            self.voice.clear_cache()
        self._pending_reset = False
        with self._lock:
            self._invalidate_expression(neutral=True)
            self._retained_expression_trace = None
            if self.character_life:
                self._data["expression_trace"] = None
            self._idle("idle")
            self._record("reset")

    def reset(self):
        with self._lock:
            self._invalidate_expression(neutral=True)
            self._record("expression_reset")
        if self.busy:
            self._pending_reset = True
            self.cancel()
        else:
            self._reset_now()

    def close(self):
        if self._closed:
            return
        self.cancel()
        self._closed = True
        if hasattr(self.voice, "clear_cache"):
            self.voice.clear_cache()
        self.worker.close()
        thread = self.worker._thread
        if thread is not None:
            thread.join(timeout=1.0)

        def cleanup():
            try:
                if thread is not None and thread.is_alive():
                    thread.join()  # daemon cleanup only; never block the owner UI.
                if self.voice.close() is False:
                    self._cleanup_failed = True
                close = getattr(self.client, "close", None)
                if close is not None and close() is False:
                    self._cleanup_failed = True
            except BaseException:
                self._cleanup_failed = True
                raise
            finally:
                self._cleanup_done.set()

        if thread is not None and thread.is_alive():
            Thread(target=cleanup, daemon=True, name="bmo-owned-cleanup").start()
        else:
            cleanup()

    def cleanup_snapshot(self):
        stopped = not self.worker.worker_alive
        complete = self._closed and stopped and self._cleanup_done.is_set() and not self._cleanup_failed
        return dict(resources_cleaned=complete, worker_stopped=stopped,
                    voice_client_closed=self._cleanup_done.is_set() and not self._cleanup_failed,
                    code="resources_cleaned" if complete else "session_cleanup_pending")
