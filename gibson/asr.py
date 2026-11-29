import asyncio
import os
from typing import Any, Dict, List, Optional, Union

# Try importing parakeet_mlx conditionally for Apple Silicon MLX models
try:
    from parakeet_mlx import from_pretrained
except ImportError:
    from_pretrained = None

SUPPORTED_MODELS: Dict[str, str] = {
    # Qwen3-ASR aliases
    "qwen3": "Qwen/Qwen3-ASR-1.7B-hf",
    "qwen": "Qwen/Qwen3-ASR-1.7B-hf",
    "qwen3-asr": "Qwen/Qwen3-ASR-1.7B-hf",
    "qwen3-asr-1.7b": "Qwen/Qwen3-ASR-1.7B-hf",
    "qwen/qwen3-asr-1.7b-hf": "Qwen/Qwen3-ASR-1.7B-hf",
    # VibeVoice aliases
    "vibevoice": "microsoft/VibeVoice-ASR-HF",
    "vibevoice-asr": "microsoft/VibeVoice-ASR-HF",
    "microsoft/vibevoice-asr-hf": "microsoft/VibeVoice-ASR-HF",
    # Parakeet aliases
    "parakeet": "mlx-community/parakeet-tdt-0.6b-v2",
    "parakeet-mlx": "mlx-community/parakeet-tdt-0.6b-v2",
    "mlx-community/parakeet-tdt-0.6b-v2": "mlx-community/parakeet-tdt-0.6b-v2",
}

AVAILABLE_MODELS_METADATA = [
    {
        "id": "Qwen/Qwen3-ASR-1.7B-hf",
        "name": "Qwen3 ASR (1.7B)",
        "provider": "Hugging Face / PyTorch",
        "parameters": "1.7B",
        "description": "State-of-the-art multilingual ASR covering 52 languages and dialects, robust under noisy conditions.",
        "url": "https://huggingface.co/Qwen/Qwen3-ASR-1.7B-hf",
    },
    {
        "id": "microsoft/VibeVoice-ASR-HF",
        "name": "Microsoft VibeVoice ASR",
        "provider": "Hugging Face / PyTorch",
        "parameters": "~8B",
        "description": "Unified speech-to-text model with speaker diarization and timestamping on up to 60-minute audio.",
        "url": "https://huggingface.co/microsoft/VibeVoice-ASR-HF",
    },
    {
        "id": "mlx-community/parakeet-tdt-0.6b-v2",
        "name": "Parakeet TDT (0.6B)",
        "provider": "Apple Silicon MLX",
        "parameters": "0.6B",
        "description": "Fast local speech recognition optimized for Apple Silicon (macOS ARM64).",
        "url": "https://huggingface.co/mlx-community/parakeet-tdt-0.6b-v2",
    },
]


def resolve_model_name(name: Optional[str] = None) -> str:
    """
    Resolve alias or environment variable into a canonical model ID.
    """
    if not name:
        name = os.getenv("ASR_MODEL", "mlx-community/parakeet-tdt-0.6b-v2")
        # If Parakeet is default but MLX isn't available, fall back to Qwen3
        if name == "mlx-community/parakeet-tdt-0.6b-v2" and from_pretrained is None:
            name = "Qwen/Qwen3-ASR-1.7B-hf"

    name_clean = name.strip()
    return SUPPORTED_MODELS.get(name_clean.lower(), name_clean)


class VibeVoiceResult:
    """
    Standardized result object returned by VibeVoiceASR.
    Provides a `.text` attribute for full backward-compatibility with existing
    consumers, as well as `.parsed` and `.raw` attributes for structured diarization.
    """

    def __init__(
        self,
        text: str,
        parsed: Optional[List[Dict[str, Any]]] = None,
        raw: Optional[str] = None,
    ):
        self.text = text
        self.parsed = parsed
        self.raw = raw

    def __str__(self) -> str:
        return self.text

    def __repr__(self) -> str:
        return f"VibeVoiceResult(text={self.text!r})"


class VibeVoiceASR:
    """
    Automatic Speech Recognition using microsoft/VibeVoice-ASR-HF.
    Unified speech-to-text model supporting transcription, speaker diarization,
    and timestamps on up to 60 minutes of audio.
    Provides a `.transcribe(audio_path, prompt=None)` interface compatible with Gibson's audio pipeline.
    """

    def __init__(
        self,
        model_id: str = "microsoft/VibeVoice-ASR-HF",
        device: Optional[str] = None,
        dtype: Optional[Any] = None,
        torch_dtype: Optional[Any] = None,
        model: Optional[Any] = None,
        processor: Optional[Any] = None,
    ):
        self.model_id = model_id
        target_dtype = dtype if dtype is not None else torch_dtype

        # If pre-instantiated model and processor are passed (e.g. mock or test)
        if model is not None and processor is not None:
            self.model = model
            self.processor = processor
            self.device = device or "cpu"
            self.dtype = target_dtype
            return

        import torch
        from transformers import AutoProcessor, VibeVoiceAsrForConditionalGeneration

        if device is None:
            if torch.cuda.is_available():
                self.device = "cuda"
            elif torch.backends.mps.is_available():
                self.device = "mps"
            else:
                self.device = "cpu"
        else:
            self.device = device

        if target_dtype is None:
            if self.device == "cuda":
                self.dtype = (
                    torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
                )
            elif self.device == "mps":
                self.dtype = torch.float16
            else:
                self.dtype = torch.float32
        else:
            self.dtype = target_dtype

        print(f"Loading VibeVoice ASR processor for '{self.model_id}'...")
        self.processor = AutoProcessor.from_pretrained(self.model_id)

        print(
            f"Loading VibeVoice ASR model weights for '{self.model_id}' (device={self.device}, dtype={self.dtype})..."
        )
        try:
            self.model = VibeVoiceAsrForConditionalGeneration.from_pretrained(
                self.model_id,
                dtype=self.dtype,
                device_map="auto" if self.device == "cuda" else None,
            )
            if self.device != "cuda" and hasattr(self.model, "to"):
                self.model.to(self.device)
        except Exception:
            self.model = VibeVoiceAsrForConditionalGeneration.from_pretrained(
                self.model_id,
                dtype=self.dtype,
            )
            if hasattr(self.model, "to"):
                self.model.to(self.device)

        if hasattr(self.model, "eval"):
            self.model.eval()
        print(f"VibeVoice ASR model '{self.model_id}' loaded successfully.")

    def transcribe(
        self,
        audio_path: str,
        prompt: Optional[Union[str, List[str]]] = None,
        max_new_tokens: int = 4096,
        **kwargs,
    ) -> VibeVoiceResult:
        """
        Transcribe an audio file at `audio_path`.
        Optionally accepts `prompt` for hotword or contextual biasing.
        Returns a `VibeVoiceResult` with `.text` and `.parsed` attributes.
        """
        import torch

        # Prepare inputs using processor helper
        inputs = self.processor.apply_transcription_request(
            audio=audio_path,
            prompt=prompt,
            **kwargs,
        )

        # Move tensors to model device & target dtype
        device = self.device
        dtype = self.dtype

        tensor_inputs = {}
        for k, v in inputs.items():
            if isinstance(v, torch.Tensor):
                if v.is_floating_point() and dtype is not None:
                    tensor_inputs[k] = v.to(device=device, dtype=dtype)
                else:
                    tensor_inputs[k] = v.to(device=device)
            else:
                tensor_inputs[k] = v

        with torch.no_grad():
            output_ids = self.model.generate(
                **tensor_inputs,
                max_new_tokens=max_new_tokens,
            )

        # Strip user prompt tokens from generated output
        input_len = tensor_inputs["input_ids"].shape[1]
        generated_ids = output_ids[:, input_len:]

        # Decode plain text
        transcription_list = self.processor.decode(
            generated_ids, return_format="transcription_only"
        )
        text = transcription_list[0].strip() if transcription_list else ""

        # Decode structured speaker and timestamp turns
        try:
            parsed = self.processor.decode(generated_ids, return_format="parsed")[0]
        except Exception:
            parsed = None

        # Decode raw string
        try:
            raw = self.processor.decode(generated_ids, return_format="raw")[0]
        except Exception:
            raw = None

        return VibeVoiceResult(text=text, parsed=parsed, raw=raw)


class Qwen3Result:
    """
    Standardized result object returned by Qwen3ASR.
    Provides a `.text` attribute for full backward compatibility,
    as well as `.parsed`, `.raw`, and `.language`.
    """

    def __init__(
        self,
        text: str,
        parsed: Optional[Any] = None,
        raw: Optional[str] = None,
        language: Optional[str] = None,
    ):
        self.text = text
        self.parsed = parsed
        self.raw = raw
        self.language = language

    def __str__(self) -> str:
        return self.text

    def __repr__(self) -> str:
        return f"Qwen3Result(text={self.text!r}, language={self.language!r})"


class Qwen3ASR:
    """
    Automatic Speech Recognition using Qwen/Qwen3-ASR-1.7B-hf.
    Multilingual speech recognition supporting 52 languages and dialects,
    rich acoustic context handling, and hotword biasing.
    Provides a synchronous .transcribe(audio_path, prompt=None, language=None) interface.
    """

    def __init__(
        self,
        model_id: str = "Qwen/Qwen3-ASR-1.7B-hf",
        device: Optional[str] = None,
        dtype: Optional[Any] = None,
        torch_dtype: Optional[Any] = None,
        model: Optional[Any] = None,
        processor: Optional[Any] = None,
    ):
        self.model_id = model_id
        target_dtype = dtype if dtype is not None else torch_dtype

        # If pre-instantiated model and processor are passed (e.g. mock or test)
        if model is not None and processor is not None:
            self.model = model
            self.processor = processor
            self.device = device or "cpu"
            self.dtype = target_dtype
            return

        import torch
        from transformers import AutoModelForMultimodalLM, AutoProcessor

        if device is None:
            if torch.cuda.is_available():
                self.device = "cuda"
            elif torch.backends.mps.is_available():
                self.device = "mps"
            else:
                self.device = "cpu"
        else:
            self.device = device

        if target_dtype is None:
            if self.device == "cuda":
                self.dtype = (
                    torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
                )
            elif self.device == "mps":
                self.dtype = torch.bfloat16
            else:
                self.dtype = torch.float32
        else:
            self.dtype = target_dtype

        print(f"Loading Qwen3 ASR processor for '{self.model_id}'...")
        self.processor = AutoProcessor.from_pretrained(self.model_id)

        print(
            f"Loading Qwen3 ASR model weights for '{self.model_id}' (device={self.device}, dtype={self.dtype})..."
        )
        try:
            self.model = AutoModelForMultimodalLM.from_pretrained(
                self.model_id,
                dtype=self.dtype,
                device_map="auto" if self.device == "cuda" else None,
            )
            if self.device != "cuda" and hasattr(self.model, "to"):
                self.model.to(self.device)
        except Exception:
            self.model = AutoModelForMultimodalLM.from_pretrained(
                self.model_id,
                dtype=self.dtype,
            )
            if hasattr(self.model, "to"):
                self.model.to(self.device)

        if hasattr(self.model, "eval"):
            self.model.eval()
        print(f"Qwen3 ASR model '{self.model_id}' loaded successfully.")

    def transcribe(
        self,
        audio_path: str,
        prompt: Optional[str] = None,
        language: Optional[str] = None,
        max_new_tokens: int = 512,
        **kwargs,
    ) -> Qwen3Result:
        """
        Transcribe an audio file at `audio_path`.
        Optionally accepts `prompt` for hotword/context biasing,
        and `language` to force transcription language (e.g. 'English').
        """
        import torch

        req_kwargs = {}
        if language:
            req_kwargs["language"] = language

        inputs = self.processor.apply_transcription_request(
            audio=audio_path,
            prompt=prompt,
            **req_kwargs,
            **kwargs,
        )

        device = self.device
        dtype = self.dtype

        tensor_inputs = {}
        for k, v in inputs.items():
            if isinstance(v, torch.Tensor):
                if v.is_floating_point() and dtype is not None:
                    tensor_inputs[k] = v.to(device=device, dtype=dtype)
                else:
                    tensor_inputs[k] = v.to(device=device)
            else:
                tensor_inputs[k] = v

        with torch.no_grad():
            output_ids = self.model.generate(
                **tensor_inputs,
                max_new_tokens=max_new_tokens,
            )

        input_len = tensor_inputs["input_ids"].shape[1]
        generated_ids = output_ids[:, input_len:]

        # Decode plain text
        transcription_list = self.processor.decode(
            generated_ids, return_format="transcription_only"
        )
        text = transcription_list[0].strip() if transcription_list else ""

        # Decode parsed output (dict with 'language' and 'transcription')
        parsed = None
        lang = None
        try:
            parsed_list = self.processor.decode(generated_ids, return_format="parsed")
            if parsed_list:
                parsed = parsed_list[0]
                if isinstance(parsed, dict):
                    lang = parsed.get("language")
        except Exception:
            parsed = None

        # Decode raw string
        try:
            raw_list = self.processor.decode(generated_ids)
            raw = raw_list[0] if raw_list else None
        except Exception:
            raw = None

        return Qwen3Result(text=text, parsed=parsed, raw=raw, language=lang)


def load_asr_model(model_name: Optional[str] = None):
    """
    Factory function to load an ASR model by name or identifier.
    Supported options:
      - 'Qwen/Qwen3-ASR-1.7B-hf' (or aliases 'qwen3', 'qwen3-asr', 'qwen')
      - 'microsoft/VibeVoice-ASR-HF' (or aliases 'vibevoice', 'vibevoice-asr')
      - 'mlx-community/parakeet-tdt-0.6b-v2' (or alias 'parakeet')
    """
    canonical = resolve_model_name(model_name)
    name_lower = canonical.lower()

    if "qwen" in name_lower:
        return Qwen3ASR(model_id=canonical)

    elif "vibevoice" in name_lower:
        return VibeVoiceASR(model_id=canonical)

    elif "parakeet" in name_lower:
        if from_pretrained is None:
            raise RuntimeError(
                f"parakeet_mlx is not installed. To use '{canonical}', install parakeet-mlx on macOS ARM64 "
                f"or set ASR_MODEL='Qwen/Qwen3-ASR-1.7B-hf'."
            )
        print(f"Loading parakeet-mlx ASR model: {canonical}...")
        model = from_pretrained(canonical)
        print("ASR model loaded successfully")
        return model

    else:
        # Default heuristics
        if "qwen" in name_lower:
            return Qwen3ASR(model_id=canonical)
        if "vibevoice" in name_lower:
            return VibeVoiceASR(model_id=canonical)
        if from_pretrained is not None:
            return from_pretrained(canonical)
        return Qwen3ASR(model_id=canonical)
