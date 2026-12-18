"""Non-secret application settings. No credentials or live consent are persisted."""
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path

from PySide6.QtCore import QLockFile
from app.models.llm_settings import LLMSettings


@dataclass(frozen=True)
class AppSettings:
    llm: LLMSettings = field(default_factory=lambda: LLMSettings(
        model="gpt-4.1-mini", max_output_tokens=1024, max_input_bytes=262144,
        read_timeout_seconds=10, total_timeout_seconds=60))
    max_session_requests: int = 20
    structured_reply: bool = False

    def validate(self):
        if type(self) is not AppSettings or type(self.llm) is not LLMSettings:
            raise ValueError("settings_invalid")
        self.llm.validate()
        if self.llm.model.lower().startswith("sk-"):
            raise ValueError("model_invalid")
        if self.llm.model.startswith("gpt-4.1") and self.llm.reasoning_effort is not None:
            raise ValueError("reasoning_not_supported")
        if type(self.max_session_requests) is not int or not 1 <= self.max_session_requests <= 10000:
            raise ValueError("session_limit")
        if type(self.structured_reply) is not bool:
            raise ValueError("settings_invalid")

    def record(self):
        self.validate()
        result = {"schema": "puella-normal-settings-v1", "llm": asdict(self.llm),
                  "max_session_requests": self.max_session_requests}
        if self.structured_reply:
            result["structured_reply"] = True
        return result

    @classmethod
    def from_record(cls, record):
        keys = {"schema", "llm", "max_session_requests"}
        if (type(record) is not dict or not keys <= record.keys() <= keys | {"structured_reply"}
                or record["schema"] != "puella-normal-settings-v1" or type(record["llm"]) is not dict):
            raise ValueError("settings_invalid")
        result = cls(LLMSettings(**record["llm"]), record["max_session_requests"],
                     structured_reply=record.get("structured_reply", False))
        result.validate()
        return result


def reference_price(model):
    if model == "gpt-4.1-mini":
        rates = ("0.40", "1.60", "0.10")
    elif model in ("gpt-5.4-mini", "gpt-5.4-mini-2026-03-17"):
        rates = ("0.75", "4.50", "0.075")
    else:
        return None
    from .metering import PriceReference
    return PriceReference(model, *map(Decimal, rates), date(2026, 11, 22))


class Preferences:
    def __init__(self, root, *, character_lab=False):
        self.path = Path(root)/"settings.json"
        self._defaults = AppSettings()
        if character_lab:
            llm = replace(self._defaults.llm, model="gpt-5.4-mini-2026-03-17", reasoning_effort="none")
            self._defaults = replace(self._defaults, llm=llm, structured_reply=True)
        self.reload()

    def reload(self):
        self.value, self.warning, self._revision = AppSettings(), "", None
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            self.value = self._defaults
            return
        except OSError:
            self.warning = "settings_unreadable"
            return
        self._revision = sha256(raw).hexdigest()
        try:
            def pairs(items):
                result={}
                for key,value in items:
                    if key in result:
                        raise ValueError()
                    result[key]=value
                return result
            value=json.loads(raw,object_pairs_hook=pairs)
            self.value=AppSettings.from_record(value)
        except Exception:
            self.warning="settings_invalid_preserved"

    def save(self, value, *, replace_invalid=False):
        value.validate()
        if self.warning and not replace_invalid:
            raise ValueError("settings_invalid_preserved")
        lock=QLockFile(str(self.path)+".lock")
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            raise ValueError("settings_busy")
        temporary=self.path.with_name("."+os.urandom(12).hex()+".settings.tmp")
        try:
            actual=sha256(self.path.read_bytes()).hexdigest() if self.path.exists() else None
            if actual!=self._revision:
                raise ValueError("settings_changed")
            raw=(json.dumps(value.record(),ensure_ascii=False,sort_keys=True)+"\n").encode()
            with temporary.open("xb") as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            temporary.replace(self.path)
            if self.path.read_bytes()!=raw:
                raise ValueError("settings_publication_unknown")
            self.value,self.warning,self._revision=value,"",sha256(raw).hexdigest()
        except OSError:
            raise ValueError("settings_save_unconfirmed") from None
        finally:
            temporary.unlink(missing_ok=True)
            lock.unlock()
