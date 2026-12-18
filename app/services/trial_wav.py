"""Bounded RIFF/WAVE structure inspection; no decoder, playback or sample read."""
import struct


def inspect_wave(read_at, size, *, include_data_offset=False):
    if type(size) is not int or not 44 <= size <= 64*1024*1024:
        raise ValueError('bounded WAV required')
    header = read_at(0, 12)
    if header[:4] != b'RIFF' or header[8:] != b'WAVE' or struct.unpack('<I', header[4:8])[0]+8 != size:
        raise ValueError('RIFF length refused')
    offset, fmt, data = 12, None, None
    for _ in range(128):
        if offset == size:break
        if offset+8 > size:raise ValueError('incomplete WAV chunk')
        tag, length = struct.unpack('<4sI', read_at(offset, 8))
        start, end = offset+8, offset+8+length
        if end+(length & 1) > size:raise ValueError('WAV chunk length refused')
        if tag == b'fmt ':
            if fmt is not None or not 16 <= length <= 40:raise ValueError('WAV fmt refused')
            kind, channels, rate, byte_rate, align, bits = struct.unpack('<HHIIHH', read_at(start, 16))
            if (kind not in (1,3) or channels not in (1,2) or not 8000 <= rate <= 192000
                    or bits not in ((8,16,24,32) if kind == 1 else (32,64))
                    or align != channels*(bits//8) or byte_rate != rate*align):
                raise ValueError('WAV encoding refused')
            fmt = dict(encoding='PCM' if kind == 1 else 'FLOAT', channels=channels,
                       sample_rate=rate, bits=bits, block_align=align)
        elif tag == b'data':
            if data is not None or length == 0:raise ValueError('nonempty single WAV data required')
            data = (start, length)
        offset = end+(length & 1)
    if offset != size or fmt is None or data is None or data[1] % fmt['block_align']:
        raise ValueError('incomplete WAV frames')
    data_offset, data_bytes = data
    result = dict(fmt, frames=data_bytes//fmt['block_align'], file_bytes=size)
    if include_data_offset:
        result['data_offset'] = data_offset
    return result
