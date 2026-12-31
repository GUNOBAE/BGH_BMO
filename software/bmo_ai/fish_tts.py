"""Optional Fish Audio WAV output for BMO; no extra dependencies or implicit fallback.

Only Fish gets the spoken reply. GPT chat and OpenAI transcription remain in
existing modules. Keys are supplied in memory or read at call time from
FISH_API_KEY; no secrets enter config or logs.
"""
from __future__ import annotations

import json
import math
import os
import re
import struct
import socket
from threading import Event, Thread
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from . import audio

FISH_TTS_URL = "https://api.fish.audio/v1/tts"
FISH_MODELS = frozenset(("s2.1-pro-free", "s2.1-pro", "drama-3"))
AARON_BMO_VOICE_ID = "106f41ea392c4cc48c6eee76f69ff17e"
# This exact direction was preferred in Aaron Soft listening samples 1 and 2.
SOFT_AARON_DIRECTION = "[gentle, warm, slightly lower pitch, still lightly playful] "
DELIVERY_MODES = frozenset(("soft", "plain"))


class _NoFreeRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        raise audio.AudioSynthesisError("Free-only speech refuses HTTP redirects.", "fish_redirect")


# The Fish WAV transport may use placeholder sizes instead of actual bytes.
FISH_RIFF_PLACEHOLDER = 4294967076
FISH_DATA_PLACEHOLDER = 4294967040
# The unsigned RIFF size counts everything after its first eight bytes.
_MAX_FISH_HEADER = 8 + 0xFFFFFFFF - FISH_DATA_PLACEHOLDER


class _ResponseCancellation:
    """Interrupt only this opened HTTP response's socket on cancellation.

    urllib exposes the already-owned socket through HTTPResponse.fp/raw. We
    never close an unrelated descriptor, retry, or leave a downloader running
    after returning. Initial DNS/connect/header wait retains the configured
    urllib timeout; after response acquisition cancellation interrupts a read.
    """
    def __init__(self,response,check):
        self.check,self.done,self.error=check,Event(),None
        self.thread=None
        handle=getattr(response,'fp',None)
        raw=getattr(handle,'raw',None)
        owned=getattr(raw,'_sock',None)
        if check is not None and isinstance(owned,socket.socket):
            self.socket=owned
            self.thread=Thread(target=self._watch,name='bmo-fish-cancel',daemon=True)
            self.thread.start()

    def _watch(self):
        while not self.done.wait(.02):
            try:
                self.check()
            except BaseException as error:
                self.error=error
                try:
                    self.socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                return

    def checked(self):
        if self.error is not None:
            raise self.error
        if self.check is not None:
            self.check()

    def close(self):
        self.done.set()
        if self.thread is not None:
            self.thread.join(timeout=.1)


def _fish_pcm_offset(header):
    """Return Fish's PCM offset, zero for other WAVs or None for a split header.

    New responses include one opaque, word-padded fshw chunk. Their RIFF
    placeholder grows by exactly that chunk's size. Some existing adapters
    restore the original RIFF marker before passing on the same extended WAV.
    Both forms must have the exact data marker at the computed boundary.
    """
    if len(header) < 12:
        return None
    if header[:4] != b"RIFF" or header[8:12] != b"WAVE":
        return 0
    riff_size = struct.unpack_from("<I", header, 4)[0]
    if riff_size <= audio.MAX_AUDIO_BYTES - 8 or riff_size == 0xFFFFFFFF:
        return 0
    error = "Fish WAV has an invalid streaming header."
    declared = 8 + riff_size - FISH_DATA_PLACEHOLDER
    if riff_size != FISH_RIFF_PLACEHOLDER and (declared <= 52 or declared % 2):
        raise audio.AudioValidationError(error, "invalid_wav")
    if len(header) < 44:
        return None
    if header[12:20] != b"fmt \x10\0\0\0":
        raise audio.AudioValidationError(error, "invalid_wav")
    offset = 44
    if header[36:40] == b"fshw":
        length = struct.unpack_from("<I", header, 40)[0]
        offset = 52 + length + length % 2
        if not length or offset > _MAX_FISH_HEADER:
            raise audio.AudioValidationError(error, "invalid_wav")
    if riff_size != FISH_RIFF_PLACEHOLDER and declared != offset:
        raise audio.AudioValidationError(error, "invalid_wav")
    if len(header) < offset:
        return None
    if struct.unpack_from("<4sI", header, offset - 8) != (b"data", FISH_DATA_PLACEHOLDER):
        raise audio.AudioValidationError(error, "invalid_wav")
    return offset


def _normalize_fish_wav(path):
    """Replace only verified Fish size markers before full PCM validation."""
    length = path.stat().st_size
    if not 44 <= length <= audio.MAX_AUDIO_BYTES:
        return
    with path.open("r+b") as handle:
        offset = _fish_pcm_offset(handle.read(_MAX_FISH_HEADER))
        if offset == 0:
            return
        if offset is None or offset >= length:
            raise audio.AudioValidationError("Incomplete Fish WAV stream.", "invalid_wav")
        handle.seek(4)
        handle.write(struct.pack("<I", length - 8))
        handle.seek(offset - 4)
        handle.write(struct.pack("<I", length - offset))


def _error_for_http_status(status: int) -> audio.AudioSynthesisError:
    """Only fixed safe error messages. Never display provider payloads or headers."""
    messages = {
        400: ("fish_request", "Fish Audio rejected the synthesis request; check the model and voice ID."),
        401: ("fish_authentication", "Fish Audio authentication failed; check FISH_API_KEY."),
        402: ("fish_balance", "Fish Audio has insufficient balance or credits. Check billing before retrying."),
        403: ("fish_permission", "Fish Audio denied access to this voice or model."),
        404: ("fish_model", "Fish Audio could not find the selected voice or model."),
        422: ("fish_request", "Fish Audio rejected the voice or text settings."),
        429: ("fish_rate_limit", "Fish Audio rate or usage limit reached; do not retry immediately."),
    }
    code, message = messages.get(status, (
        "fish_server" if status >= 500 else "fish_request",
        "Fish Audio is temporarily unavailable." if status >= 500 else "Fish Audio rejected the request.",
    ))
    return audio.AudioSynthesisError(message, code)


def synthesize_wav(
    text: str,
    *,
    model: str = "s2.1-pro-free",
    reference_id: str = AARON_BMO_VOICE_ID,
    timeout: float = 30.0,
    download_timeout: float = 60.0,
    cancel_check=None,
    api_key=None,
    on_timing=None,
    clock=time.monotonic,
    free_only=False,
    on_chunk=None,
):
    """Call Fish once and return a validated temporary WAV path.

    The caller owns the returned file and MUST delete it. HTTP requests never
    retry or switch providers. The explicit model header prevents accidental
    use of Fish's paid default when requesting the free model.
    """
    if type(free_only) is not bool or free_only and model != "s2.1-pro-free":
        raise audio.AudioValidationError("Free-only speech requires the exact free model.", "invalid_fish_model")
    if not isinstance(text, str):
        raise audio.AudioValidationError("Speech input must be text.", "invalid_speech_text")
    if not text.strip():
        raise audio.AudioValidationError("Speech input must not be empty.", "invalid_speech_text")
    if len(text) > audio.MAX_SPEECH_CHARACTERS:
        raise audio.AudioValidationError("Speech input exceeds 4096 characters.", "speech_text_too_long")
    if model not in FISH_MODELS:
        raise audio.AudioValidationError("BMO_FISH_MODEL must select a supported Fish model.", "invalid_fish_model")
    if not isinstance(reference_id, str) or not re.fullmatch(r"[a-f0-9]{32}", reference_id):
        raise audio.AudioValidationError("BMO_FISH_VOICE_ID must be a 32-character lowercase hex ID.", "invalid_fish_voice")
    for duration in (timeout, download_timeout):
        if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration) or not 0 < duration <= 300:
            raise audio.AudioValidationError("Fish Audio timeouts must be finite values between 0 and 300 seconds.", "invalid_fish_timeout")
    selected = os.environ.get("FISH_API_KEY", "") if api_key is None else api_key
    key = selected.strip() if type(selected) is str else ""
    if (not key or len(key) > 4096 or any(not 33 <= ord(c) <= 126 for c in key)
            or key == "YOUR_KEY_HERE" or key.startswith("YOUR_FISH")):
        raise audio.AudioSynthesisError("Set FISH_API_KEY before selecting Fish Audio.", "missing_fish_key")
    if cancel_check is not None:
        cancel_check()
    request = Request(
        FISH_TTS_URL,
        data=json.dumps({"text": text, "reference_id": reference_id, "format": "wav"}, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "model": model},
        method="POST",
    )
    path = audio._new_wav(audio.AudioSynthesisError)
    succeeded = False
    def observed(code):
        if on_timing is not None:
            try:
                stamp = clock()
                if type(stamp) in (int, float) and math.isfinite(stamp) and stamp >= 0:
                    on_timing("fish", code, at=stamp)
            except Exception:
                pass  # Observation cannot retry or break a paid request.
    try:
        deadline = time.monotonic() + download_timeout
        try:
            opener = build_opener(_NoFreeRedirect()).open if free_only else urlopen
            with opener(request, timeout=timeout) as response:
                cancellation = _ResponseCancellation(response,cancel_check if on_chunk is not None else None)
                try:
                    out = path.open("wb")
                except OSError:
                    cancellation.close()
                    raise audio.AudioSynthesisError("Cannot save synthesized audio. Check storage.", "audio_storage_failed") from None
                try:
                    with out:
                        count = 0
                        while True:
                            cancellation.checked()
                            if cancel_check is not None:
                                cancel_check()
                            if time.monotonic() >= deadline:
                                raise audio.AudioSynthesisError("Fish speech download timed out.", "audio_download_timeout")
                            # Available-byte reads permit validated PCM playback
                            # without waiting for a complete 64 KiB buffer.
                            reader = getattr(response, 'read1', response.read) if on_chunk is not None else response.read
                            try:
                                chunk = reader(1 if count == 0 else 4096 if on_chunk is not None else 65536)
                            except OSError:
                                cancellation.checked()
                                raise
                            cancellation.checked()
                            if cancel_check is not None:
                                cancel_check()
                            if time.monotonic() >= deadline:
                                raise audio.AudioSynthesisError("Fish speech download timed out.", "audio_download_timeout")
                            if not chunk:
                                break
                            if not isinstance(chunk, bytes) or count + len(chunk) > audio.MAX_AUDIO_BYTES:
                                raise audio.AudioSynthesisError("Fish speech download is invalid or too large.", "speech_download_too_large")
                            if count == 0:
                                observed("audio_first_byte")
                            try:
                                out.write(chunk)
                            except OSError:
                                raise audio.AudioSynthesisError("Cannot save synthesized audio. Check storage.", "audio_storage_failed") from None
                            count += len(chunk)
                            if on_chunk is not None:
                                on_chunk(chunk)
                finally:
                    cancellation.close()
                observed("audio_downloaded")
        except HTTPError as error:
            raise _error_for_http_status(error.code) from None
        except URLError:
            raise audio.AudioSynthesisError("Cannot connect to Fish Audio. Check network.", "fish_connection") from None
        except TimeoutError:
            raise audio.AudioSynthesisError("Fish Audio timed out. Check network.", "fish_timeout") from None
        except OSError:
            raise audio.AudioSynthesisError("Fish Audio connection failed. Check network.", "fish_connection") from None
        _normalize_fish_wav(path)
        info = audio._wav_info(path, allow_streaming_header=True)
        if info["duration_seconds"] > 300:
            raise audio.AudioValidationError("Synthesized speech exceeds five minutes.", "speech_audio_too_long")
        if cancel_check is not None:
            cancel_check()
        observed("audio_validated")
        succeeded = True
        return path
    finally:
        if not succeeded:
            audio._discard(path, suppress=True)


def speak(
    text: str,
    *,
    device: str | None = None,
    model: str = "s2.1-pro-free",
    reference_id: str = AARON_BMO_VOICE_ID,
    timeout: float = 30.0,
    download_timeout: float = 60.0,
    gain: float = 1.0,
    name_mode: str = "beemo",
    delivery: str = "soft",
    on_playback_start=None,
    cancel_check=None,
) -> None:
    """Synthesize via Fish, validate WAV and play once through existing ALSA."""
    if not isinstance(text, str):
        raise audio.AudioValidationError("Speech input must be text.", "invalid_speech_text")
    if not text.strip():
        return
    from .safe_playback import play_wav, validate_gain
    from .pronunciation import spoken_bmo_name
    validate_gain(gain)
    if not isinstance(delivery, str) or delivery not in DELIVERY_MODES:
        raise audio.AudioValidationError("Invalid Fish BMO delivery mode.", "invalid_fish_delivery")
    try:
        spoken_text = spoken_bmo_name(text, name_mode)
        if delivery == "soft":
            spoken_text = SOFT_AARON_DIRECTION + spoken_text
    except ValueError:
        raise audio.AudioValidationError("Invalid Fish BMO name pronunciation mode.", "invalid_name_mode") from None
    audio._device_args(device)
    path = synthesize_wav(
        spoken_text, model=model, reference_id=reference_id,
        timeout=timeout, download_timeout=download_timeout,
        cancel_check=cancel_check,
    )
    succeeded = False
    try:
        play_wav(path, device=device, gain=gain,
                 on_playback_start=on_playback_start, cancel_check=cancel_check)
        succeeded = True
    finally:
        audio._discard(path, suppress=not succeeded)
