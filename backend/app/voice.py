import os
import asyncio
import io
import wave
import tempfile
import numpy as np
from typing import Dict, Any, Optional
from .config import (
    KOKORO_MODEL_PATH, KOKORO_VOICES_PATH, DEFAULT_VOICE,
    PIPER_BIN, PIPER_MODEL, WHISPER_URL
)

_kokoro_instance = None
_kokoro_init_attempted = False

# Mapping of language codes to Kokoro neural voices and phonemizer language identifiers
LANGUAGE_VOICE_MAP = {
    "en": {"voice": "af_heart", "lang": "en-us", "name": "English"},
    "es": {"voice": "ef_dora", "lang": "es", "name": "Spanish"},
    "fr": {"voice": "ff_siwis", "lang": "fr-fr", "name": "French"},
    "it": {"voice": "if_sara", "lang": "it", "name": "Italian"},
    "ja": {"voice": "jf_alpha", "lang": "ja", "name": "Japanese"},
    "zh": {"voice": "zf_xiaobei", "lang": "cmn", "name": "Chinese"},
    "pt": {"voice": "pf_dora", "lang": "pt-br", "name": "Portuguese"},
    "hi": {"voice": "hf_alpha", "lang": "hi", "name": "Hindi"}
}


def _patch_kokoro_speed_type(kokoro_cls):
    """Ensure speed input tensor matches the ONNX model's expected dtype (float32)."""
    orig_create_audio = kokoro_cls._create_audio

    def patched_create_audio(self, phonemes, voice, speed):
        tokens = np.array(self.tokenizer.tokenize(phonemes[:510]), dtype=np.int64)
        voice_vec = voice[len(tokens)]
        tokens_padded = [[0, *tokens, 0]]
        input_names = [i.name for i in self.sess.get_inputs()]

        speed_dtype = np.float32
        for inp in self.sess.get_inputs():
            if inp.name == "speed":
                if "int" in inp.type:
                    speed_dtype = np.int32
                elif "float" in inp.type:
                    speed_dtype = np.float32

        if "input_ids" in input_names:
            inputs = {
                "input_ids": tokens_padded,
                "style": np.array(voice_vec, dtype=np.float32),
                "speed": np.array([speed], dtype=speed_dtype),
            }
        else:
            inputs = {
                "tokens": tokens_padded,
                "style": voice_vec,
                "speed": np.ones(1, dtype=np.float32) * speed,
            }

        audio = self.sess.run(None, inputs)[0]
        if hasattr(audio, "squeeze"):
            audio = audio.squeeze()
        return audio, 24000

    kokoro_cls._create_audio = patched_create_audio


def get_kokoro():
    global _kokoro_instance, _kokoro_init_attempted
    if _kokoro_instance is None and not _kokoro_init_attempted:
        _kokoro_init_attempted = True
        try:
            from kokoro_onnx import Kokoro
            _patch_kokoro_speed_type(Kokoro)
            if os.path.exists(KOKORO_MODEL_PATH) and os.path.exists(KOKORO_VOICES_PATH):
                _kokoro_instance = Kokoro(KOKORO_MODEL_PATH, KOKORO_VOICES_PATH)
                print("[AIME Voice] Initialized Kokoro-82M TTS engine successfully.")
        except Exception as e:
            print(f"[AIME Voice] Failed to load Kokoro TTS: {e}")
            _kokoro_instance = None
    return _kokoro_instance


def _samples_to_wav_bytes(samples: np.ndarray, sample_rate: int = 24000) -> bytes:
    """Encode float32 audio samples into standard 16-bit PCM WAV bytes."""
    if hasattr(samples, "squeeze"):
        samples = samples.squeeze()
    samples = np.clip(samples, -1.0, 1.0)
    pcm = (samples * 32767).astype(np.int16).tobytes()

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


async def synthesize_speech_wav(text: str, voice: Optional[str] = None, language: str = "en") -> bytes:
    """
    Synthesize natural neural speech with Kokoro-82M.
    Supports English, Spanish, French, Italian, Japanese, Chinese, Portuguese, and Hindi.
    """
    clean_text = text.replace("*", "").replace("#", "").replace("`", "").strip()
    if not clean_text:
        clean_text = "Okay!"

    lang_code = language.lower() if language else "en"
    lang_info = LANGUAGE_VOICE_MAP.get(lang_code, LANGUAGE_VOICE_MAP["en"])
    selected_voice = voice or lang_info["voice"]
    kokoro_lang = lang_info["lang"]

    kokoro = get_kokoro()
    if kokoro:
        try:
            loop = asyncio.get_event_loop()
            def _synth():
                # Pass specific phonemizer language flag to Kokoro
                samples, sample_rate = kokoro.create(clean_text, voice=selected_voice, speed=1.0, lang=kokoro_lang)
                return _samples_to_wav_bytes(samples, sample_rate)

            wav_bytes = await loop.run_in_executor(None, _synth)
            if wav_bytes:
                return wav_bytes
        except Exception as e:
            print(f"[AIME Voice] Kokoro synthesis error ({e}), trying fallback...")

    # Fallback to Piper TTS for English if needed
    if os.path.exists(PIPER_BIN) and os.path.exists(PIPER_MODEL):
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            out_path = tmp.name
        try:
            proc = await asyncio.create_subprocess_exec(
                PIPER_BIN,
                "--model", PIPER_MODEL,
                "--output_file", out_path,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            await proc.communicate(input=clean_text.encode("utf-8"))
            if os.path.exists(out_path):
                with open(out_path, "rb") as f:
                    return f.read()
        finally:
            if os.path.exists(out_path):
                try:
                    os.remove(out_path)
                except Exception:
                    pass

    return b""


async def transcribe_audio_bytes(audio_bytes: bytes, suffix: str = ".wav", language: Optional[str] = None) -> Dict[str, Any]:
    """Transcribe audio via the local whisper.cpp server with multilingual auto-detection or language hint."""
    import httpx
    try:
        form_data = {"response_format": "json", "temperature": "0.0"}
        if language and language != "auto":
            form_data["language"] = language

        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{WHISPER_URL}/inference",
                files={"file": (f"speech{suffix}", audio_bytes, "audio/wav")},
                data=form_data,
            )
            resp.raise_for_status()
            text = (resp.json().get("text") or "").strip()
            if (text.startswith("[") and text.endswith("]")) or (text.startswith("(") and text.endswith(")")):
                text = ""
            return {"text": text}
    except Exception as e:
        return {"text": "", "error": f"STT service error: {e}"}
