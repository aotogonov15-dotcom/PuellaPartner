"""Personal Local's narrow Irodori JSONL settings boundary (no runtime imports).

local_worker._SETTINGS_TYPES/_effective_reference_preprocessing and
ReferencePreprocessing: max_ref_seconds <= 0 and None both mean no limit.
Keep application snapshots untouched; normalize both wire representations.
"""
from collections.abc import Mapping
import math

_INTS = frozenset({'num_steps', 'seed', 'num_candidates'})
_STRINGS = frozenset({'t_schedule_mode', 'cfg_guidance_mode', 'decode_mode'})
_NUMBERS = frozenset({'sway_coeff', 'cfg_scale_text', 'cfg_scale_speaker',
                      'duration_scale', 'ref_normalize_db', 'max_ref_seconds'})
_PREPROCESSING = frozenset({'ref_normalize_db', 'ref_ensure_max', 'max_ref_seconds'})
_ALLOWED = _INTS | _STRINGS | _NUMBERS | {'ref_ensure_max'}


def normalize_settings(value):
    """Return a copy or a body-free ValueError; never clamp ordinary values.

    Only source-confirmed, runtime-independent value constraints are checked.
    Model-dependent CFG compatibility/scheduler support remains unproven.
    """
    if value is None:
        value = {}
    if not isinstance(value, Mapping) or set(value) - _ALLOWED:
        raise ValueError('Irodori settings refused')
    result = dict(value)
    for key, item in result.items():
        if key in _INTS:
            valid = isinstance(item, int) and not isinstance(item, bool)
        elif key in _STRINGS:
            valid = isinstance(item, str)
        elif key == 'ref_ensure_max':
            valid = isinstance(item, bool)
        elif item is None and key in {'max_ref_seconds', 'ref_normalize_db'}:
            valid = True
        else:
            try:
                valid = isinstance(item, (int, float)) and not isinstance(item, bool) and math.isfinite(float(item))
            except OverflowError:
                valid = False
        if not valid:
            raise ValueError('Irodori setting type or value refused')
    if 'max_ref_seconds' in result and result['max_ref_seconds'] is None:
        result['max_ref_seconds'] = 0.0
    if result.get('duration_scale', 1) <= 0 or result.get('num_candidates', 1) <= 0:
        raise ValueError('Irodori positive setting required')
    for key, choices in (('decode_mode', {'sequential', 'batch'}),
                         ('cfg_guidance_mode', {'independent', 'joint', 'alternating'})):
        if key in result and result[key].strip().lower() not in choices:
            raise ValueError('Irodori mode refused')
    return result


def normalize_payload(payload):
    """Prepare contains reference only; generate also has full settings."""
    result = dict(payload)
    if result['type'] == 'generate':
        result['settings'] = normalize_settings(result['settings'])
    if 'reference' in result:
        reference = dict(result['reference'])
        raw = reference.get('preprocessing', {})
        if not isinstance(raw, Mapping) or set(raw) - _PREPROCESSING:
            raise ValueError('Irodori preprocessing refused')
        reference['preprocessing'] = normalize_settings(raw)
        result['reference'] = reference
        if result['type'] == 'generate':
            for key in reference['preprocessing'].keys() & result['settings'].keys():
                if reference['preprocessing'][key] != result['settings'][key]:
                    raise ValueError('Irodori preprocessing conflict')
    return result
