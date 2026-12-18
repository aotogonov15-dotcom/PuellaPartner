"""Ordinary multi-turn conversation on S1's event and persistence owner."""
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path
import json

from PySide6.QtCore import QCoreApplication, Signal

from app.llm.generation import ResponsesGeneration
from app.llm.http_offline import SyntheticBackend
from app.llm.lab_local_chat import (DEFAULT_MODEL as DEFAULT_LOCAL_MODEL, ENDPOINT as LOCAL_ENDPOINT,
                                    LAB_GUIDANCE as LOCAL_LAB_GUIDANCE, LOCAL_MODELS,
                                    MODE as LOCAL_MODE, LabLocalGeneration, local_settings)
from app.llm.offline import synthetic_events
from app.llm.responses import LLMFailure, prepare_request, text_bytes, MAX_PERSONA_BYTES
from app.llm.structured_reply import ActingCue, GUIDANCE as STRUCTURED_GUIDANCE, LAB_ACTING_GUIDANCE
from app.s1.model import MAX_TEXT_BYTES
from app.s1.controller import ConversationController
from app.s1.fake import FakeGeneration
from app.s5.credentials import WindowsUserSessionCredentials

from .catalog import Catalog, CatalogError
from .metering import UsageCollector, UsageLedger, TokenUsage
from .runtime import Runtime, OwnedClient, NormalTransport
from .settings import AppSettings, Preferences, reference_price
from .storage import normal_storage
from .memory_controller import MemoryControls
from .memory_context import attach_memory
from .data_protection import DataProtectionControls
from .conversation_controller import ConversationControls
from .irodori_launch import LAB_MODEL_ID


DIALOGUE_FORMAT_GUIDANCE = (
    "\n\n【返答形式】\n"
    "キャラクター設定と会話の文脈に従い、自分が声に出す台詞だけを「…」で囲んでください。"
    "台詞内に「」や『』は置かないでください。どの括弧も入れ子にせず、語句の強調にも使わないでください。"
    "他者の発話や引用は台詞を閉じてから、外側の独立した『…』に書いてください。"
    "台詞を続けるときは新しい「…」を使い、描写・動作・心の声は括弧の外に書いてください。\n"
    "書式例：「聞こえました。」係員の声がする。『準備ができました。』「向かいます。」"
)

LAB_VOICE_GUIDANCE = (
    "\n\n短い相づちや言いよどみから本人の言葉が自然に一息で続くときは、途中に描写を挟まず、同じ本人発話に収めてください。"
    "動作や心の声はnarration、他者の言葉は出典付きのquoteに分けてください。一言で自然に終わるときは、そのままで構いません。"
)


class _SyntheticRegistry:
    HKEY_CURRENT_USER="synthetic-hkcu"
    KEY_QUERY_VALUE=1
    REG_SZ=1
    @staticmethod
    def OpenKey(*args):
        return object()
    @staticmethod
    def QueryValueEx(handle,name):
        return "synthetic-normal-private-token",1
    @staticmethod
    def CloseKey(handle):
        pass


def synthetic_backend(request,control):
    text=("【HTTP模擬応答】"+request.character_name+"：\n"+request.user+
          "\n成功履歴 "+str(len(request.history))+" 往復の文脈を受け取りました。")
    if request.structured_reply:
        narration = f"HTTP模擬応答。成功履歴は{len(request.history)}往復。"
        if request.lab_acting:
            reply = {"before": [{"narration": narration}], "lead": {
                "text": "受け取りました。", "face": "smile", "hand": "rest", "changes": [],
            }, "continuations": [], "after": []}
        else:
            reply = {"segments": [{"kind": "narration", "text": narration}, {"kind": "speech", "text": "受け取りました。"}]}
        text = json.dumps(reply, ensure_ascii=False)
    events=list(synthetic_events(text))
    used_input=120+40*len(request.history)
    used_output=min(request.llm_settings.max_output_tokens,24)
    for event in events:
        if event["type"]=="response.completed":
            event["response"]["usage"]={"input_tokens":used_input,"output_tokens":used_output,
                "total_tokens":used_input+used_output,"input_tokens_details":{"cached_tokens":0},
                "output_tokens_details":{"reasoning_tokens":0}}
    data=b"".join(("event: "+event["type"]+"\ndata: "+
        json.dumps(event,ensure_ascii=False,separators=(",",":"))+"\n\n").encode() for event in events)
    backend=SyntheticBackend()
    backend.wire=b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: "+str(len(data)).encode()+b"\r\nConnection: close\r\n\r\n"+data
    return backend


@dataclass
class _Job:
    worker: object
    collector: object
    outcome: str | None=None
    backend: object=None


class NormalController(ConversationControls, DataProtectionControls, MemoryControls, ConversationController):
    protection_completed = Signal(object)
    reference_completed = Signal(object)
    management_finished = Signal(str, str, object)
    memory_changed = Signal()
    memory_completed = Signal(str, object)

    def __init__(self,target,*,mode="fake",runtime=None,catalog=None,storage=None,
                 backend_factory=None,close_timeout=2.0,parent=None,audio_factory=None,
                 managed_voice=None, character_lab=False):
        if mode not in ("fake","http-offline","openai"):
            raise ValueError("mode")
        if managed_voice is not None:
            from .managed_voice import ManagedVoiceConnection
            if type(managed_voice) is not ManagedVoiceConnection:
                raise ValueError("managed_voice_connection_refused")
            self._managed_voice_factory=managed_voice.factory(target.root, store_id=target.store_id)
            self._managed_voice_model=managed_voice.launch.model_id
        else:
            self._managed_voice_factory=None
            self._managed_voice_model=None
        self._store_bound_voice = managed_voice is not None and managed_voice.store_id is not None
        self._character_lab = character_lab
        self._speech_waiting_for_save = None
        self._conversation_init()
        self._protection_init()
        self._memory_init()
        self.mode=mode
        self._local_model = DEFAULT_LOCAL_MODEL
        self.presentation_ready=True
        self.runtime=Runtime() if runtime is None else runtime
        self.api_enabled=False
        self.api_access_revision=0
        self.last_error_code=None
        self.catalog=Catalog(target.root/"characters") if catalog is None else catalog
        self.preference_store=Preferences(target.root, character_lab=character_lab)
        self.preferences=self.preference_store.value
        self.settings_warning=self.preference_store.warning
        self.session_requests_used=0
        self.usage_ledger=UsageLedger(target.root/"usage")
        self._jobs={}
        self._backend_factory=backend_factory
        self._new_character=None
        self.audio=None
        # Offline audio choices are session-local, never live launch authority.
        self.audio_backend="fake"
        self.audio_model="synthetic-a"
        self.irodori_status="実Irodori-TTS起動は未承認（CLOSED）です。"
        self._audio_fault=""
        self._audio_revision=None
        # Resolve the optional module before allocating a storage worker.
        if audio_factory is None:
            from .audio import AudioPipeline
            audio_factory=AudioPipeline
        owner=storage or normal_storage(target,self.catalog.characters)
        # The normal owner lives under the GUI application even for direct composition.
        # Self-bound callbacks form cycles; worker-thread GC must not destroy QTimers.
        parent=QCoreApplication.instance() if parent is None else parent
        super().__init__(target,storage=owner,provider=self._provider_for(mode),
            llm_settings=self.preferences.llm,characters=self.catalog.characters,
            character_source=self._character,request_preparer=self._prepare,
            generation_factory=self._generation,close_timeout=close_timeout,parent=parent)
        self.audio=audio_factory(target.root,parent=self)
        self._audio_revision=self.audio.revision
        self.message="会話保存先を確認しています。"

    @property
    def audio_message(self):
        message=self._audio_fault or (self.audio.message if self.audio is not None else "音声なし")
        if self.audio_backend=="managed-irodori":
            if self.audio is not None and self.audio.ready and not self.audio_ready:
                return "選択キャラクターの音声は次の返答で準備します。"
            message=(message.replace("（実TTSではありません）", "")
                    .replace("Fake確認音", "キャラクター音声").replace("Fake音声", "キャラクター音声"))
        return message

    @property
    def audio_ready(self):
        if self._audio_fault or self.audio is None:
            return False
        if self.audio_backend=="managed-irodori":
            return self.audio.ready_for(self.selected_character_id)
        return self.audio.ready

    @property
    def managed_voice_available(self):
        return self._managed_voice_factory is not None

    @property
    def audio_cleanup_unconfirmed(self):
        return bool(self._audio_fault or (self.audio is not None and self.audio.cleanup_unconfirmed))

    @property
    def audio_cleanup_faulted(self):
        return bool(self._audio_fault or (self.audio is not None and self.audio.cleanup_faulted))

    @property
    def can_retry_audio_cleanup(self):
        return bool(self.audio is not None and (self.audio.can_retry_cleanup or
            (self._audio_fault and self.audio.physically_closed)))

    def _audio_call(self, method, *args, **kwargs):
        # Audio is an observer, never a persistence or LLM admission authority.
        if self.audio is None:
            return None
        if self._audio_fault and method not in ("cancel","disable","begin_close","poll","retry_cleanup"):
            return None
        try:
            return getattr(self.audio,method)(*args,**kwargs)
        except Exception:
            self._audio_fault="音声処理を確認できません。テキストは継続できます。音声資源の終了を確認してください。"
            try:
                self.audio.cancel()
            except Exception:
                pass
            self.changed.emit()
            return None

    @property
    def can_configure_audio(self):
        audio=self.audio
        return bool(self.idle_boundary() and not self._audio_fault and audio is not None
            and not audio.enabled and not audio.busy and audio.physically_closed)

    def configure_audio_backend(self, backend, model_id="synthetic-a"):
        self._owner()
        if not self.can_configure_audio:
            return False
        speech_options=()
        playback_options={}
        if backend=="managed-irodori":
            if not self.managed_voice_available:
                return False
            model_id=self._managed_voice_model
            factory,revision=self._managed_voice_factory,"managed-irodori:"+model_id
            if model_id == LAB_MODEL_ID:
                # Group short sentences within one complete speaker span.
                from app.services.streaming_text_chunker import DEFAULT_MIN_CHARS
                from .lab_voice import LabClipDiagnostic
                speech_options=(DEFAULT_MIN_CHARS, LabClipDiagnostic)
                playback_options={"float32":True}
        elif backend not in ("fake","worker-offline") or model_id not in ("synthetic-a","synthetic-b"):
            return False
        elif backend=="fake":
            from .audio import FakeSynthesizer
            factory, revision, model_id=FakeSynthesizer, "default-fake", "synthetic-a"
        else:
            from .tts_worker import offline_synthesizer_factory
            factory=offline_synthesizer_factory(model_id, output_dir=self.storage.target.root/"audio")
            revision="worker-offline:"+model_id
        if not self._audio_call("configure_synthesizer",factory,revision,*speech_options,**playback_options):
            return False
        self.audio_backend, self.audio_model=backend,model_id
        self.changed.emit()
        return True

    def configure_irodori(self, spec, voices=None, *, peer_factory=None):
        """Bind an explicit candidate; data and configuration grant no launch right.

        peer_factory is a composition/test injection, never a GUI/JSON choice.
        The production factory and Native backend keep their own CLOSED guard.
        """
        self._owner()
        if not self.can_configure_audio:
            return False
        from .irodori_launch import production_synthesizer_factory
        try:
            factory=production_synthesizer_factory(spec, voices=voices, peer_factory=peer_factory)
        except (ValueError, TypeError):
            self.notice="Irodori接続構成を確認できません。テキスト会話は継続できます。"
            self.changed.emit()
            return False
        if Path(spec.output_root)!=self.storage.target.root/"audio":
            self.notice="Irodoriの音声出力先を、この会話保存先のaudioに合わせてください。"
            self.changed.emit()
            return False
        if not self._audio_call("configure_synthesizer",factory,factory.revision):
            return False
        self.audio_backend, self.audio_model="irodori",spec.model_id
        self.irodori_status=("接続検証は注入backendのみ。実Irodori-TTS起動はCLOSEDです。"
            if peer_factory is not None else "実Irodori-TTS起動は未承認（CLOSED）です。")
        self.changed.emit()
        return True

    def enable_audio(self):
        self._owner()
        if not self.idle_boundary() or self._audio_fault or self.snapshot is None:
            return False
        character_id=self.selected_character_id
        if character_id not in {item[0] for item in self.characters}:
            return False
        result=self._audio_call("enable",character_id)
        self.changed.emit()
        return bool(result)

    def disable_audio(self):
        self._owner()
        self._audio_call("disable")
        self.changed.emit()

    def retry_audio_cleanup(self):
        self._owner()
        self._audio_call("retry_cleanup")
        if self.audio is not None and self.audio.physically_closed:
            self._audio_fault=""
        self.changed.emit()

    def _request_committed(self, request):
        self.memory_selected_ids = ()
        self._memory_selected_query = ""
        self.memory_changed.emit()
        if self.active is not None and not self.active.cancelled and not self.closing:
            self._audio_call("accepted",request.generation,request.character_id)

    def _delta_received(self, request, text):
        if not self._voice_waits_for_save():
            self._audio_call("delta",request.generation,text)

    def _voice_waits_for_save(self):
        return self.mode == LOCAL_MODE or (self._store_bound_voice and self.audio_backend == "managed-irodori")

    def _generation_final(self, event):
        if not self.active.request.structured_reply:
            super()._generation_final(event)
            return
        if type(event.speech) is not tuple or any(type(line) is not str for line in event.speech):
            self._generation_failed("invalid_response")
            return
        audio_args = (event.speech,)
        if self.active.request.lab_acting:
            acting = event.acting
            if (type(acting) is not tuple or len(acting) != len(event.speech)
                    or any(type(cue) is not ActingCue for cue in acting)):
                acting = ()
            audio_args += (acting, True)
        hold = self._voice_waits_for_save()
        if hold:
            self._speech_waiting_for_save = (event.generation, "complete_speech", *audio_args)
        super()._generation_final(event)
        if not hold:
            self._audio_call("complete_speech", event.generation, *audio_args)

    def _generation_failed(self, code):
        if not self.active.request.structured_reply:
            super()._generation_failed(code)
            return
        self._generation_error(code)
        reason = {"invalid_response": "provider_result_invalid", "output_limit": "provider_result_invalid",
                  "incomplete": "provider_incomplete", "stream_ended": "provider_incomplete"}.get(code, "provider_error")
        self._save_terminal("FAILED", reason=reason)

    def _save_terminal(self, status, text=None, reason=None):
        active=self.active
        first=active is not None and active.terminal is None
        super()._save_terminal(status,text,reason)
        if first:
            if status!="SUCCEEDED":
                self._audio_call("failed",active.request.generation)
            elif not active.request.structured_reply:
                generation = active.request.generation
                if self._voice_waits_for_save():
                    self._speech_waiting_for_save = (generation, "complete", text)
                else:
                    self._audio_call("complete", generation, text)

    def stop(self, reason="user_cancelled"):
        self._owner()
        self._memory_cancel()
        if self.memory_preparing:
            self._announce("stopping", "記憶の確認を中断しました。保存担当の結果を待っています。発言は未受付です。")
        self._audio_call("cancel")
        super().stop(reason)
        self.changed.emit()

    def switch(self, conversation_id):
        self._owner()
        if self.protection_busy or self._conversation_job is not None or self._conversation_unconfirmed:
            return False
        if not self._memory_database_available:
            return False
        if self.memory_busy and not self.memory_preparing:
            return False
        # A return to the current conversation supersedes a queued destination.
        if (not self.closing and self.snapshot is not None
                and self.state not in ("unsaved","pending","failed")
                and any(c.id==conversation_id for c in self.snapshot.conversations)):
            self._conversation_destination = None
            if conversation_id == self.snapshot.selected:
                self._next_selection = None
        # Stop audio only for a valid, different conversation selection.
        if (not self.closing and self.snapshot is not None
                and self.state not in ("unsaved","pending","failed")
                and conversation_id!=self.snapshot.selected
                and any(c.id==conversation_id for c in self.snapshot.conversations)):
            self._conversation_destination = None
            self._memory_switch()
            self._audio_call("cancel")
        return super().switch(conversation_id)

    def _load(self):
        # Normal navigation writes have the same confirmation barrier as create.
        selected = self._next_selection or (self.snapshot.selected if self.snapshot else None)
        self._next_selection = None
        self._conversation_job = ("snapshot", self.storage.submit("snapshot", selected))
        self._announce("conversation_change", "会話を読み込んでいます。")

    def _begin_storage_close(self):
        if self._conversation_job is not None or self._conversation_unconfirmed:
            self._announce("conversation_closing_unconfirmed",
                "会話の変更結果を確認してから終了します。未確認の場合は保存状態を再確認してください。")
            return
        self._audio_call("begin_close")
        if self.audio is not None:
            self._audio_call("poll")
            if not self.audio.physically_closed:
                self._announce("audio_closing","音声の終了未確認：生成・再生参照の帰還を待っています。"+self.audio_message)
                return
            # An explicit physical-close witness resolves earlier observer errors.
            self._audio_fault=""
        super()._begin_storage_close()

    @staticmethod
    def _provider_for(mode):
        return {"fake":"fake","http-offline":"openai-http-offline","openai":"openai",LOCAL_MODE:LOCAL_MODE}[mode]

    @property
    def provider_label(self):
        return {"fake":"Fake / ローカル模擬","http-offline":"OpenAI HTTP / 模擬・外部送信なし",
                "openai":"OpenAI / https://api.openai.com/v1/responses",
                LOCAL_MODE:"ローカル LLM / LM Studio"}[self.mode]

    @property
    def uses_live_llm(self):
        return self.mode in ("openai", LOCAL_MODE)

    def _announce(self,state,message):
        if (state in ("cleanup_unconfirmed","closing_unconfirmed")
                or (self.api_enabled and self.api_access_state=="unknown")):
            self._revoke_access()
        message=message.replace("・テキスト専用。","。").replace("合成データ用の試験保存先です。","この保存先に会話を保存します。").replace("試験保存先","会話保存先")
        super()._announce(state,message)

    def _revoke_access(self):
        self.api_access_revision+=1
        revoke=getattr(self.runtime,"deactivate",None)
        if callable(revoke):
            revoke()
        self.api_enabled=False

    @property
    def api_access_state(self):
        worker=None if self.active is None else self.active.worker
        if (self.native_construction_unconfirmed or self.shutdown_unconfirmed
                or (worker is not None and getattr(worker,"cleanup_unconfirmed",False))):
            return "unknown"
        if self.closing and self.state!="closed":
            return "closing"
        return "enabled" if self.uses_live_llm and self.api_enabled else "closed"

    def begin_close(self):
        self._owner()
        self._conversation_destination = None
        self._revoke_access()
        self._audio_call("begin_close")
        super().begin_close()

    def interrupt_resume(self):
        self._owner()
        self._revoke_access()
        super().interrupt_resume()
        self.notice=("中断・復帰を検知しました。ローカル接続は無効です。再度有効化すると再開できます。"
            if self.mode==LOCAL_MODE else
            "中断・復帰を検知しました。有料APIは無効です。再開する場合はもう一度同意して有効化してください。")
        self.changed.emit()

    def _generation_error(self,code):
        super()._generation_error(code)
        self.last_error_code=code
        if self.uses_live_llm:
            self._revoke_access()

    def idle_boundary(self):
        return (self.state=="idle" and self.active is None and self._pending is None
                and not self.closing and not self.memory_busy and not self.protection_busy
                and self._conversation_job is None and not self._conversation_unconfirmed)

    @property
    def can_send(self):
        return (self.presentation_ready and not self.conversation_busy and not self._conversation_unconfirmed
            and super().can_send) and self._memory_database_available and not self.memory_busy and (self.mode=="fake" or (
            self.session_requests_used<self.preferences.max_session_requests
            and (not self.uses_live_llm or self.api_enabled)))

    @property
    def native_construction_unconfirmed(self):
        return any(getattr(job.backend,"construction_failed",False) for job in self._jobs.values())

    @property
    def can_retry_cleanup(self):
        return False if self.native_construction_unconfirmed else super().can_retry_cleanup

    def _character(self,cid):
        profile=self.catalog.get(cid)
        return profile.display_name,profile.build_instructions()

    def _live_guard(self):
        if not self.uses_live_llm or not self.api_enabled or self.closing:
            raise LLMFailure("not_authorized")
        self.runtime.require()

    def enable_api(self):
        self._owner()
        if not self.uses_live_llm or not self.idle_boundary():
            return False
        try:
            activate=getattr(self.runtime,"activate",None)
            if callable(activate):
                activate()
            self.runtime.require()
        except Exception:
            self._revoke_access()
            self.notice="実通信入口はCLOSEDです。別途承認された限定検証まで有効化できません。"
            self.changed.emit()
            return False
        self.api_enabled=True
        self.last_error_code=None
        self.notice=(f"この起動中だけ LM Studio への送信を有効にしました。接続先は {LOCAL_ENDPOINT} です。"
            if self.mode==LOCAL_MODE else
            "OpenAIへの有料送信をこの起動中だけ有効にしました。キーと利用権限は送信時に確認します。")
        self.changed.emit()
        return True

    def disable_api(self):
        self._owner()
        self._revoke_access()
        if self.active is not None:
            self.stop("user_cancelled")
        destination = "ローカル送信" if self.mode == LOCAL_MODE else "有料送信"
        self.notice = destination + "を無効にしました。受理済みの保存・終了処理を決着します。"
        self.changed.emit()

    def set_mode(self,mode):
        self._owner()
        if (mode not in ("fake", "http-offline", "openai", LOCAL_MODE)
                or (mode == LOCAL_MODE and not self._character_lab) or not self.idle_boundary()):
            return False
        self._revoke_access()
        self.last_error_code=None
        self.mode,self.provider=mode,self._provider_for(mode)
        self.notice=self.provider_label
        self.changed.emit()
        return True

    @property
    def local_model(self):
        return self._local_model

    def set_local_model(self, model):
        self._owner()
        if (self.mode != LOCAL_MODE or not self.idle_boundary()
                or type(model) is not str or model not in LOCAL_MODELS):
            return False
        if model != self._local_model:
            self._revoke_access()
            self._local_model = model
            self.last_error_code = None
            self.notice = f"ローカルモデルを {LOCAL_MODELS[model]} に切り替えました。接続を再度有効化してください。"
            self.changed.emit()
        return True

    def apply_preferences(self,value,replace_invalid=False):
        self._owner()
        if not self.idle_boundary():
            return False
        try:
            value.validate()
            self.preference_store.save(value,replace_invalid=replace_invalid)
        except Exception:
            self.settings_warning="設定を保存できません。元の設定と入力を保持しています。"
            self.changed.emit()
            return False
        self._revoke_access()
        self.preferences,self.llm_settings=value,value.llm
        self.settings_warning=""
        self.changed.emit()
        return True

    def save_character(self,profile):
        self._owner()
        if not self.idle_boundary() or not self._memory_database_available:
            return False
        try:
            new_id=profile.character_id not in {p.character_id for p in self.catalog.profiles}
            self.catalog.save(profile)
            self.characters=self.catalog.characters
        except Exception:
            self.notice="キャラクター設定を保存できません。競合・破損・保存結果未確認の対象は上書きしません。"
            self.characters=self.catalog.characters
            self.changed.emit()
            return False
        if new_id:
            self._new_character=profile.character_id
            self._pending=("snapshot",self.storage.submit("sync_characters",self.characters),None)
            self._announce("loading","設定を保存しました。新しい会話を準備しています。")
        else:
            self.notice="キャラクター設定を保存しました。次の要求から使用します。"
            self.changed.emit()
        return True

    def _prepare(self,request):
        if type(request.persona) is not str or not request.persona:
            raise LLMFailure("invalid_response")
        structured = self.mode != "fake" and self.preferences.structured_reply
        lab_acting = structured and self._character_lab
        if lab_acting:
            guidance = LAB_ACTING_GUIDANCE
            if self.mode == LOCAL_MODE:
                guidance += LOCAL_LAB_GUIDANCE
        else:
            guidance = STRUCTURED_GUIDANCE if structured else DIALOGUE_FORMAT_GUIDANCE
        if (structured and self.audio_backend == "managed-irodori" and self.audio_model == LAB_MODEL_ID
                and self.audio is not None and self.audio.enabled):
            guidance += LAB_VOICE_GUIDANCE
        request = replace(request, persona=request.persona + guidance, structured_reply=structured, lab_acting=lab_acting)
        if self.mode == LOCAL_MODE:
            request = replace(request, llm_settings=local_settings(request.llm_settings, self._local_model))
        text_bytes(request.persona,maximum=MAX_PERSONA_BYTES,nonempty=True)
        text_bytes(request.user,maximum=MAX_TEXT_BYTES,nonempty=True)
        request, packed = attach_memory(request, self._memory_payload,
                                        include_notes=self.memory_enabled)
        self.memory_last_context = packed.payload
        self.memory_last_counts = (packed.notes, packed.references, packed.omitted)
        self.memory_notice = (f"送信対象：登録メモ{packed.notes}件、過去会話{packed.references}件。"
                              + packed.warning)
        if self.mode=="fake":
            return request
        if self.session_requests_used>=self.preferences.max_session_requests:
            raise LLMFailure("input_limit")
        if self.uses_live_llm:
            self._live_guard()
        return prepare_request(request)

    def _generation(self,request):
        if self.mode=="fake":
            return FakeGeneration(request)
        if self.session_requests_used>=self.preferences.max_session_requests:
            raise LLMFailure("input_limit")
        if self.mode == LOCAL_MODE:
            if (self.active is None or self.active.request.generation != request.generation
                    or request.llm_settings.model != self._local_model):
                raise LLMFailure("not_authorized")
            guard = self.runtime.bind_request(self._live_guard, self.active.initial_cancel)
            self.session_requests_used += 1
            return LabLocalGeneration(request, guard)
        self.session_requests_used+=1
        collector=UsageCollector()
        self.usage_ledger.begin(request.generation,request.llm_settings.model,
            reference_price(request.llm_settings.model),source="provider" if self.mode=="openai" else "synthetic")
        live=self.mode=="openai"
        guard=self._live_guard if live else (lambda:None)
        source=None
        job=_Job(None,collector)
        def client_factory(options):
            def transport_factory(control,timeout):
                guard()
                if live:
                    bound_backend=getattr(self.runtime,"backend_for",None)
                    backend=(bound_backend(request,control,guard) if callable(bound_backend)
                             else self.runtime.backend(request,control))
                else:
                    backend=(synthetic_backend(request,control) if self._backend_factory is None
                             else self._backend_factory(request,control))
                job.backend=backend
                return NormalTransport(control,backend)
            return OwnedClient(options,credential_source=source,
                transport_factory=transport_factory,collector=collector)
        try:
            if live:
                bind=getattr(self.runtime,"bind_request",None)
                if callable(bind):
                    if self.active is None or self.active.request.generation!=request.generation:
                        raise LLMFailure("not_authorized")
                    guard=bind(self._live_guard,self.active.initial_cancel)
            source=(self.runtime.source(guard) if live else
                    WindowsUserSessionCredentials(guard,registry_factory=_SyntheticRegistry))
            worker=ResponsesGeneration(request,client_factory=client_factory)
            job.worker=worker
            self._jobs[request.generation]=job
            return worker
        except Exception:
            if source is not None:
                source.close()
            self.usage_ledger.finish(request.generation,None,outcome="FAILED")
            raise

    def _write_result(self,purpose,result):
        super()._write_result(purpose,result)
        if purpose == "terminal" and self._speech_waiting_for_save is not None:
            generation, method, *audio_args = self._speech_waiting_for_save
            self._speech_waiting_for_save = None
            # A later retry can settle the text, but cannot release this audio.
            if not self.closing and self.active is not None and self.active.request.generation == generation:
                if result.outcome == "committed":
                    self._audio_call(method, generation, *audio_args)
                else:
                    self._audio_call("complete_speech", generation, ())
        if (purpose=="terminal" and result.outcome=="committed" and self.active is not None
                and self.active.request.generation in self._jobs):
            self._jobs[self.active.request.generation].outcome=self.active.terminal.status

    def _collect_usage(self):
        changed=False
        for generation,job in list(self._jobs.items()):
            if job.worker is not None and job.worker.physically_finished and job.outcome is not None:
                self.usage_ledger.finish(generation,job.collector.snapshot(),outcome=job.outcome)
                del self._jobs[generation]
                changed=True
        if changed:
            self.changed.emit()

    def poll(self):
        self._owner()
        self._poll_protection()
        # S1 adjudicates a suspend/resume gap before any audio result can start.
        # In particular, do not pump a queued old WAV before its cancellation.
        # A failed final save can hold S1 before cleanup_unconfirmed is announced.
        # Observe resource uncertainty independently of the save barrier.
        if self.api_enabled and self.api_access_state=="unknown":
            self._revoke_access()
            self.changed.emit()
        self._collect_usage()
        # Startup/catalog snapshots can also contain a navigation write. Check
        # owner state before S1 can schedule close after a failed Future.
        if (self._pending is not None and self._pending[0] in ("startup", "snapshot")
                and self._pending[1].done() and self._conversation_job is None):
            try:
                failed = self._pending[1].exception() is not None
            except Exception:
                failed = True
            if failed:
                self._conversation_job = ("conversation_status", self.storage.submit("conversation_status"))
        super().poll()
        self._poll_memory()
        self._collect_usage()
        self._audio_call("poll")
        if self.audio is not None and self.audio.revision!=self._audio_revision:
            self._audio_revision=self.audio.revision
            self.changed.emit()
        self._poll_conversations()
        if self._new_character is not None and self.idle_boundary() and self.snapshot:
            character_id = self._new_character
            self._new_character = None
            self.select_character(character_id)

    def retry(self):
        if self._conversation_unconfirmed:
            return self.reconcile_conversations()
        return super().retry()

    def cost_preview(self):
        settings = self.preferences.llm
        model = settings.model
        price = reference_price(model)
        if price is None:
            return {"model": model, "known": False, "estimated_request_usd": None,
                    "warning": "参考単価未登録。最新の単価と利用権限を確認してください。"}
        warning = "標準単価による推計です。契約・処理tierなどで実請求は変わります。"
        if model == "gpt-4.1-mini":
            warning += " このモデルはDeprecated、2027-01-14停止予定です。"
        if date.today() > price.checked_on + timedelta(days=7):
            warning += " 単価の確認日から7日を過ぎています。最新の単価を確認してください。"
        assumed = settings.max_input_bytes + 2048
        output = settings.max_output_tokens
        estimated = price.cost(TokenUsage(assumed, output, assumed + output))
        return {"model": model, "known": True, "input_usd_per_million": str(price.input_usd_per_million),
                "output_usd_per_million": str(price.output_usd_per_million),
                "estimated_request_usd": str(estimated), "warning": warning,
                "input_tokens_assumed": assumed, "checked_on": price.checked_on.isoformat(),
                "source": "input bytes treated as tokens plus overhead"}
