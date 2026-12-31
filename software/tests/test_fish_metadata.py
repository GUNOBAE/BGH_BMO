"""Fish WAV metadata, using only generated PCM and in-memory HTTP replies."""
import io
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from bmo_ai import audio, fish_tts
from bmo_ai.streaming_voice import PCMParser


PCM = struct.pack("<hhhh", 0, 123, -123, 0) * 128
DATA_MARK = fish_tts.FISH_DATA_PLACEHOLDER


def wav(metadata=None, *, sizes="fish"):
    fmt = struct.pack("<4sIHHIIHH", b"fmt ", 16, 1, 1, 16000, 32000, 2, 16)
    extra = b""
    if metadata is not None:
        extra = struct.pack("<4sI", b"fshw", len(metadata)) + metadata + bytes(len(metadata) % 2)
    riff, count = {
        "fish": (36 + len(extra) + DATA_MARK, DATA_MARK),
        "legacy": (fish_tts.FISH_RIFF_PLACEHOLDER, DATA_MARK),
        "finite": (36 + len(extra) + len(PCM), len(PCM)),
        "stream": (0xFFFFFFFF, 0xFFFFFFFF),
    }[sizes]
    return (b"RIFF" + struct.pack("<I", riff) + b"WAVE" + fmt + extra
            + struct.pack("<4sI", b"data", count) + PCM)


def changed(raw, offset, fmt, value):
    altered = bytearray(raw)
    struct.pack_into("<" + fmt, altered, offset, value)
    return bytes(altered)


class FishMetadataTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "speech.wav"
        for target in ("socket.socket.connect", "subprocess.Popen"):
            self.enterContext(patch(target, side_effect=AssertionError("offline only")))

    def download(self, raw, on_chunk=None):
        with patch.object(fish_tts, "urlopen", return_value=io.BytesIO(raw)) as send, \
                patch.object(audio, "_new_wav", return_value=self.path):
            try:
                return fish_tts.synthesize_wav("Hello", api_key="fixture", on_chunk=on_chunk)
            finally:
                send.assert_called_once()

    def test_odd_even_and_maximum_metadata_split_every_byte(self):
        for n in (1, 93, 94, 95, 210):
            with self.subTest(n=n):
                # Even a data marker embedded inside metadata is opaque.
                metadata = (struct.pack("<4sI", b"data", DATA_MARK) * 27)[:n]
                raw = wav(metadata)
                payload = bytearray()
                parser = PCMParser(lambda fmt, block: payload.extend(block))
                offset = len(raw) - len(PCM)
                for b in raw[:offset]:
                    parser.feed(bytes([b]))
                self.assertFalse(payload)
                parser.feed(PCM[:2])
                self.assertEqual(payload, PCM[:2])
                parser.feed(PCM[2:])
                parser.finish()
                self.assertEqual(payload, PCM)
                result = self.download(raw)
                self.assertEqual(result.read_bytes(), wav(metadata, sizes="finite"))
                self.assertEqual(audio._wav_info(result)["frames"], len(PCM) // 2)

    def test_player_and_final_file_agree_for_legacy_and_ordinary_headers(self):
        for sizes in ("fish", "legacy", "finite", "stream"):
            for metadata in (None, b"opaque metadata"):
                with self.subTest(sizes=sizes, metadata=metadata is not None):
                    raw = wav(metadata, sizes=sizes)
                    payload = bytearray()
                    parser = PCMParser(lambda fmt, block: payload.extend(block))
                    result = self.download(raw, parser.feed)
                    parser.finish()
                    self.assertEqual(payload, PCM)
                    expected = raw if sizes == "stream" else wav(metadata, sizes="finite")
                    self.assertEqual(result.read_bytes(), expected)
                    fish_tts._normalize_fish_wav(result)
                    self.assertEqual(result.read_bytes(), expected)

    def test_false_markers_and_invalid_headers_rejected_before_pcm(self):
        raw = wav(b"x" * 94)
        data = len(raw) - len(PCM) - 8
        for offset, fmt, value in (
            (4, "I", DATA_MARK + data + 2), (4, "I", DATA_MARK + data - 1),
            (4, "I", 0xFFFFFFFF), (4, "I", len(raw) - 8),
            (12, "4s", b"JUNK"), (16, "I", 18), (20, "H", 3), (28, "I", 42),
            (36, "4s", b"JUNK"), (40, "I", 92), (40, "I", 0xFFFFFFFF),
            (data, "4s", b"fmt "), (data + 4, "I", 0), (data + 4, "I", len(PCM)),
            (data + 4, "I", 0xFFFFFFFF),
        ):
            with self.subTest(offset=offset, value=value):
                damaged = changed(raw, offset, fmt, value)
                parser = PCMParser(lambda *_: self.fail("Invalid header reached PCM sink"))
                with self.assertRaises(audio.AudioValidationError):
                    parser.feed(damaged)
                    parser.finish()
                with self.assertRaises(audio.AudioValidationError):
                    self.download(damaged)
                self.assertFalse(self.path.exists())

    def test_truncated_header_empty_data_and_incomplete_frame(self):
        raw = wav(b"x" * 93)
        offset = len(raw) - len(PCM)
        for damaged in (raw[:11], raw[:42], raw[:offset - 1], raw[:offset], raw[:-1],
                        wav(b""), wav(b"x" * 211, sizes="legacy")):
            with self.subTest(size=len(damaged)):
                parser = PCMParser(lambda *_: None)
                with self.assertRaises(audio.AudioValidationError):
                    parser.feed(damaged)
                    parser.finish()
                with self.assertRaises(audio.AudioValidationError):
                    self.download(damaged)
                self.assertFalse(self.path.exists())
