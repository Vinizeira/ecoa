"""
Speech-model catalogue: what Ecoa can run locally, where it lives and how big it is.

Every entry was checked against the real Hugging Face artifacts (file list, byte size and the
LFS SHA-256 of each weight file), so downloads can be verified. Two backends:

* ``whisper`` - faster-whisper / CTranslate2 (GPU via the CUDA libraries, else CPU int8);
* ``sherpa``  - sherpa-onnx (ONNX Runtime, CPU; the pip wheel on Windows is CPU-only).

Models are stored under ``APP_DIR/models/<id>/`` (``~/.ecoa/models``). Whisper models that an
older Ecoa already downloaded into the Hugging Face cache count as installed too.

``ModelConfig.model_size`` holds a catalogue id. The old faster-whisper size names (``tiny``,
``base``, ``small``, ``medium``, ``large-v3``) are ids as well, so existing configs keep working.
"""
from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from ecoa.infrastructure.paths import APP_DIR

log = logging.getLogger(__name__)

HF = "https://huggingface.co"


@dataclass(frozen=True)
class ModelFile:
    name: str
    size: int
    sha256: str = ""          # LFS files only; small text files are checked by size


@dataclass(frozen=True)
class ModelSpec:
    id: str
    name: str
    backend: str              # "whisper" | "sherpa"
    repo: str
    revision: str
    files: tuple[ModelFile, ...]
    languages: str            # short pt-BR description
    quality: str              # "Ótima" | "Boa" | "Razoável" | "Fraca"
    speed: str                # short pt-BR description
    description: str
    license: str
    #: sherpa only: "nemo_offline" | "nemo_online" | "sense_voice" | "moonshine"
    kind: str = ""
    #: languages the model can transcribe among en/pt/es (drives auto-detection)
    supports: tuple[str, ...] = ("en", "pt", "es")
    streaming: bool = False
    hidden: bool = False      # legacy ids: usable, not listed in Settings
    extra: dict = field(default_factory=dict, hash=False, compare=False)

    @property
    def size_bytes(self) -> int:
        return sum(f.size for f in self.files)

    @property
    def size_label(self) -> str:
        mb = self.size_bytes / 1e6
        return f"{mb / 1000:.1f} GB".replace(".", ",") if mb >= 1000 else f"{mb:.0f} MB"

    def url(self, f: ModelFile) -> str:
        return f"{HF}/{self.repo}/resolve/{self.revision}/{f.name}"


def _w(name: str, size: int, sha: str = "") -> ModelFile:
    return ModelFile(name, size, sha)


_WHISPER_TEXT = ("config.json", "tokenizer.json")

CATALOG: tuple[ModelSpec, ...] = (
    ModelSpec(
        id="large-v3-turbo", name="Whisper Large v3 Turbo", backend="whisper",
        repo="mobiuslabsgmbh/faster-whisper-large-v3-turbo", revision="main",
        files=(_w("config.json", 2263), _w("preprocessor_config.json", 340),
               _w("tokenizer.json", 2710337), _w("vocabulary.json", 1068114),
               _w("model.bin", 1617884929,
                  "e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da")),
        languages="~100 idiomas (inclui pt, en, es)", quality="Ótima",
        speed="Rápido com placa NVIDIA; lento só com o processador",
        description="A melhor precisão e pontuação para português, inglês e espanhol. "
                    "Recomendado com GPU.",
        license="MIT"),
    ModelSpec(
        id="small", name="Whisper Small", backend="whisper",
        repo="Systran/faster-whisper-small", revision="main",
        files=(_w("config.json", 2370), _w("tokenizer.json", 2203239),
               _w("vocabulary.txt", 459861),
               _w("model.bin", 483546902,
                  "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671")),
        languages="~100 idiomas", quality="Boa",
        speed="Rápido mesmo no processador",
        description="Equilíbrio entre velocidade e precisão. Bom padrão sem placa de vídeo.",
        license="MIT"),
    ModelSpec(
        id="tiny", name="Whisper Tiny", backend="whisper",
        repo="Systran/faster-whisper-tiny", revision="main",
        files=(_w("config.json", 2249), _w("tokenizer.json", 2203239),
               _w("vocabulary.txt", 459861),
               _w("model.bin", 75538270,
                  "dcb76c6586fc06cbdac6dd21f14cfd129cc4cdd9dce19bf4ffa62e59cbe6e6d1")),
        languages="~100 idiomas", quality="Fraca",
        speed="O mais rápido e leve",
        description="Minúsculo e instantâneo, mas erra bastante. Útil em computadores fracos.",
        license="MIT"),
    ModelSpec(
        id="parakeet-tdt-0.6b-v3", name="Parakeet TDT v3", backend="sherpa", kind="nemo_offline",
        repo="csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8", revision="main",
        files=(_w("tokens.txt", 93939),
               _w("decoder.int8.onnx", 11845274,
                  "0222a86147299d4dee90edf95b6d13827edb42ad8b7c9cf0b2582f030937c0b5"),
               _w("joiner.int8.onnx", 6355277,
                  "cbd02f3696e9944970111fb439d9c3fd365a80374565f13f2b9c7007d253fc98"),
               _w("encoder.int8.onnx", 653312901,
                  "269c3819b33395c9a85b68afa6378d76cb52ccb2f38cb9e657285c23e0a1ebe8")),
        languages="25 idiomas europeus (inclui pt, en, es)", quality="Razoável",
        speed="Rápido no processador",
        description="Pontuação e maiúsculas automáticas; detecta o idioma sozinho. "
                    "Não aceita dicas de vocabulário (só a correção depois).",
        license="CC-BY-4.0 (NVIDIA)"),
    ModelSpec(
        id="parakeet-tdt-0.6b-v2", name="Parakeet TDT v2", backend="sherpa", kind="nemo_offline",
        repo="csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8", revision="main",
        files=(_w("tokens.txt", 9384),
               _w("decoder.int8.onnx", 7257753,
                  "4d097bae3bac5c96018d5293ba39f1b657296102b142affda40378f38b020f41"),
               _w("joiner.int8.onnx", 1739080,
                  "77a29f3e5ac7d37074e0af465391b80f314015d5b97f0f90c6c7767f1d56f428"),
               _w("encoder.int8.onnx", 652282309,
                  "92a10bd9c23936ea0566c29f963bc57c2a5df4261b6a8921c39abea66557ca8b")),
        languages="Somente inglês", quality="Ótima", supports=("en",),
        speed="Rápido no processador",
        description="Alta precisão em inglês, com pontuação. Não entende português nem espanhol.",
        license="CC-BY-4.0 (NVIDIA)"),
    ModelSpec(
        # The streaming (560 ms) export of this model decodes at ~3-7x real time on a desktop CPU
        # with the sherpa-onnx wheel, so the non-streaming export of the same weights is used;
        # Ecoa's own partial previews still show words while you speak.
        id="parakeet-unified-en-0.6b", name="Parakeet Unified EN", backend="sherpa",
        kind="nemo_offline",
        repo="csukuangfj2/sherpa-onnx-nemo-parakeet-unified-en-0.6b-int8-non-streaming",
        revision="main",
        files=(_w("tokens.txt", 8952),
               _w("decoder.int8.onnx", 7257753,
                  "a5e223392c90e75f8144cdb5eb95af7625db389e39edef2bd1a9c872b3298fe6"),
               _w("joiner.int8.onnx", 1735860,
                  "869f43f7d24595c55581ad3bf249a935fb8a71389fbdaa7504b9f46f93140f8a"),
               _w("encoder.int8.onnx", 654040552,
                  "6716910b7a0833997fec7a410494c995d70124001a0e9b66d6370d6aced577e0")),
        languages="Somente inglês", quality="Boa", supports=("en",),
        speed="Rápido no processador",
        description="Inglês com pontuação; as palavras aparecem enquanto você fala "
                    "(prévia ao vivo do Ecoa).",
        license="NVIDIA Open Model License"),
    ModelSpec(
        id="nemotron-3.5-asr-0.6b", name="Nemotron 3.5 ASR", backend="sherpa",
        kind="nemo_online", streaming=True,
        repo="csukuangfj2/sherpa-onnx-nemotron-3.5-asr-streaming-0.6b-1120ms-int8-2026-06-11",
        revision="main",
        files=(_w("tokens.txt", 131440),
               _w("decoder.int8.onnx", 14978075,
                  "19f9c98fc6d0a2c33a65a43b36fdb2e914c26c0aa9764be3aebc502a1e982fb0"),
               _w("joiner.int8.onnx", 9504438,
                  "4101c7c679a0bc30483794b27a059e34e79232aa2068d78d51231a22c8b0d7ce"),
               _w("encoder.int8.onnx", 657601521,
                  "2fff2166acaa535bd969fb223c1f0783d71029f143cb298bc54c2afe85abf772")),
        languages="35 idiomas (inclui pt, en, es, árabe, hindi, japonês)", quality="Razoável",
        speed="Streaming (blocos de 1,1 s); mais lento no processador",
        description="Multilíngue, feito para streaming; útil para árabe, hindi e japonês. "
                    "No processador é mais lento que o Parakeet.",
        license="OpenMDW-1.1 (NVIDIA)"),
    ModelSpec(
        id="sense-voice-small", name="SenseVoice Small", backend="sherpa", kind="sense_voice",
        repo="csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09",
        revision="main",
        files=(_w("tokens.txt", 315894),
               _w("model.int8.onnx", 237115547,
                  "12ca1a2ae7ecf3e0019ef2822307ee0b5cadc9196569e379b4c4026f8205276d")),
        languages="Chinês, cantonês, japonês, coreano e inglês", quality="Boa",
        supports=("en",), speed="Muito rápido",
        description="Leve e muito rápido para idiomas asiáticos. "
                    "Não entende português nem espanhol.",
        license="FunASR Model License"),
    ModelSpec(
        # English only: Moonshine has no Portuguese model, and its non-English models
        # (es, ar, ja, ...) are under a non-commercial license, so they are not listed.
        id="moonshine-base-en", name="Moonshine Base EN", backend="sherpa", kind="moonshine",
        repo="csukuangfj2/sherpa-onnx-moonshine-base-en-quantized-2026-02-27",
        revision="8f4d6c58c03d40bcea40043bb7120a878f2bbef6",
        files=(_w("tokens.txt", 549350),
               _w("encoder_model.ort", 31326816,
                  "7c66495948d0d08ec1af454cd4b5514862ae6511e94712a60e6d83eaec8dc8cf"),
               _w("decoder_model_merged.ort", 109424400,
                  "d9d7b333af34bc552580576ddcf248a1c6c839e0d3b43b09afb9376ed009899d")),
        languages="Somente inglês", quality="Boa", supports=("en",),
        speed="Muito rápido no processador",
        description="Leve e muito rápido sem placa de vídeo, com pontuação. "
                    "Não entende português nem espanhol e não aceita dicas de vocabulário.",
        license="MIT (Useful Sensors)"),
    # ---- legacy faster-whisper sizes (old configs); usable, not listed
    ModelSpec(id="base", name="Whisper Base", backend="whisper", repo="Systran/faster-whisper-base",
              revision="main", files=(_w("config.json", 2309), _w("tokenizer.json", 2203239), _w("vocabulary.txt", 459861),
                     _w("model.bin", 145217532,
                        "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9")), languages="~100 idiomas",
              quality="Fraca", speed="Rápido", description="", license="MIT", hidden=True),
    ModelSpec(id="medium", name="Whisper Medium", backend="whisper",
              repo="Systran/faster-whisper-medium", revision="main",
              files=(_w("config.json", 2257), _w("tokenizer.json", 2203239), _w("vocabulary.txt", 459861),
                     _w("model.bin", 1527906378,
                        "9b45e1009dcc4ab601eff815b61d80e60ce3fd8c74c1a14f4a282258286b51ae")), languages="~100 idiomas", quality="Boa",
              speed="Lento sem GPU", description="", license="MIT", hidden=True),
    ModelSpec(id="large-v3", name="Whisper Large v3", backend="whisper",
              repo="Systran/faster-whisper-large-v3", revision="main",
              files=(_w("config.json", 2394), _w("preprocessor_config.json", 340),
                     _w("tokenizer.json", 2480617), _w("vocabulary.json", 1068114),
                     _w("model.bin", 3087284237,
                        "69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1")), languages="~100 idiomas", quality="Ótima",
              speed="Lento sem GPU", description="", license="MIT", hidden=True),
)

_BY_ID = {m.id: m for m in CATALOG}
_ALIASES = {"turbo": "large-v3-turbo"}
DEFAULT_MODEL = "small"


def get_spec(model_id: str | None) -> ModelSpec:
    """Catalogue entry for ``model_id`` (aliases allowed). Unknown ids raise KeyError."""
    mid = _ALIASES.get(str(model_id or ""), str(model_id or ""))
    if mid not in _BY_ID:
        raise KeyError(f"unknown speech model {model_id!r}")
    return _BY_ID[mid]


def find_spec(model_id: str | None) -> ModelSpec | None:
    try:
        return get_spec(model_id)
    except KeyError:
        return None


def visible_models() -> list[ModelSpec]:
    return [m for m in CATALOG if not m.hidden]


def models_dir() -> Path:
    return APP_DIR / "models"


def model_path(spec: ModelSpec) -> Path:
    return models_dir() / spec.id


def _complete(spec: ModelSpec, root: Path) -> bool:
    for f in spec.files:
        p = root / f.name
        try:
            if not p.is_file() or p.stat().st_size != f.size:
                return False
        except OSError:
            return False
    return True


def hf_cache_path(spec: ModelSpec) -> Path | None:
    """A complete copy of a Whisper model in the Hugging Face cache (older Ecoa versions)."""
    if spec.backend != "whisper":
        return None
    try:
        from huggingface_hub import snapshot_download
        path = Path(snapshot_download(spec.repo, local_files_only=True,
                                      allow_patterns=["*.json", "*.txt", "model.bin"]))
    except Exception:
        return None
    return path if (path / "model.bin").is_file() else None


def installed_path(spec: ModelSpec) -> Path | None:
    """Directory holding a complete copy of the model, or None."""
    own = model_path(spec)
    if _complete(spec, own):
        return own
    return hf_cache_path(spec)


def is_installed(spec: ModelSpec) -> bool:
    return installed_path(spec) is not None


def remove_model(spec: ModelSpec) -> None:
    """Delete Ecoa's own copy (the shared Hugging Face cache is left alone)."""
    shutil.rmtree(model_path(spec), ignore_errors=True)
