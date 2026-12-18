"""Normal audio's offline Irodori JSONL v4 boundary.

No model, Qt, legacy Owner or authority imports. Construction never starts a
process. The default real factory is permanently closed; only the explicit
offline factory can run the fixed first-party stdlib synthetic peer.
"""
from copy import deepcopy
from functools import partial
import json
import math
import os
from pathlib import Path
from queue import Empty, Full, Queue
import re
import subprocess
import sys
from threading import Event, Thread, get_ident
from time import monotonic, sleep
from uuid import uuid4

from app.services.irodori_worker_settings import normalize_payload, normalize_settings

MODELS = ("synthetic-a", "synthetic-b")
MAX_WIRE_BYTES = 65536
MAX_TEXT_BYTES = 32768
_CAPABILITIES = {"no_ref", "prepared_voice_handles", "character_sessions"}
_FAULTS = {"none", "load_failed", "malformed", "oversized", "stderr_flood",
           "hang_generate", "late_shutdown_ack", "shutdown_failed",
           "wrong_runtime", "wrong_path", "crash_generate", "slow_prepare",
           "split_utf8", "shutdown_crash_after_ack", "evict_prepared", "replace_resident"}


class TtsWorkerError(RuntimeError):
    """Only a fixed, body-free code crosses the audio boundary."""
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class AudioReturnUnconfirmed(TtsWorkerError):
    """Preparation or generation could not return its previous resources."""

    def __init__(self):
        super().__init__("audio_worker_return_unknown")


def close_failure_code(error):
    """Keep cleanup evidence finite and independent of exception text."""
    codes = {"audio_worker_close_failed", "audio_worker_timeout", "audio_worker_eof",
        "audio_worker_unavailable", "audio_worker_return_unknown", "audio_protocol_error",
        "audio_native_pending", "audio_native_cleanup_pending", "audio_native_write_refused",
        "audio_native_stdin_closed", "audio_cancelled", "audio_worker_lane"}
    if isinstance(error, TtsWorkerError) and type(error.code) is str and error.code in codes:
        return error.code
    return "audio_close_exception"


def real_peer_factory(model_id):
    """No environment, configuration or argument can open real execution."""
    raise TtsWorkerError("real_tts_closed")


def _model(value):
    if type(value) is not str or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value) is None:
        raise TtsWorkerError("audio_model_refused")
    return value


def _synthetic_model(value):
    if type(value) is not str or value not in MODELS:
        raise TtsWorkerError("audio_model_refused")
    return value


def _unique_object(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate")
        result[key] = value
    return result


class _FixedFakePeer:
    """One fixed child; every return/raise waits for its actual I/O writers.

    Reader queues are bounded. stderr is drained without retaining its body.
    This transport is restricted to our stdlib child, which cannot spawn
    descendants. Its terminate/kill behavior grants no real-runtime capability.
    """
    def __init__(self, model_id, *, fault="none", request_timeout=3.0,
                 shutdown_timeout=0.5):
        self.model_id = _synthetic_model(model_id)
        if fault not in _FAULTS:
            raise TtsWorkerError("audio_fixture_refused")
        if not 0 < request_timeout <= 30 or not 0 < shutdown_timeout <= 5:
            raise TtsWorkerError("audio_timeout_refused")
        self.fault = fault
        self.request_timeout = request_timeout
        self.shutdown_timeout = shutdown_timeout
        self.process = None
        self._owner = None
        self._lines = Queue(maxsize=8)
        self._fault = Event()
        self._stdout_done, self._stderr_done = Event(), Event()
        self._readers, self._writers = [], []
        self._aborted = False
        self._shutdown_attempted = False
        self._close_reported = False
        self.historical_close_failure = False

    def _start(self):
        if self.process is not None:
            return
        self._owner = get_ident()
        script = Path(__file__).with_name("fake_tts_worker.py").resolve()
        # Read only this allowlist; never enumerate, copy or inspect secrets.
        environment = {}
        for key in ("SystemRoot", "WINDIR"):
            value = os.environ.get(key)
            if value:
                environment[key] = value
        if environment.get("SystemRoot"):
            environment["PATH"] = str(Path(environment["SystemRoot"]) / "System32")
        kwargs = dict(stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                      stderr=subprocess.PIPE, bufsize=0, close_fds=True,
                      cwd=str(script.parent), env=environment)
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            self.process = subprocess.Popen(
                [sys.executable, "-I", "-S", "-B", "-u", str(script),
                 self.model_id, self.fault], **kwargs)
            for stream, done, stdout in (
                    (self.process.stdout, self._stdout_done, True),
                    (self.process.stderr, self._stderr_done, False)):
                reader = Thread(target=self._read, args=(stream, done, stdout),
                                name="PuellaOfflineTtsReader", daemon=False)
                self._readers.append(reader)
                reader.start()
        except BaseException:
            if self.process is not None:
                self.abort_and_wait()
            raise TtsWorkerError("audio_worker_start_failed") from None

    def _read(self, stream, done, stdout):
        pending = bytearray()
        try:
            while True:
                chunk = stream.read(4096)
                if not chunk:
                    if stdout and pending:
                        self._fault.set()  # Truncated JSONL is never a frame.
                    return
                if not stdout or self._fault.is_set():
                    continue
                pending.extend(chunk)
                while b"\n" in pending:
                    line, _, remaining = pending.partition(b"\n")
                    pending = bytearray(remaining)
                    if not line or len(line) > MAX_WIRE_BYTES:
                        self._fault.set()
                        pending.clear()
                        break
                    try:
                        self._lines.put_nowait(bytes(line))
                    except Full:
                        self._fault.set()
                        pending.clear()
                        break
                if len(pending) > MAX_WIRE_BYTES:
                    self._fault.set()
                    pending.clear()
        except Exception:
            self._fault.set()
        finally:
            try:
                stream.close()
            except Exception:
                self._fault.set()
            done.set()

    def _write(self, data):
        try:
            stream = self.process.stdin
            view = memoryview(data)
            while view:
                count = stream.write(view)
                if not count:
                    raise OSError("short write")
                view = view[count:]
            stream.flush()
        except Exception:
            self._fault.set()

    @property
    def usable(self):
        return (self.process is not None and self.process.poll() is None
                and not self._fault.is_set() and not self._shutdown_attempted)

    @property
    def returned(self):
        process = self.process
        return process is None or (
            process.poll() is not None
            and all(not t.is_alive() for t in self._readers + self._writers)
            and all(s.closed for s in (process.stdin, process.stdout, process.stderr)))

    def abort_and_wait(self):
        if self.process is None:
            return
        self._aborted = True
        self._stop_and_wait()

    def _stop_and_wait(self):
        process = self.process
        if process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass
            try:
                process.wait(timeout=self.shutdown_timeout)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except OSError:
                    pass
        # This wait intentionally stays in the adapter worker if return is
        # unknown. GUI cancellation/deadline is not physical-return evidence.
        process.wait()
        for thread in self._writers + self._readers:
            if thread.ident is not None:
                thread.join()
        for stream in (process.stdin, process.stdout, process.stderr):
            stream.close()
        if not self.returned:
            raise TtsWorkerError("audio_worker_return_unknown")

    def request(self, frame, cancel_event=None):
        if cancel_event is not None and cancel_event.is_set():
            self.abort_and_wait()
            raise TtsWorkerError("audio_cancelled")
        self._start()
        if get_ident() != self._owner or self.process.poll() is not None:
            self.abort_and_wait()
            raise TtsWorkerError("audio_worker_unavailable")
        try:
            data = (json.dumps(frame, ensure_ascii=False, allow_nan=False,
                               separators=(",", ":")) + "\n").encode("utf-8")
            if len(data) > MAX_WIRE_BYTES:
                raise TtsWorkerError("audio_request_limit")
            writer = Thread(target=self._write, args=(data,),
                            name="PuellaOfflineTtsWriter", daemon=False)
            self._writers = [t for t in self._writers if t.is_alive()]
            self._writers.append(writer)
            writer.start()
            deadline = monotonic() + self.request_timeout
            line = None
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise TtsWorkerError("audio_cancelled")
                if self._fault.is_set():
                    raise TtsWorkerError("audio_protocol_error")
                if monotonic() >= deadline:
                    raise TtsWorkerError("audio_worker_timeout")
                if line is None:
                    try:
                        line = self._lines.get(timeout=0.01)
                    except Empty:
                        if self._stdout_done.is_set():
                            raise TtsWorkerError("audio_worker_eof")
                if line is not None and not writer.is_alive():
                    response = json.loads(
                        line.decode("utf-8"), object_pairs_hook=_unique_object,
                        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("constant")))
                    if type(response) is not dict:
                        raise ValueError("object")
                    return response
                sleep(0.001)
        except BaseException as error:
            self.abort_and_wait()
            if isinstance(error, TtsWorkerError):
                raise
            raise TtsWorkerError("audio_protocol_error") from None

    def close(self):
        if self.process is None:
            return
        failure = None
        if not self._shutdown_attempted and self.process.poll() is None:
            self._shutdown_attempted = True
            request_id = uuid4().hex
            try:
                reply = self.request(dict(id=request_id, type="shutdown"))
                if reply.get("ok") is not True or reply != dict(id=request_id, ok=True):
                    raise TtsWorkerError("audio_worker_close_failed")
                deadline = monotonic() + self.shutdown_timeout
                while self.process.poll() is None and monotonic() < deadline:
                    sleep(0.005)
                if self.process.poll() is None:
                    raise TtsWorkerError("audio_worker_close_timeout")
            except TtsWorkerError as error:
                failure = error
        elif not self._shutdown_attempted and not self._aborted and not self._close_reported:
            # The child exited before acknowledging any shutdown request.
            failure = TtsWorkerError("audio_worker_close_failed")
        if failure is not None:
            self.historical_close_failure = True
        self._stop_and_wait()
        if failure is None and not self._close_reported and self._shutdown_attempted:
            if self.process.returncode != 0 or self._fault.is_set():
                self.historical_close_failure = True
                failure = TtsWorkerError("audio_worker_close_failed")
        if failure is not None and not self._close_reported:
            self._close_reported = True
            raise failure


def _offline_peer_factory(model_id):
    return _FixedFakePeer(model_id)


def offline_synthesizer_factory(model_id="synthetic-a", *, output_dir=None):
    """Return an allocation-free factory for our fixed offline peer only."""
    return partial(WorkerSynthesizer, peer_factory=_offline_peer_factory,
                   model_id=_synthetic_model(model_id), output_dir=output_dir)


class WorkerSynthesizer:
    """S8 synthesizer interface; all operations belong to its single worker."""
    def __init__(self, *, peer_factory=None, model_id="synthetic-a", settings=None,
                 references=None, output_dir=None, voices=None, prepared_reference_only=False):
        self.model_id = _model(model_id)
        self._factory = peer_factory if peer_factory is not None else real_peer_factory
        self._settings = normalize_settings(settings)
        self._references = deepcopy(references or {})
        from .irodori_launch import freeze_voices
        self._voices = freeze_voices(voices)
        self._prepared_reference_only = prepared_reference_only
        self._active_settings = None
        self._output_dir = Path(os.path.abspath(output_dir)) if output_dir is not None else None
        self._peer = None
        self._character = self._runtime = self._handle = self._revision = None
        self._reference = None
        self._prepared_spec = None
        self._owner = None
        self.historical_close_failure = False

    @property
    def ready(self):
        return bool(self._character is not None and self._prepared_spec is not None
                    and self.model_id == self._prepared_spec[1]
                    and self._peer is not None and not self._peer.returned
                    and bool(getattr(self._peer, "usable", True)))

    def _lane(self):
        if self._owner is None:
            self._owner = get_ident()
        if self._owner != get_ident():
            raise TtsWorkerError("audio_worker_lane")

    def _request(self, kind, cancel_event=None, **values):
        frame = dict(id=uuid4().hex, type=kind, **values)
        try:
            response = self._peer.request(frame, cancel_event)
            if (type(response) is not dict or response.get("id") != frame["id"]
                    or type(response.get("ok")) is not bool):
                raise TtsWorkerError("audio_protocol_error")
            if not response["ok"]:
                error = response.get("error")
                if (type(error) is not dict or type(error.get("code")) is not str
                        or type(error.get("message")) is not str):
                    raise TtsWorkerError("audio_protocol_error")
                raise TtsWorkerError("audio_worker_rejected")
            return response
        except BaseException as error:
            self._character = self._runtime = self._handle = self._revision = None
            self._prepared_spec = None
            self._peer.abort_and_wait()
            if isinstance(error, TtsWorkerError):
                raise
            raise TtsWorkerError("audio_protocol_error") from None

    def prepare(self, character_id):
        return self.prepare_cancellable(character_id, None)

    def prepare_cancellable(self, character_id, cancel_event):
        self._lane()
        if type(character_id) is not str or not character_id.strip():
            raise TtsWorkerError("audio_character_refused")
        if cancel_event is not None and cancel_event.is_set():
            if self._peer is not None:
                self._peer.abort_and_wait()
            self._character = None
            self._prepared_spec = None
            raise TtsWorkerError("audio_cancelled")
        model = _model(self.model_id)
        settings = normalize_settings(self._settings)
        reference = deepcopy(self._references.get(character_id))
        voice = self._voices.get(character_id)
        if self._voices and voice is None:
            raise TtsWorkerError("audio_voice_unavailable")
        if voice is not None:
            if voice.lora is not None:
                raise TtsWorkerError("audio_lora_unsupported")
            settings, reference = voice.settings, voice.reference
        if self._prepared_reference_only and reference is None:
            raise TtsWorkerError("audio_voice_unavailable")
        if reference is not None:
            # Prepare and generation must share one effective reference identity.
            # Validate contradictions before creating or retiring any peer.
            reference = normalize_payload(dict(type="generate", settings=settings,
                                               reference=reference))["reference"]
            preprocessing = dict(reference.get("preprocessing", {}))
            for key in ("ref_normalize_db", "ref_ensure_max", "max_ref_seconds"):
                if key in settings:
                    preprocessing.setdefault(key, settings[key])
            reference["preprocessing"] = preprocessing
        spec = (character_id, model, settings, reference, voice.revision if voice else None)
        if self._prepared_spec == spec and self.ready:
            return
        if self._peer is not None:
            self.close()
        # Retain the exact peer before request() can allocate a child.
        self._peer = self._factory(model)
        self._character = self._runtime = self._handle = self._revision = None
        self._reference = reference
        self._active_settings = deepcopy(settings)
        try:
            preload = self._request("preload", cancel_event,
                                    output_dir=str(self._output_dir or Path.cwd().absolute()),
                                    character_session_mode="explicit")
            if (set(preload) != {"id", "ok", "ready", "already_loaded", "protocol_version",
                                 "capabilities", "runtime_generation", "character_session_mode",
                                 "character_state"}
                    or preload.get("ready") is not True or type(preload.get("already_loaded")) is not bool
                    or type(preload.get("protocol_version")) is not int
                    or preload["protocol_version"] != 4
                    or type(preload.get("capabilities")) is not list
                    or any(type(c) is not str for c in preload["capabilities"])
                    or len(preload["capabilities"]) != len(_CAPABILITIES)
                    or set(preload["capabilities"]) != _CAPABILITIES
                    or type(preload.get("runtime_generation")) is not str
                    or not preload["runtime_generation"]
                    or preload.get("character_session_mode") != "explicit"
                    or preload.get("character_state") != "unclaimed"):
                raise TtsWorkerError("audio_protocol_error")
            self._runtime = preload["runtime_generation"]
            claim = self._request("claim_character", cancel_event,
                                  runtime_generation=self._runtime,
                                  character_session_id=character_id,
                                  character_voice=dict(kind="base"))
            if (set(claim) != {"id", "ok", "runtime_generation", "character_session_id",
                               "character_state", "voice_kind", "already_claimed"}
                    or claim.get("runtime_generation") != self._runtime
                    or claim.get("character_session_id") != character_id
                    or claim.get("character_state") != "character_locked"
                    or claim.get("voice_kind") != "base"
                    or type(claim.get("already_claimed")) is not bool):
                raise TtsWorkerError("audio_protocol_error")
            if reference is not None:
                prepared = self._request("prepare_voice", cancel_event,
                                         runtime_generation=self._runtime,
                                         character_session_id=character_id, reference=reference)
                handle, revision = prepared.get("prepared_voice_id"), prepared.get("reference_revision")
                if (set(prepared) != {"id", "ok", "prepared_voice_id", "runtime_generation",
                                     "reference_revision", "cache_hit"}
                        or not _hex(handle, 32) or not _hex(revision, 64)
                        or prepared.get("runtime_generation") != self._runtime
                        or type(prepared.get("cache_hit")) is not bool):
                    raise TtsWorkerError("audio_protocol_error")
                self._handle, self._revision = handle, revision
            self._character, self._prepared_spec = character_id, deepcopy(spec)
        except BaseException:
            self._peer.abort_and_wait()
            self._character = self._runtime = self._handle = self._revision = None
            self._prepared_spec = None
            raise

    def generate(self, text, output_path):
        return self.generate_cancellable(text, output_path, None)

    def generate_cancellable(self, text, output_path, cancel_event):
        self._lane()
        if not self.ready:
            raise TtsWorkerError("audio_worker_not_ready")
        if type(text) is not str or not text.strip() or len(text.encode("utf-8")) > MAX_TEXT_BYTES:
            raise TtsWorkerError("audio_text_refused")
        path = Path(os.path.abspath(output_path))
        if self._output_dir is not None and not path.is_relative_to(self._output_dir):
            raise TtsWorkerError("audio_output_refused")
        frame = dict(text=text, output_path=str(path),
                     settings=normalize_settings(self._active_settings),
                     runtime_generation=self._runtime, character_session_id=self._character)
        if self._handle is None:
            frame["no_ref"] = True
        else:
            frame["prepared_voice_id"] = self._handle
            if not self._prepared_reference_only:
                frame.update(reference=deepcopy(self._reference), reference_revision=self._revision)
        frame = normalize_payload(dict(type="generate", **frame))
        frame.pop("type")
        try:
            response = self._request("generate", cancel_event, **frame)
            if (set(response) != {"id", "ok", "output_path", "used_seed", "generation_seconds",
                                  "prepared_voice_id", "runtime_generation", "reference_revision",
                                  "cached", "cache_hit"}
                    or response.get("runtime_generation") != self._runtime
                    or type(response.get("output_path")) is not str
                    or not Path(response["output_path"]).is_absolute()
                    or Path(os.path.abspath(response["output_path"])) != path
                    or type(response.get("used_seed")) is not int
                    or isinstance(response.get("generation_seconds"), bool)
                    or not isinstance(response.get("generation_seconds"), (int, float))
                    or not math.isfinite(response["generation_seconds"])
                    or response["generation_seconds"] < 0
                    or type(response.get("cached")) is not bool
                    or type(response.get("cache_hit")) is not bool):
                raise TtsWorkerError("audio_protocol_error")
            if self._handle is None:
                if (response.get("prepared_voice_id") is not None
                        or response.get("reference_revision") is not None
                        or response["cached"] or response["cache_hit"]):
                    raise TtsWorkerError("audio_protocol_error")
            elif (not _hex(response.get("prepared_voice_id"), 32)
                  or response.get("reference_revision") != self._revision
                  or response["cached"] is not True
                  or (self._prepared_reference_only and (response.get("prepared_voice_id") != self._handle
                      or response["cache_hit"] is not True))):
                raise TtsWorkerError("audio_protocol_error")
            else:
                # v4 fallback can reacquire a new or already-resident handle.
                # Runtime and effective reference revision bind either outcome.
                self._handle = response["prepared_voice_id"]
        except BaseException:
            self._peer.abort_and_wait()
            self._character = None
            self._prepared_spec = None
            raise

    def close(self):
        self._lane()
        peer = self._peer
        self._character = self._runtime = self._handle = self._revision = None
        self._prepared_spec = None
        self._active_settings = None
        if peer is None:
            return
        try:
            peer.close()
            if not peer.returned:
                raise TtsWorkerError("audio_worker_return_unknown")
        except BaseException:
            self.historical_close_failure = True
            raise
        self.historical_close_failure |= bool(getattr(peer, "historical_close_failure", False))
        self._peer = None


def _hex(value, size):
    return (type(value) is str and len(value) == size
            and all(c in "0123456789abcdef" for c in value))
