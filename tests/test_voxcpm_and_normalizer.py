import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import soundfile as sf

APP_DIR = Path(__file__).resolve().parent.parent / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core.asset_loader import prepare_clean_voice_reference
from core.text_normalizer import load_glossary, normalize_indonesian_tts, save_glossary
from core.video_cutter import find_ffmpeg
from engine.draft_tts_engine import DraftTTSEngine
from engine.voxcpm_engine import VoxCPMEngine


def _run_ffmpeg_cmd(cmd):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags, check=True)


class TestVoxCPMAndNormalizer(unittest.TestCase):
    def test_normalize_indonesian_tts_and_glossary(self):
        text = (
            "[PAUSE:1.0] Dr. Budi punya Rp 50.000 dan $500 yg naik 75% atau 12,5% "
            "dari 1945 sampai 2026 di Tokyo."
        )
        out = normalize_indonesian_tts(text, glossary={"Tokyo": "To-kyo"})
        self.assertIn("[PAUSE:1.0]", out)
        self.assertIn("dokter", out.lower())
        self.assertIn("lima puluh ribu rupiah", out.lower())
        self.assertIn("lima ratus dolar", out.lower())
        self.assertIn("tujuh puluh lima persen", out.lower())
        self.assertIn("dua belas koma lima persen", out.lower())
        self.assertIn("yang", out.lower())
        self.assertIn("seribu sembilan ratus empat puluh lima", out.lower())
        self.assertIn("dua ribu dua puluh enam", out.lower())
        self.assertIn("To-kyo", out)

    def test_glossary_roundtrip_temp_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            gpath = Path(tmp) / "glossary.json"
            save_glossary({"Tokyo": "To-kyo", "Ragnar": "Rag-nar"}, path=gpath)
            self.assertEqual(load_glossary(path=gpath), {"Tokyo": "To-kyo", "Ragnar": "Rag-nar"})

    def test_voxcpm_split_long_text_clauses(self):
        sentence = (
            "Ketika malam tiba di pelabuhan tua yang sunyi dan berangin kencang sekali, "
            "seorang kapten kapal berjalan perlahan menuju dermaga kayu yang basah oleh hujan; "
            "ia menatap cakrawala gelap sambil mengingat janji lama kepada keluarganya."
        )
        chunks = VoxCPMEngine._split_long_text(sentence)
        self.assertGreaterEqual(len(chunks), 2)
        for ch in chunks:
            self.assertLessEqual(len(ch.split()), VoxCPMEngine.SAFE_CHUNK_WORDS)
        self.assertTrue(chunks[0].endswith(",") or chunks[0].endswith(";"))

    def test_voxcpm_trim_edge_silence_preserves_pauses_in_generate(self):
        sr = 24000
        lead_sil = np.zeros(int(sr * 1.0), dtype=np.float32)
        speech = (0.25 * np.sin(2.0 * np.pi * 220.0 * np.arange(int(sr * 0.6)) / sr)).astype(np.float32)
        trail_sil = np.zeros(int(sr * 1.0), dtype=np.float32)
        wav = np.concatenate([lead_sil, speech, trail_sil])

        t_lead = VoxCPMEngine._trim_edge_silence(wav, sr, trim_leading=False, trim_trailing=True)
        self.assertEqual(float(np.max(np.abs(t_lead[: int(sr * 0.5)]))), 0.0)
        self.assertLess(t_lead.size, wav.size)

        t_trail = VoxCPMEngine._trim_edge_silence(wav, sr, trim_leading=True, trim_trailing=False)
        self.assertEqual(float(np.max(np.abs(t_trail[-int(sr * 0.5):]))), 0.0)
        self.assertLess(t_trail.size, wav.size)

        eng = VoxCPMEngine()
        eng.model = MagicMock()
        eng.model.tts_model.sample_rate = sr
        eng._get_prompt_cache = MagicMock(return_value={})
        chunk_speech = (0.3 * np.sin(2.0 * np.pi * 220.0 * np.arange(int(sr * 0.5)) / sr)).astype(np.float32)
        chunk_wav = np.concatenate([np.zeros(int(sr * 0.8), dtype=np.float32), chunk_speech, np.zeros(int(sr * 0.8), dtype=np.float32)])
        eng._generate_stable_chunk = MagicMock(return_value=chunk_wav)

        out_both = eng.generate("[PAUSE:0.7] Halo dunia [PAUSE:0.7]", reference_wav="ref.wav", trim_silence=True)
        self.assertGreaterEqual(out_both.size, int(sr * 3.4))
        out_none = eng.generate("Halo dunia", reference_wav="ref.wav", trim_silence=True)
        self.assertLess(out_none.size, int(sr * 0.8))

    def test_prepare_clean_voice_reference_mp3_and_cache(self):
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            self.skipTest("FFmpeg tidak tersedia")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mp3_path = tmp_path / "ref_sample.mp3"
            _run_ffmpeg_cmd([
                ffmpeg, "-y", "-f", "lavfi", "-i", "sine=frequency=330:duration=1.0",
                "-ac", "2", "-ar", "44100", "-c:a", "libmp3lame", str(mp3_path),
            ])
            wav1 = prepare_clean_voice_reference(mp3_path, clean_audio=True)
            self.assertTrue(wav1.is_file())
            self.assertEqual(wav1.parent.name, "_ref_cache")
            info = sf.info(str(wav1))
            self.assertEqual((info.samplerate, info.channels, info.subtype), (48000, 1, "PCM_16"))
            mtime1 = wav1.stat().st_mtime_ns
            wav2 = prepare_clean_voice_reference(mp3_path, clean_audio=True)
            self.assertEqual(wav1, wav2)
            self.assertEqual(wav2.stat().st_mtime_ns, mtime1)

    def test_draft_tts_engine_generate_and_sapi_fallback(self):
        sr = 48000
        synth_speech = (0.25 * np.sin(2.0 * np.pi * 260.0 * np.arange(int(sr * 0.6)) / sr)).astype(np.float32)

        with tempfile.TemporaryDirectory() as tmp:
            out_wav = Path(tmp) / "draft_out.wav"
            eng = DraftTTSEngine(voice="id-ID-ArdiNeural")
            eng.load()
            self.assertEqual(eng.model, "ready")
            self.assertEqual(eng.check_environment()["device"], "draft")

            # Verify Edge-TTS failure falls back cleanly to SAPI
            with patch.object(eng, "_synthesize_edge_tts", side_effect=RuntimeError("offline")), \
                 patch.object(eng, "_synthesize_sapi_offline", return_value=synth_speech) as mock_sapi:
                wav = eng.generate(
                    "[PAUSE:0.4] Rp 50.000 di Tokyo",
                    output_wav=str(out_wav),
                    glossary={"Tokyo": "To-kyo"},
                )
                mock_sapi.assert_called_once()
                spoken_arg = mock_sapi.call_args[0][0]
                self.assertIn("lima puluh ribu rupiah", spoken_arg.lower())
                self.assertIn("To-kyo", spoken_arg)
                self.assertTrue(out_wav.is_file())
                self.assertGreater(wav.size, int(sr * 0.9))


if __name__ == "__main__":
    unittest.main()
