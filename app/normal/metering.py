"""Body-free provider usage and reference-price estimates for normal chat.

No keys, network, request/assistant text, billing authority or retry policy.
The caller serializes ledger I/O on its GUI/storage owner thread; only the
collector is shared with a generation worker.
"""
from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal, localcontext
import json
import os
from pathlib import Path
import re
from threading import Lock
from time import time_ns
from uuid import uuid4

MAX_COUNT = 2**53 - 1
SCHEMA = "puella-normal-usage-v1"
_GENERATION = re.compile(r"[0-9a-f]{32}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_OUTCOMES = {"SUCCEEDED", "FAILED", "CANCELLED", "INTERRUPTED", "REJECTED", "UNKNOWN"}


def _model(value):
    return (type(value) is str and _MODEL.fullmatch(value) is not None
            and not value.lower().startswith("sk-"))


def _count(value):
    return type(value) is int and 0 <= value <= MAX_COUNT


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int
    output_tokens: int
    total_tokens: int
    cached_input_tokens: int = 0
    reasoning_output_tokens: int = 0

    def __post_init__(self):
        values = (self.input_tokens, self.output_tokens, self.total_tokens,
                  self.cached_input_tokens, self.reasoning_output_tokens)
        if (not all(_count(v) for v in values)
                or self.total_tokens != self.input_tokens + self.output_tokens
                or self.cached_input_tokens > self.input_tokens
                or self.reasoning_output_tokens > self.output_tokens):
            raise ValueError("usage_invalid")

    @classmethod
    def from_api(cls, value):
        if type(value) is not dict:
            return None
        try:
            incoming = value.get("input_tokens_details")
            outgoing = value.get("output_tokens_details")
            if incoming is not None and type(incoming) is not dict:
                return None
            if outgoing is not None and type(outgoing) is not dict:
                return None
            return cls(value["input_tokens"], value["output_tokens"], value["total_tokens"],
                       0 if incoming is None else incoming.get("cached_tokens", 0),
                       0 if outgoing is None else outgoing.get("reasoning_tokens", 0))
        except (KeyError, ValueError, TypeError):
            return None

    def to_record(self):
        return asdict(self)


@dataclass(frozen=True)
class PriceReference:
    model: str
    input_usd_per_million: Decimal
    output_usd_per_million: Decimal
    cached_input_usd_per_million: Decimal | None
    checked_on: date

    def __post_init__(self):
        self.validate()

    def validate(self):
        if not _model(self.model) or type(self.checked_on) is not date:
            raise ValueError("price_invalid")
        rates = [self.input_usd_per_million, self.output_usd_per_million]
        if self.cached_input_usd_per_million is not None:
            rates.append(self.cached_input_usd_per_million)
        for rate in rates:
            if (type(rate) is not Decimal or not rate.is_finite()
                    or rate < 0 or rate > 1000000 or len(str(rate)) > 48
                    or not -18 <= rate.as_tuple().exponent <= 6):
                raise ValueError("price_invalid")
        if (self.cached_input_usd_per_million is not None
                and self.cached_input_usd_per_million > self.input_usd_per_million):
            raise ValueError("price_invalid")

    def cost(self, usage):
        self.validate()
        if type(usage) is not TokenUsage:
            raise ValueError("usage_invalid")
        cached_rate = self.cached_input_usd_per_million
        if cached_rate is None:
            cached_rate = self.input_usd_per_million
        with localcontext() as context:
            context.prec = 80
            return ((usage.input_tokens - usage.cached_input_tokens) * self.input_usd_per_million
                    + usage.cached_input_tokens * cached_rate
                    + usage.output_tokens * self.output_usd_per_million) / Decimal(1000000)

    def to_record(self):
        return {"model": self.model, "input_usd_per_million": str(self.input_usd_per_million),
                "output_usd_per_million": str(self.output_usd_per_million),
                "cached_input_usd_per_million": None if self.cached_input_usd_per_million is None
                else str(self.cached_input_usd_per_million),
                "checked_on": self.checked_on.isoformat()}

    @classmethod
    def from_record(cls, value):
        fields = {"model", "input_usd_per_million", "output_usd_per_million",
                  "cached_input_usd_per_million", "checked_on"}
        if type(value) is not dict or set(value) != fields:
            raise ValueError("price_invalid")
        strings = (value["input_usd_per_million"], value["output_usd_per_million"], value["checked_on"])
        if not all(type(v) is str for v in strings):
            raise ValueError("price_invalid")
        cached = value["cached_input_usd_per_million"]
        if cached is not None and type(cached) is not str:
            raise ValueError("price_invalid")
        try:
            return cls(value["model"], Decimal(strings[0]), Decimal(strings[1]),
                       None if cached is None else Decimal(cached), date.fromisoformat(strings[2]))
        except Exception:
            raise ValueError("price_invalid") from None


class UsageCollector:
    """Observe metadata without changing the reply decoder's acceptance."""
    def __init__(self):
        self._lock = Lock()
        self._response_id = None
        self._sequence = -1
        self._terminal = False
        self._usage = None
        self._issue = "usage_not_received"

    def observe(self, event):
        if type(event) is not dict:
            return
        with self._lock:
            if self._terminal:
                return
            sequence, kind = event.get("sequence_number"), event.get("type")
            if not _count(sequence) or sequence <= self._sequence:
                self._issue = "usage_event_out_of_order"
                return
            if kind == "response.created":
                response = event.get("response")
                identity = response.get("id") if type(response) is dict else None
                if (type(identity) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", identity)
                        or identity.lower().startswith("sk-")
                        or self._response_id is not None):
                    self._issue = "usage_response_mismatch"
                    return
                self._response_id = identity
                self._sequence = sequence
                return
            if kind not in ("response.completed", "response.failed", "response.incomplete"):
                self._sequence = sequence
                return
            response = event.get("response")
            if (self._response_id is None or type(response) is not dict
                    or response.get("id") != self._response_id):
                self._issue = "usage_response_mismatch"
                return
            self._sequence = sequence
            self._terminal = True
            self._usage = TokenUsage.from_api(response.get("usage"))
            self._issue = ("reported" if self._usage is not None else
                           "usage_unavailable" if response.get("usage") is None else "usage_invalid")

    def snapshot(self):
        with self._lock:
            return self._usage

    def issue(self):
        with self._lock:
            return self._issue


class UsageLedger:
    """One metadata receipt per generation. It grants no spend or resend rights."""
    def __init__(self, directory):
        self.directory = Path(os.path.abspath(directory))
        self._records = {}
        self._raw = {}
        self._finished = set()
        self._blocked = set()
        self._warnings = []
        self._unreadable = 0
        self._writable = True
        try:
            if self.directory.exists():
                self._directory_safe()
            else:
                self.directory.mkdir(parents=False, exist_ok=False)
                self._directory_safe()
            self._load()
        except Exception:
            self._writable = False
            self._warn("usage_storage_unavailable")

    def _warn(self, code):
        if code not in self._warnings:
            self._warnings.append(code)

    @property
    def warnings(self):
        return tuple(self._warnings)

    @property
    def records(self):
        return tuple(deepcopy(record) for record in sorted(
            self._records.values(), key=lambda record: (record["started_at_us"], record["generation"])))

    @property
    def unconfirmed_generations(self):
        return frozenset(g for g in self._records if g in self._blocked or g not in self._raw)

    def _directory_safe(self):
        if self.directory.resolve() != self.directory or not self.directory.is_dir():
            raise ValueError("usage_storage_unavailable")
        for path in (self.directory, *self.directory.parents):
            info = path.lstat()
            if path.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
                raise ValueError("usage_storage_unavailable")

    def _file_bytes(self, path):
        info = path.lstat()
        if (not path.is_file() or path.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400
                or info.st_nlink != 1 or info.st_size > 32768):
            raise ValueError("usage_receipt_invalid")
        return path.read_bytes()

    @staticmethod
    def _bytes(record):
        return (json.dumps(record, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
                           allow_nan=False) + "\n").encode("utf-8")

    @staticmethod
    def _parse(raw, generation):
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("usage_receipt_invalid")
                result[key] = value
            return result
        record = json.loads(raw, object_pairs_hook=unique)
        fields = {"schema", "generation", "model", "source", "started_at_us", "state", "outcome", "usage", "price",
                  "estimated_usd", "billing_confirmed"}
        if (type(record) is not dict or set(record) != fields or record["schema"] != SCHEMA
                or record["generation"] != generation or not _model(record["model"])
                or type(record["source"]) is not str or record["source"] not in ("provider", "synthetic")
                or not _count(record["started_at_us"]) or record["started_at_us"] == 0
                or record["billing_confirmed"] is not False):
            raise ValueError("usage_receipt_invalid")
        price = None if record["price"] is None else PriceReference.from_record(record["price"])
        if price is not None and price.model != record["model"]:
            raise ValueError("usage_receipt_invalid")
        state = record["state"]
        if state == "pending":
            if record["outcome"] != "PENDING" or record["usage"] is not None or record["estimated_usd"] is not None:
                raise ValueError("usage_receipt_invalid")
        elif state in ("unknown", "reported"):
            if record["outcome"] not in _OUTCOMES:
                raise ValueError("usage_receipt_invalid")
            if state == "unknown":
                if record["usage"] is not None or record["estimated_usd"] is not None:
                    raise ValueError("usage_receipt_invalid")
            else:
                usage = record["usage"]
                if type(usage) is not dict or set(usage) != set(TokenUsage.__dataclass_fields__):
                    raise ValueError("usage_receipt_invalid")
                usage = TokenUsage(**usage)
                expected = None if price is None else str(price.cost(usage))
                if record["estimated_usd"] != expected:
                    raise ValueError("usage_receipt_invalid")
        else:
            raise ValueError("usage_receipt_invalid")
        return record

    def _load(self):
        # glob may silently turn a denied directory listing into an empty ledger.
        for path in self.directory.iterdir():
            if not path.match("*.json"):
                continue
            generation = path.stem
            if _GENERATION.fullmatch(generation) is None:
                self._unreadable += 1
                self._warn("usage_receipt_invalid")
                continue
            try:
                raw = self._file_bytes(path)
                record = self._parse(raw, generation)
            except Exception:
                self._unreadable += 1
                self._blocked.add(generation)
                self._warn("usage_receipt_invalid")
                continue
            self._raw[generation] = raw
            if record["state"] == "pending":
                record["state"], record["outcome"] = "unknown", "INTERRUPTED"
                self._warn("usage_interrupted")
            self._records[generation] = record
            # A restarted process never attaches a worker to an old request.
            self._finished.add(generation)

    def _publish(self, generation, *, initial):
        if not self._writable or generation in self._blocked:
            self._warn("usage_storage_unavailable")
            return
        path = self.directory / (generation + ".json")
        temporary = None
        try:
            self._directory_safe()
            raw = self._bytes(self._records[generation])
            if initial:
                with path.open("xb") as output:
                    output.write(raw)
                    output.flush()
                    os.fsync(output.fileno())
            else:
                if self._file_bytes(path) != self._raw[generation]:
                    raise ValueError("usage_receipt_changed")
                temporary = self.directory / (".usage-" + uuid4().hex + ".tmp")
                with temporary.open("xb") as output:
                    output.write(raw)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temporary, path)
                temporary = None
            if self._file_bytes(path) != raw:
                raise ValueError("usage_receipt_unconfirmed")
            self._raw[generation] = raw
        except Exception:
            # Do not retry an uncertain publication or overwrite a foreign file.
            self._blocked.add(generation)
            self._warn("usage_receipt_unconfirmed")
        finally:
            if temporary is not None:
                try:
                    temporary.unlink()
                except OSError:
                    self._warn("usage_temporary_retained")

    def begin(self, generation, model, price=None, *, source="provider"):
        if (type(generation) is not str or _GENERATION.fullmatch(generation) is None
                or not _model(model) or type(source) is not str or source not in ("provider", "synthetic")):
            self._warn("usage_identity_invalid")
            return False
        if generation in self._records or generation in self._blocked:
            self._warn("usage_generation_duplicate")
            return False
        if price is not None and (type(price) is not PriceReference or price.model != model):
            price = None
            self._warn("price_model_mismatch")
        self._records[generation] = {"schema": SCHEMA, "generation": generation, "model": model,
            "source": source, "started_at_us": time_ns() // 1000, "state": "pending", "outcome": "PENDING", "usage": None,
            "price": None if price is None else price.to_record(),
            "estimated_usd": None, "billing_confirmed": False}
        self._publish(generation, initial=True)
        return True

    def finish(self, generation, usage, *, outcome):
        if type(generation) is not str or _GENERATION.fullmatch(generation) is None:
            self._warn("usage_identity_invalid")
            return False
        if generation not in self._records:
            self._warn("usage_generation_unknown")
            return False
        if type(usage) is not TokenUsage:
            usage = None
        if type(outcome) is not str or outcome not in _OUTCOMES:
            outcome = "UNKNOWN"
        record = deepcopy(self._records[generation])
        record.update(state="reported" if usage is not None else "unknown", outcome=outcome,
                      usage=None if usage is None else usage.to_record())
        price = None if record["price"] is None else PriceReference.from_record(record["price"])
        record["estimated_usd"] = None if price is None or usage is None else str(price.cost(usage))
        if generation in self._finished:
            if record != self._records[generation]:
                self._warn("usage_generation_duplicate")
                return False
            return True
        self._records[generation] = record
        self._finished.add(generation)
        self._publish(generation, initial=False)
        return True

    def summary(self, *, saved_only=False):
        unconfirmed = self.unconfirmed_generations if saved_only else frozenset()
        records = tuple(r for g, r in self._records.items() if g not in unconfirmed)
        with localcontext() as context:
            context.prec = 100
            known = sum((Decimal(r["estimated_usd"]) for r in records
                         if r["estimated_usd"] is not None), Decimal(0))
        by_source, usage_by_source = {}, {}
        for source in ("provider", "synthetic"):
            source_records = [r for r in records if r["source"] == source]
            reported = [r["usage"] for r in source_records if r["usage"] is not None]
            with localcontext() as context:
                context.prec = 100
                by_source[source] = sum((Decimal(r["estimated_usd"]) for r in source_records
                    if r["estimated_usd"] is not None), Decimal(0))
            usage_by_source[source] = {
                "reported_count": len(reported),
                "input_tokens": sum(u["input_tokens"] for u in reported),
                "output_tokens": sum(u["output_tokens"] for u in reported),
                "estimated_count": sum(r["estimated_usd"] is not None for r in source_records),
                "unreported_count": sum(r["usage"] is None and r["state"] != "pending" for r in source_records),
                "unpriced_count": sum(r["usage"] is not None and r["estimated_usd"] is None for r in source_records),
            }
        return {"known_estimated_usd": str(known),
                "provider_known_estimated_usd": str(by_source["provider"]),
                "synthetic_known_estimated_usd": str(by_source["synthetic"]),
                "unknown_cost_count": self._unreadable + sum(r["estimated_usd"] is None for r in records),
                "ledger_unavailable": not self._writable,
                "reported_usage_count": sum(r["usage"] is not None for r in records),
                "pending_count": sum(r["state"] == "pending" for r in records),
                "total_request_count": len(records), "unreadable_receipt_count": self._unreadable,
                "persistence_warning": bool(self._warnings), "cost_is_invoice": False,
                "usage_by_source": usage_by_source}
