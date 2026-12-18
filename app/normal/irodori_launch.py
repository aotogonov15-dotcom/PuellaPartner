"""新通常経路のIrodori起動設定。構築・検証は資産を読まず、実起動権限を与えない。"""
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from functools import partial
from hashlib import sha256
import json
import math
import ntpath
from pathlib import Path
import re
import sys
from types import MappingProxyType

from app.services.irodori_worker_settings import normalize_payload, normalize_settings

MAX_BOOTSTRAP_BYTES = 65536
LAB_MODEL_ID = "lab-large-int8-lora"
_SCHEMA = "puella-normal-irodori-launch-v3"


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def opaque_id(value):
    if type(value) is not str or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value) is None:
        raise ValueError("audio_model_refused")
    return value


def absolute_path(value):
    """Lexical local paths only; no resolve/stat/read or environment expansion."""
    if (type(value) is not str or not value or len(value) > 4096
            or any(ord(c) < 32 for c in value) or value.startswith(("\\\\", "//"))
            or not Path(value).is_absolute() or "://" in value):
        raise ValueError("irodori_path_refused")
    _drive, tail = ntpath.splitdrive(value)
    components = re.split(r"[\\/]", tail)
    if any(part in (".", "..") or part.endswith((".", " ")) or ":" in part
           or re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", part)
           for part in components if part):
        raise ValueError("irodori_path_refused")
    return str(Path(value))


def _inside(path, root):
    return Path(path).is_relative_to(Path(root))


@dataclass(frozen=True)
class TtsTimeouts:
    start: float = 10.0
    preload: float = 180.0
    prepare: float = 60.0
    generate: float = 180.0
    shutdown: float = 10.0

    def __post_init__(self):
        for item in fields(self):
            value = getattr(self, item.name)
            if (type(value) not in (int, float) or not math.isfinite(value)
                    or not 0 < value <= 3600):
                raise ValueError("irodori_timeout_refused")
            object.__setattr__(self, item.name, float(value))


@dataclass(frozen=True, repr=False)
class LaunchSpec:
    model_id: str
    interpreter: str
    source_root: str
    site_packages: str
    checkpoint: str
    codec: str
    tokenizer: str
    silentcipher_root: str
    output_root: str
    work_root: str
    system_root: str
    program_files: str
    dll_directories: tuple[str, ...] = ()
    tokenizer_repo: str = "llm-jp/llm-jp-3-150m"
    caption_tokenizer: str | None = None
    caption_tokenizer_repo: str | None = None
    model_device: str = "cuda"
    model_precision: str = "bf16"
    codec_device: str = "cuda"
    codec_precision: str = "bf16"
    timeouts: TtsTimeouts = TtsTimeouts()

    def __post_init__(self):
        opaque_id(self.model_id)
        for name in ("interpreter", "source_root", "site_packages", "checkpoint", "codec",
                     "tokenizer", "silentcipher_root", "output_root", "work_root", "system_root",
                     "program_files"):
            object.__setattr__(self, name, absolute_path(getattr(self, name)))
        if type(self.dll_directories) not in (tuple, list) or len(self.dll_directories) > 16:
            raise ValueError("irodori_dll_roots_refused")
        object.__setattr__(self, "dll_directories", tuple(absolute_path(v) for v in self.dll_directories))
        if len(set(self.dll_directories)) != len(self.dll_directories):
            raise ValueError("irodori_dll_roots_refused")
        if type(self.timeouts) is not TtsTimeouts:
            raise ValueError("irodori_timeout_refused")
        for name in ("model_device", "codec_device"):
            if getattr(self, name) not in ("cpu", "cuda"):
                raise ValueError("irodori_device_refused")
        for name in ("model_precision", "codec_precision"):
            if getattr(self, name) not in ("fp32", "fp16", "bf16"):
                raise ValueError("irodori_precision_refused")
        for name in ("tokenizer_repo", "caption_tokenizer_repo"):
            value = getattr(self, name)
            if value is not None and (type(value) is not str or len(value) > 256
                    or re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", value) is None):
                raise ValueError("irodori_tokenizer_refused")
        if self.tokenizer_repo is None or (self.caption_tokenizer is None) != (self.caption_tokenizer_repo is None):
            raise ValueError("irodori_tokenizer_refused")
        if self.caption_tokenizer is not None:
            object.__setattr__(self, "caption_tokenizer", absolute_path(self.caption_tokenizer))
            if self.caption_tokenizer_repo == self.tokenizer_repo and self.caption_tokenizer != self.tokenizer:
                raise ValueError("irodori_tokenizer_refused")
        # Native output/scratch cannot overlap assets or the OS shared programs root.
        assets = (self.interpreter, self.source_root, self.site_packages, self.checkpoint,
                  self.codec, self.tokenizer, self.silentcipher_root, self.program_files,
                  *self.dll_directories)
        if self.caption_tokenizer is not None:
            assets += (self.caption_tokenizer,)
        for root in (self.output_root, self.work_root):
            if any(_inside(asset, root) or _inside(root, asset) for asset in assets):
                raise ValueError("irodori_root_collision")
        if _inside(self.work_root, self.output_root) or _inside(self.output_root, self.work_root):
            raise ValueError("irodori_root_collision")
        if len(self.bootstrap_frame) > MAX_BOOTSTRAP_BYTES:
            raise ValueError("irodori_config_oversized")

    @property
    def command(self):
        entry = str(Path(__file__).with_name("irodori_entry.py").absolute())
        return (self.interpreter, "-I", "-S", "-B", "-u", entry)

    @property
    def cwd(self):
        return str(Path(self.work_root) / "worker")

    @property
    def environment(self):
        root, system = Path(self.work_root), Path(self.system_root)
        # OS shared root is an explicit bootstrap input, never ambient inheritance
        # or an inference from the Windows/system drive.
        result = dict(SystemRoot=str(system), WINDIR=str(system), PATH=str(system / "System32"),
            ProgramFiles=self.program_files,
            HOME=str(root / "home"), USERPROFILE=str(root / "home"),
            LOCALAPPDATA=str(root / "local"), APPDATA=str(root / "roaming"),
            TEMP=str(root / "tmp"), TMP=str(root / "tmp"), HF_HOME=str(root / "cache/hf"),
            TORCH_HOME=str(root / "cache/torch"), NUMBA_CACHE_DIR=str(root / "cache/numba"),
            TORCHINDUCTOR_CACHE_DIR=str(root / "cache/inductor"),
            HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
            HF_HUB_DISABLE_IMPLICIT_TOKEN="1", CUDA_VISIBLE_DEVICES="0")
        return MappingProxyType(result)

    @property
    def required_directories(self):
        # Placement is a separate operator step. A LaunchSpec never creates or
        # repairs an environment while being configured in the normal GUI.
        environment = self.environment
        names = ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP",
                 "HF_HOME", "TORCH_HOME", "NUMBA_CACHE_DIR", "TORCHINDUCTOR_CACHE_DIR")
        return tuple(dict.fromkeys((self.work_root, self.cwd, self.output_root,
                                     *(environment[name] for name in names))))

    def record(self):
        result = asdict(self)
        result["dll_directories"] = list(self.dll_directories)
        return dict(schema=_SCHEMA, **result)

    @property
    def bootstrap_frame(self):
        return canonical(self.record()) + b"\n"

    @property
    def revision(self):
        return sha256(self.bootstrap_frame).hexdigest()

    @classmethod
    def from_bootstrap_frame(cls, raw):
        if type(raw) is not bytes or not raw.endswith(b"\n") or len(raw) > MAX_BOOTSTRAP_BYTES:
            raise ValueError("irodori_config_refused")
        def pairs(items):
            value = {}
            for key, item in items:
                if key in value:
                    raise ValueError("irodori_config_refused")
                value[key] = item
            return value
        value = json.loads(raw, object_pairs_hook=pairs)
        if type(value) is not dict or value.pop("schema", None) != _SCHEMA or set(value) != {f.name for f in fields(cls)}:
            raise ValueError("irodori_config_refused")
        value["timeouts"] = TtsTimeouts(**value["timeouts"])
        result = cls(**value)
        if result.bootstrap_frame != raw:
            raise ValueError("irodori_config_refused")
        return result


@dataclass(frozen=True, init=False, repr=False)
class VoiceSnapshot:
    """One immutable settings/reference revision. None reference means explicit no_ref."""
    _json: bytes

    def __init__(self, settings=None, reference=None, revision="1", lora=None):
        if type(revision) not in (str, int) or isinstance(revision, bool) or not str(revision) or len(str(revision)) > 128:
            raise ValueError("irodori_voice_revision_refused")
        settings = normalize_settings(settings)
        if reference is not None:
            if not isinstance(reference, Mapping) or set(reference) - {"files", "preprocessing"}:
                raise ValueError("irodori_reference_refused")
            files = reference.get("files")
            if type(files) not in (tuple, list) or len(files) != 1:
                raise ValueError("irodori_single_reference_required")
            preprocessing = reference.get("preprocessing", {})
            if not isinstance(preprocessing, Mapping):
                raise ValueError("irodori_reference_refused")
            reference = dict(files=[absolute_path(files[0])], preprocessing=dict(preprocessing))
            reference = normalize_payload(dict(type="generate", settings=settings,
                                               reference=reference))["reference"]
            for key in ("ref_normalize_db", "ref_ensure_max", "max_ref_seconds"):
                if key in settings:
                    reference["preprocessing"].setdefault(key, settings[key])
        # Preserve declarative future LoRA intent; execution rejects it explicitly.
        object.__setattr__(self, "_json", canonical(dict(settings=settings, reference=reference,
                                                        revision=str(revision), lora=lora)))
        if len(self._json) > 16384:
            raise ValueError("irodori_voice_oversized")

    def record(self):
        return json.loads(self._json)

    @property
    def settings(self):
        return self.record()["settings"]

    @property
    def reference(self):
        return self.record()["reference"]

    @property
    def revision(self):
        return self.record()["revision"]

    @property
    def lora(self):
        return self.record()["lora"]


def freeze_voices(voices=None):
    if voices is None:
        return MappingProxyType({})
    if not isinstance(voices, Mapping) or len(voices) > 1024:
        raise ValueError("irodori_voices_refused")
    result = {}
    for character, voice in voices.items():
        opaque_id(character)
        if type(voice) is not VoiceSnapshot:
            raise ValueError("irodori_voice_refused")
        result[character] = voice
    return MappingProxyType(result)


def validate_launch_layout(spec, *, is_directory=None):
    """Check a separately prepared layout after the CLOSED production gate.

    No directory creation, copying, asset lookup or environment changes occur.
    Tests inject a directory predicate; ordinary factory construction does not
    call this function or read any path.
    """
    if type(spec) is not LaunchSpec or (is_directory is not None and not callable(is_directory)):
        raise ValueError("irodori_layout_refused")
    checker = is_directory if is_directory is not None else lambda value: Path(value).is_dir()
    try:
        if any(checker(path) is not True for path in spec.required_directories):
            raise ValueError("irodori_layout_unavailable")
    except OSError:
        raise ValueError("irodori_layout_unavailable") from None
    return spec


def _production_peer(spec, model_id, peer_factory):
    if model_id != spec.model_id:
        raise ValueError("audio_model_refused")
    if peer_factory is None:
        from .native_peer import NativePeer
        return NativePeer(spec)
    return peer_factory(spec)


def production_synthesizer_factory(spec, *, voices=None, peer_factory=None):
    """Resource-free composition; the standard NativePeer remains CLOSED."""
    if type(spec) is not LaunchSpec or (peer_factory is not None and not callable(peer_factory)):
        raise ValueError("irodori_launch_refused")
    voices = freeze_voices(voices)
    for voice in voices.values():
        reference = voice.reference
        if reference is not None and any(_inside(reference["files"][0], root)
                                         for root in (spec.output_root, spec.work_root)):
            raise ValueError("irodori_reference_output_collision")
    from .tts_worker import WorkerSynthesizer
    factory = partial(WorkerSynthesizer, model_id=spec.model_id, voices=voices,
                      output_dir=spec.output_root,
                      peer_factory=partial(_production_peer, spec, peer_factory=peer_factory))
    factory.spec = spec
    factory.voices = voices
    factory.revision = "irodori:" + sha256(canonical(dict(launch=spec.record(),
                          backend="closed" if peer_factory is None else ["injected", id(peer_factory)],
                          voices={k: v.record() for k, v in voices.items()}))).hexdigest()
    return factory


def synthetic_launch_spec(model_id="synthetic-a", *, output_root):
    """Explicit nonexistent runtime inputs for the in-process Native mock only."""
    if model_id not in ("synthetic-a", "synthetic-b"):
        raise ValueError("audio_model_refused")
    output = Path(absolute_path(str(output_root)))
    base = output.parent / ("tts-synthetic-" + model_id)
    inputs = base / "inputs"
    return LaunchSpec(model_id=model_id, interpreter=str(Path(sys.executable).absolute()),
        source_root=str(inputs / "source"), site_packages=str(inputs / "site"),
        checkpoint=str(inputs / "model.safetensors"), codec=str(inputs / "weights.pth"),
        tokenizer=str(inputs / "tokenizer"), silentcipher_root=str(inputs / "silentcipher"),
        output_root=str(output), work_root=str(base / "scratch"), system_root=str(Path(output.anchor) / "Windows"),
        program_files=str(inputs / "program-files"))
