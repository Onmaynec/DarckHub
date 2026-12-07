"""Проверка размера распакованного pack до запуска receive-pack."""
import hashlib
import struct
import zlib

MAX_OBJECT = 16 * 1024 * 1024
MAX_EXPANDED = 64 * 1024 * 1024
MAX_OBJECTS = 10000


class PackLimit(ValueError):
    pass


def inspect_pack(pack):
    if not pack:
        return
    if len(pack) < 32 or pack[:4] != b'PACK':
        raise ValueError('Invalid Git pack header.')
    version, count = struct.unpack_from('>II', pack, 4)
    if version not in (2, 3):
        raise ValueError('Unsupported Git pack version.')
    if count > MAX_OBJECTS:
        raise PackLimit('Too many pack objects.')
    end = len(pack)-20
    if hashlib.sha1(pack[:end], usedforsecurity=False).digest() != pack[end:]:
        raise ValueError('Invalid Git pack checksum.')
    pos = 12
    expanded = 0

    def byte():
        nonlocal pos
        if pos >= end:
            raise ValueError('Truncated Git pack.')
        result = pack[pos]
        pos += 1
        return result

    for _ in range(count):
        start = pos
        first = byte()
        kind, size, shift = (first >> 4) & 7, first & 15, 4
        value = first
        while value & 128:
            if shift > 63:
                raise ValueError('Invalid pack object size.')
            value = byte()
            size |= (value & 127) << shift
            shift += 7
        if kind not in (1, 2, 3, 4, 6, 7):
            raise ValueError('Invalid pack object type.')
        if size > MAX_OBJECT:
            raise PackLimit('Pack object exceeds 16 MiB.')
        if kind == 6:
            value = byte()
            distance = value & 127
            while value & 128:
                if distance > end:
                    raise ValueError('Invalid delta offset.')
                value = byte()
                distance = ((distance+1) << 7) | (value & 127)
            if not 0 < distance <= start-12:
                raise ValueError('Invalid delta offset.')
        elif kind == 7:
            if pos+20 > end:
                raise ValueError('Truncated delta base.')
            pos += 20
        decoder = zlib.decompressobj()
        infl = 0
        prefix = b''
        try:
            while not decoder.eof:
                if pos >= end:
                    raise ValueError('Truncated pack object.')
                chunk = pack[pos:min(pos+65536,end)]
                out = decoder.decompress(chunk, min(65536,size-infl+1))
                infl += len(out)
                if infl > size:
                    raise ValueError('Incorrect pack object size.')
                if kind in (6,7) and len(prefix)<20:
                    prefix += out[:20-len(prefix)]
                used = len(chunk)-len(decoder.unused_data if decoder.eof else decoder.unconsumed_tail)
                if not used and not out:
                    raise ValueError('Invalid pack stream.')
                pos += used
        except zlib.error as exc:
            raise ValueError('Invalid pack compression.') from exc
        if infl != size:
            raise ValueError('Incorrect pack object size.')
        expanded += size
        if kind in (6,7):
            index = 0
            for _ in range(2):
                size = shift = 0
                while True:
                    if index >= len(prefix) or shift > 63:
                        raise ValueError('Invalid delta header.')
                    value = prefix[index]
                    index += 1
                    size |= (value & 127) << shift
                    if not value & 128:
                        break
                    shift += 7
                if size > MAX_OBJECT:
                    raise PackLimit('Delta object exceeds 16 MiB.')
            expanded += size
        if expanded > MAX_EXPANDED:
            raise PackLimit('Expanded pack exceeds 64 MiB.')
    if pos != end:
        raise ValueError('Unexpected pack data.')
