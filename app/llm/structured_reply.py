"""The fixed Responses schema and complete-reply projection for S31."""
from dataclasses import dataclass
import json
import re

from app.s1.model import MAX_TEXT_BYTES


SEGMENT_KINDS = ("speech", "narration", "quote")
LAB_LOCAL_PROVIDER = "lm-studio"
_FORMAT = {
    "type": "json_schema",
    "name": "character_reply",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["segments"],
        "properties": {
            "segments": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["kind", "text"],
                    "properties": {
                        "kind": {"type": "string", "enum": list(SEGMENT_KINDS)},
                        "text": {"type": "string"},
                    },
                },
            },
        },
    },
}
FACES = ("neutral", "smile", "warm_smile", "shy_smile", "joy", "shy", "relief", "concern", "surprise", "thoughtful")
HANDS = ("rest", "listen", "offer", "clasp", "wave", "tuck", "settle")
MAX_ACTING_CHANGES = 3
_ACTING_BOUNDARIES = tuple("。！？.!?、，,…\n")
LAB_SILENCE = "silent_on_purpose"


def _strict_object(properties):
    return {"type": "object", "additionalProperties": False, "required": list(properties),
            "properties": properties}


def _lab_text_format(display_pattern=None):
    text = {"type": "string"}
    display_text = text if display_pattern is None else {**text, "pattern": display_pattern}
    unspoken = {"type": "array", "items": {"anyOf": [
        _strict_object({"narration": display_text}),
        _strict_object({"quoted_from": text, "quote": display_text}),
    ]}}
    change = _strict_object({
        "at": text,
        "face": {"type": "string", "enum": [*FACES, "keep"]},
        "hand": {"type": "string", "enum": [*HANDS, "keep"]},
    })
    speech = _strict_object({
        "text": display_text,
        "face": {"type": "string", "enum": list(FACES)},
        "hand": {"type": "string", "enum": list(HANDS)},
        "changes": {"type": "array", "items": change},
    })
    lab = {"type": "json_schema", "name": "character_reply_direct_speech_v2", "strict": True,
           "schema": _strict_object({
               "before": unspoken,
               "lead": {"anyOf": [speech, {"type": "string", "enum": [LAB_SILENCE]}]},
               "continuations": {"type": "array", "items": _strict_object({"before": unspoken, "speech": speech})},
               "after": unspoken,
           })}
    # Keep the spoken text ahead of the acting cues in the requested key order.
    return json.dumps({"format": lab}, separators=(",", ":"))


_TEXT_FORMAT = json.dumps({"format": _FORMAT}, sort_keys=True, separators=(",", ":"))
_LAB_TEXT_FORMAT = _lab_text_format()
_LAB_FORMAT_SIGNATURE = json.dumps(json.loads(_LAB_TEXT_FORMAT), sort_keys=True, separators=(",", ":"))
STRUCTURED_INPUT_BYTES = len(',"text":' + _TEXT_FORMAT)
_LAB_INPUT_BYTES = len(',"text":' + _LAB_TEXT_FORMAT)
GUIDANCE = (
    "\n\n【構造化返答】"
    "キャラクター設定・記憶・会話文脈に従い、読まれる順にsegmentsへ書いてください。"
    "speechは本人が今声に出す台詞、narrationは描写・動作・心の声、quoteは他者の発話や引用です。"
    "他者の言葉はspeechの外の独立したquoteに置き、その後の本人の台詞は新しいspeechにしてください。"
    "表示用の「」や『』はアプリが付けるため、どのtextにも書かないでください。"
)
LAB_ACTING_GUIDANCE = (
    "\n\n【構造化返答】"
    "キャラクター設定・記憶・会話文脈に従い、本人が相手に今声に出して答える最初のセリフをleadに入れてください。"
    "leadには本人のセリフだけを書き、描写・心の声・他者の言葉は入れません。"
    "本人がもう一度話すたびにcontinuationsを1件追加し、そのセリフをspeechに書きます。"
    "セリフとセリフの間の動作は、次のspeechと同じ項目のbeforeに置きます。"
    "最初のセリフより前の描写は先頭のbefore、最後のセリフより後の描写はafterに置きます。不要な配列は空です。"
    "描写・動作・心の声にはnarrationを使います。他者の発言や掲示などを実際に引用するときだけ、"
    "quoted_fromにその話者や出典、quoteに引用文を書きます。自分の返事やその続きはすべて本人のセリフです。"
    "履歴の括弧にかかわらず今の話者で分類し、表示用の括弧を本文に入れません。"
    f"利用者から無言を求められたときなど、本人が意図的に一言も発しない場合だけleadに{LAB_SILENCE}を入れます。"
    "各発話で、話し始めに見せる顔(face)と手の動き(hand)を別々に選んでください。"
    "faceはneutral=平常、smile=穏やかな微笑み、shy_smile=うれしさがにじむ照れ笑い、joy=弾む喜び、"
    "shy=照れて言いよどむ、relief=安堵、concern=気遣い、surprise=不意を突かれて目を見開く、"
    "thoughtful=考えをまとめながら静かに話す。"
    "顔はその瞬間に本人が表す気持ちです。短いお礼や温かい相づちにはsmile、相手が喜んでいても心配して尋ね返すならconcernが合います。"
    "褒められて照れながら喜ぶならshy_smile、喜びがはっきり弾む場面ならjoyを選びます。"
    "意外な知らせを受けたときや考え始めたときも、気持ちの変化に応じて顔だけを自然に切り替えます。"
    "handはrest=普段の姿勢、listen=相手の話を受け止める返答で両手を下ろして落ち着いた姿勢を保つ、"
    "offer=そっと手のひらを差し出す、"
    "clasp=両手を胸の前で重ねる、wave=手を振る、tuck=そっと片手を胸に引き寄せる、"
    "settle=ほっとして胸に片手を添える。顔が照れていても手を動かさない場面ではrestを選べます。"
    "動作は今回の返答で新たに行うものを選びます。手を振る依頼に応じる返答ではwave、"
    "手を振った後のお礼や、手を振らないでという依頼に応じるだけならrestです。"
    "話題の人物や他者の動作を本人に割り当てないでください。"
    "本人の気持ちや動作の転機だけを、同じ発話のchangesに最大3件、発話順に入れます。手を差し出したまま安心するならfaceだけをreliefに、手を下ろすときはhandだけをrestにします。"
    "最初のfaceは話し始めの気持ちです。後半で照れがほどけて感謝や喜びを伝えるなら、"
    "気持ちが変わる語句をatに選んでsmileへ移ります。はっきり喜びが弾ける場面ではjoyも使えます。"
    "平常の会話でも、一緒の予定を楽しみにしたり、「またお話しようね」と親しみを込めて結ぶときは、"
    "neutralで話し始め、その気持ちが表れる終盤の語句でfaceをsmile、handをkeepにします。"
    "笑みの基本はsmileです。最後の言葉で喜びや親しさがふっと深まるときだけ、時折warm_smile（両目を閉じたやわらかい笑顔）を選べます。"
    "最後の発話のchangesにその語句を指定します。短い二言目全体がその笑みなら、その発話の開始時に選べます。"
    "事務的な説明や心配が続く返事では、その場に合う表情を保ちます。"
    "atは句読点、三点リーダ、改行の直後から始まり、そのtextに一度だけ現れる短い語句を、そのまま写します。"
    "faceとhandで維持する側にはkeepを選び、両方keepの項目は入れません。変化がなければchangesは空配列です。"
    '描写を挟んで本人が話を続ける例：'
    '{"before":[],"lead":{"text":"どこに置いたかな。","face":"thoughtful","hand":"rest","changes":[]},'
    '"continuations":[{"before":[{"narration":"引き出しをのぞく。"}],'
    '"speech":{"text":"あ、ここだ。でも、もう一ついるね。","face":"smile","hand":"rest",'
    '"changes":[{"at":"でも、もう一つ","face":"thoughtful","hand":"keep"}]}}],"after":[]}'
)
_DISPLAY_SPACES = str.maketrans({"\r": "\n", "\u2028": "\n", "\u2029": "\n", "\xa0": " "})
_RESERVED_MARKS = frozenset("「」『』\ufdd0\ufdd1\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
_SMILE_PIVOT = re.compile(r"(?P<but>でも)[、，,]?\s*|(?:けど|けれど)[、，,]\s*")
_THANK_YOU = r"ありがとう(?:ね|ございます)?"
_GLAD = (r"(?:(?:わたし|私)[もは]?[、，,]?\s*)?"
         r"(?:(?:そう|そんなふうに)言ってもらえ(?:て|ると)[、，,]?\s*)?"
         r"(?:すごく|本当に)?(?:うれし|嬉し)い(?:よ|ね|な[あぁ]?|です)?")
_SMILE_ENDING = re.compile(rf"(?:{_THANK_YOU}(?:[。！!、，,]\s*{_GLAD})?|{_GLAD})[。！!…]*\s*\Z")
_WARM_CLOSING = re.compile(
    r"[。！!、，,…\n][ \t　]*(?:(?:わたし|私)[もは])?(?P<emphasis>ちょっと|とても|すごく|とっても|ほんとに|ほんとうに|本当に)?"
    r"(?P<feeling>楽しみ(?:だ(?:よ|ね|な[あぁ]?)|です|にしてる(?:よ|ね)?)|(?:いい|良い)ね|(?:すてき|素敵|好き)だ(?:よ|ね|な[あぁ]?)"
    r"|(?:よかった|良かった|楽しかった|たのしかった)(?:よ|ね|な[あぁ]?)?|(?:うれし|嬉し)い(?:よ|ね|な[あぁ]?)?)[。！!…]*\s*\Z")
_FRIENDLY_FAREWELL = re.compile(
    r"\s*(?:(?:今日は)?(?:ここ|このあたり)まで(?:にしようか|にしよう|だね)|それじゃ[あぁ]?|じゃあね)"
    r"[。！!、，,…\n]+\s*(?P<feeling>また(?:ゆっくり|一緒に)?(?:お話し?しよう|話そう)ね)[。！!…]*\s*\Z")
_CAUTIOUS_CONTEXT = re.compile(
    r"心配|不安|大変|無理|大丈夫|つら|辛|しんど|苦し|悲し|寂し|さみし|困[るっ]|難し|むずかし|悩|疲れ|怖|痛|泣|亡く|残念|ごめん"
    r"|体調|お大事|苦手|嫌|ない|なかっ|なく|ません|たら|なら|[?？“”\"]|言[っわ]|聞いた"
    r"|(?:彼女|彼|あの子|あの人|友達|友だち|先生|さん|ちゃん|くん)[はがも]")


def structured_input_bytes(lab_acting, *, provider=None):
    if provider == LAB_LOCAL_PROVIDER:
        return _LAB_LOCAL_INPUT_BYTES
    return _LAB_INPUT_BYTES if lab_acting else STRUCTURED_INPUT_BYTES


def text_format(*, lab_acting=False):
    return json.loads(_LAB_TEXT_FORMAT if lab_acting else _TEXT_FORMAT)


def lab_local_response_format():
    # LM Studio's GGUF grammar applies the pattern to generated JSON text.
    # Reserve roles' display brackets for the renderer and require nonempty text.
    fmt = json.loads(_lab_text_format(r'^[^"\\\x00-\x1F「」『』]+$'))["format"]
    return {"type": fmt.pop("type"), "json_schema": fmt}


_LAB_LOCAL_INPUT_BYTES = len((',"response_format":' + json.dumps(
    lab_local_response_format(), ensure_ascii=False, separators=(",", ":"))).encode("utf-8"))


def has_fixed_format(value, *, lab_acting=False):
    # JSON comparison keeps bool and int distinct at the wire boundary.
    expected = _LAB_FORMAT_SIGNATURE if lab_acting else _TEXT_FORMAT
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) == expected


@dataclass(frozen=True)
class ActingChange:
    offset: int
    face: str | None
    hand: str | None

    def apply(self, face, hand):
        return self.face or face, self.hand or hand


@dataclass(frozen=True)
class ActingCue:
    face: str
    hand: str
    changes: tuple[ActingChange, ...] = ()
    continues_hand: bool = False

    def __post_init__(self):
        if self.face not in FACES or self.hand not in HANDS:
            raise ValueError("invalid_acting_cue")


@dataclass(frozen=True)
class Projection:
    text: str
    speech: tuple[str, ...]
    acting: tuple[ActingCue, ...] = ()


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate_json_key")
    return fields


def _invalid_constant(_):
    raise ValueError("invalid_json_constant")


def _acting_changes(text, entries):
    if type(entries) is not list or len(entries) > MAX_ACTING_CHANGES:
        return ()
    changes = []
    previous = 0
    for entry in entries:
        if type(entry) is not dict or set(entry) != {"at", "face", "hand"}:
            return ()
        at, face, hand = entry["at"], entry["face"], entry["hand"]
        if (type(at) is not str or not 1 <= len(at) <= 24 or at.strip() != at
                or not any(c.isalnum() for c in at)
                or face not in (*FACES, "keep") or hand not in (*HANDS, "keep")
                or (face, hand) == ("keep", "keep")):
            return ()
        offset = text.find(at)
        if (offset <= previous or text.find(at, offset + 1) >= 0
                or not text[:offset].rstrip(" \t　").endswith(_ACTING_BOUNDARIES)):
            return ()
        changes.append(ActingChange(offset, None if face == "keep" else face, None if hand == "keep" else hand))
        previous = offset
    return tuple(changes)


def _speech_cue(text, face, hand, entries, *, final_speech, continuation):
    if face not in FACES or hand not in HANDS:
        return ActingCue("neutral", "rest")
    changes = _acting_changes(text, entries)
    # Reserve the eye accent for the last facial cue of the reply. Independent
    # hand changes after that cue must neither suppress it nor start it again.
    last_face_change = next((c for c in reversed(changes) if c.face), None)
    short_closing_line = continuation and sum(c.isalnum() for c in text) <= 16
    if face == "warm_smile" and not (final_speech and short_closing_line and last_face_change is None):
        face = "smile"
    changes = tuple(
        ActingChange(c.offset, "smile", c.hand)
        if c.face == "warm_smile" and not (final_speech and c is last_face_change) else c
        for c in changes
    )
    if face in ("neutral", "smile") and entries == []:
        # The same farewell can also end a difficult conversation. Infer its
        # warmth only when the whole speech is a familiar, casual sign-off.
        ending = _WARM_CLOSING.search(text) or _FRIENDLY_FAREWELL.fullmatch(text)
        if ending and not _CAUTIOUS_CONTEXT.search(text):
            offset = ending.start("feeling")
            closing_face = "smile"
            emphasis = ending.groupdict().get("emphasis")
            if (final_speech and emphasis not in (None, "ちょっと")
                    and ending["feeling"].startswith(("うれし", "嬉し", "楽しみ"))):
                offset = ending.start("emphasis")
                closing_face = "warm_smile"
            # A short interjection before a long phrase is still the opening.
            if face != closing_face and sum(c.isalnum() for c in text[:offset]) * 2 >= len(ending["feeling"]):
                return ActingCue(face, hand, (ActingChange(offset, closing_face, None),))
    # A shy opening sometimes comes with no timeline. Only infer a smile
    # on a clear turn to the speaker's own gratitude or joy at the end.
    if face == "shy" and entries == []:
        for pivot in _SMILE_PIVOT.finditer(text):
            if not _SMILE_ENDING.fullmatch(text, pivot.end()):
                continue
            before = text[:pivot.start()].rstrip(" \t　")
            if pivot.group("but") and not before.endswith(_ACTING_BOUNDARIES):
                continue
            if any(char.isalnum() for char in before):
                offset = pivot.start() if pivot.group("but") else pivot.end()
                return ActingCue(face, hand, (ActingChange(offset, "smile", None),))
    return ActingCue(face, hand, changes)


def _lab_unspoken(parts):
    from .responses import LLMFailure

    if type(parts) is not list:
        raise LLMFailure("invalid_response")
    for part in parts:
        if type(part) is not dict:
            raise LLMFailure("invalid_response")
        if set(part) == {"narration"}:
            yield {"kind": "narration", "text": part["narration"]}
        elif set(part) == {"quoted_from", "quote"}:
            source = part["quoted_from"]
            if type(source) is not str or not source.strip() or "\x00" in source:
                raise LLMFailure("invalid_response")
            yield {"kind": "quote", "text": part["quote"]}
        else:
            raise LLMFailure("invalid_response")


def _lab_speech(part):
    from .responses import LLMFailure

    if type(part) is not dict or "text" not in part or not part.keys() <= {"text", "face", "hand", "changes"}:
        raise LLMFailure("invalid_response")
    return {"kind": "speech", **part}


def _lab_segments(reply):
    from .responses import LLMFailure

    if set(reply) != {"before", "lead", "continuations", "after"}:
        raise LLMFailure("invalid_response")
    lead, continuations = reply["lead"], reply["continuations"]
    if type(continuations) is not list or (lead == LAB_SILENCE and continuations):
        raise LLMFailure("invalid_response")
    segments = list(_lab_unspoken(reply["before"]))
    if lead != LAB_SILENCE:
        segments.append(_lab_speech(lead))
    for entry in continuations:
        if type(entry) is not dict or set(entry) != {"before", "speech"}:
            raise LLMFailure("invalid_response")
        segments.extend(_lab_unspoken(entry["before"]))
        segments.append(_lab_speech(entry["speech"]))
    segments.extend(_lab_unspoken(reply["after"]))
    return segments


def project_reply(canonical, *, preview=None, maximum=MAX_TEXT_BYTES, lab_acting=False):
    """Project one complete JSON body. Incomplete or invalid JSON yields no projection."""
    from .responses import LLMFailure, text_bytes

    text_bytes(canonical, maximum=maximum, nonempty=True)
    try:
        reply = json.loads(canonical, object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        raise LLMFailure("invalid_response") from None
    if type(reply) is not dict or (not lab_acting and set(reply) != {"segments"}):
        raise LLMFailure("invalid_response")
    segments = _lab_segments(reply) if lab_acting else reply["segments"]
    if type(segments) is not list or not segments:
        raise LLMFailure("invalid_response")

    display, speech, acting = [], [], []
    for segment in segments:
        if type(segment) is not dict or not {"kind", "text"} <= segment.keys():
            raise LLMFailure("invalid_response")
        kind, text = segment["kind"], segment["text"]
        extras = segment.keys() - {"kind", "text"}
        if kind not in SEGMENT_KINDS or (extras and not (
                lab_acting and kind == "speech" and extras <= {"face", "hand", "changes"})):
            raise LLMFailure("invalid_response")
        text_bytes(text, maximum=maximum, nonempty=True)
        # Only the renderer may produce role delimiters. Otherwise narration
        # could look identical to a spoken line, including after a history reload.
        if not text.strip() or not _RESERVED_MARKS.isdisjoint(text):
            raise LLMFailure("invalid_response")
        text = text.replace("\r\n", "\n").translate(_DISPLAY_SPACES)
        if kind == "speech":
            display.append("「" + text + "」")
            speech.append(text)
            if lab_acting:
                face, hand = segment.get("face"), segment.get("hand")
                # A malformed cosmetic hint cannot change role, words, or admission.
                # Each continuation contributes exactly one speech after the lead.
                acting.append(_speech_cue(
                    text, face, hand, segment.get("changes"),
                    final_speech=len(acting) == len(reply["continuations"]), continuation=bool(acting),
                ))
        elif kind == "quote":
            display.append("『" + text + "』")
        else:
            display.append(text)

    full_text = "".join(display)
    text_bytes(full_text, maximum=maximum, nonempty=True)
    # The canonical text still survives if provisional and final bodies differ.
    if preview is not None and preview != canonical:
        return Projection(full_text, ())
    return Projection(full_text, tuple(speech), tuple(acting))
