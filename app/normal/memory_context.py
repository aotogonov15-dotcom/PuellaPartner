"""Bounded user memory data, frozen before the normal initial write."""
from dataclasses import dataclass, replace
import json
import unicodedata

from app.llm.responses import MEMORY_GUIDANCE, MAX_MEMORY_CONTEXT_BYTES
from app.llm.structured_reply import structured_input_bytes
from .memory import (MemoryContext, MemoryNote, HistoryReference,
                     MAX_MEMORY_BODY_BYTES, MAX_MEMORY_TITLE_BYTES)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def query_prefix(text):
    return text.encode("utf-8")[:256].decode("utf-8", errors="ignore")


@dataclass(frozen=True)
class PackedMemory:
    payload: str = ""
    notes: int = 0
    references: int = 0
    omitted: int = 0
    warning: str = ""


def _text(value, maximum, *, nonempty=False):
    return (type(value) is str and "\0" not in value and (bool(value) or not nonempty)
            and len(value.encode("utf-8")) <= maximum)


def _key(value):
    return unicodedata.normalize("NFC", value).strip()


def pack_memory(context, character_id, *, budget=8192, include_notes=True, history=(), conversation_id=None):
    """References are historical excerpts, never new confirmed user facts."""
    if context is None:
        return PackedMemory()
    if type(context) is not MemoryContext or context.snapshot.character_id != character_id:
        return PackedMemory(warning="記憶の対象を確認できないため使用しません。")
    if conversation_id is not None and any(scope and scope != conversation_id for scope in (
            context.conversation_id, context.snapshot.conversation_id)):
        return PackedMemory(warning="記憶の会話対象を確認できないため使用しません。")
    notes, refs, warnings = [], [], []
    duplicate_refs = 0
    if not context.snapshot.available:
        warnings.append("登録メモを確認できないため使用しません。")
    elif include_notes:
        seen = set()
        for note in sorted(context.snapshot.notes, key=lambda n: (-n.updated_at_us, n.id)):
            if (type(note) is not MemoryNote or note.character_id != character_id
                    or type(note.enabled) is not bool or type(note.revision) is not int
                    or note.revision < 1 or not _text(note.title, MAX_MEMORY_TITLE_BYTES)
                    or not _text(note.body, MAX_MEMORY_BODY_BYTES, nonempty=True)):
                notes = []
                warnings.append("登録メモの整合性を確認できないため使用しません。")
                break
            if note.enabled and _key(note.body) not in seen:
                seen.add(_key(note.body))
                notes.append(dict(kind="user_note", id=note.id, revision=note.revision,
                    updated_at_us=note.updated_at_us, title=note.title, text=note.body))
    if not context.search_available:
        warnings.append("過去会話の参照は利用できません。直近履歴と登録メモで続けます。")
    else:
        seen = {(_key(user), _key(assistant)) for user, assistant in history}
        ids = set()
        for ref in context.references:
            if (type(ref) is not HistoryReference or ref.character_id != character_id
                    or not _text(ref.user, 2048, nonempty=True)
                    or not _text(ref.assistant, 2048, nonempty=True)
                    or type(ref.accepted_at_us) is not int or ref.accepted_at_us < 0):
                refs = []
                warnings.append("過去会話の対象を確認できないため参照しません。")
                break
            key = (_key(ref.user), _key(ref.assistant))
            if ref.turn_id in ids or key in seen:
                duplicate_refs += 1
            else:
                ids.add(ref.turn_id)
                seen.add(key)
                refs.append(dict(kind="past_conversation", turn_id=ref.turn_id,
                    conversation_id=ref.conversation_id, title=ref.conversation_title,
                    accepted_at_us=ref.accepted_at_us, user=ref.user, assistant=ref.assistant,
                    excerpt=ref.truncated))
    envelope = dict(type="character_reference_data", character_id=character_id, items=[])
    used_notes = used_refs = 0
    omitted = duplicate_refs
    for item in notes + refs[:5]:
        candidate = {**envelope, "items": envelope["items"] + [item]}
        if len(canonical(candidate).encode("utf-8")) <= min(MAX_MEMORY_CONTEXT_BYTES, max(0, budget)):
            envelope = candidate
            used_notes += item["kind"] == "user_note"
            used_refs += item["kind"] == "past_conversation"
        else:
            omitted += 1
    if omitted:
        warnings.append(f"重複・入力上限により{omitted}件を省略しました。")
    payload = canonical(envelope) if envelope["items"] else ""
    return PackedMemory(payload, used_notes, used_refs, omitted, " ".join(warnings))


def attach_memory(request, context, *, include_notes=True):
    # Keep up to two newest successful pairs before allocating optional memory.
    reserve = sum(len(v.encode("utf-8")) for pair in request.history[-2:] for v in pair)
    available = (request.llm_settings.max_input_bytes
        - len(request.user.encode("utf-8")) - len(request.persona.encode("utf-8")))
    if request.structured_reply:
        available -= structured_input_bytes(request.lab_acting, provider=request.provider)
    budget = min(MAX_MEMORY_CONTEXT_BYTES, max(0, available - reserve
        - len(MEMORY_GUIDANCE.encode("utf-8"))))
    try:
        packed = pack_memory(context, request.character_id, budget=budget,
                             include_notes=include_notes, history=request.history, conversation_id=request.conversation_id)
    except (ValueError, TypeError, AttributeError, UnicodeError):
        packed = PackedMemory(warning="記憶の整合性を確認できないため使用しません。")
    return replace(request, memory_context=packed.payload), packed
