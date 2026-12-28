"""Size-limited JSON storage for optional local archive records."""
import gzip
import json
import zlib


def _check_limit(limit: int) -> None:
    if type(limit) is not int or limit < 1:
        raise ValueError("Expected a positive byte limit")


def _constant(value: str):
    raise ValueError(f"Unexpected JSON constant: {value}")


def _unique_keys(pairs: list[tuple]) -> dict:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return data


def pack_record(data: dict, limit: int) -> bytes:
    _check_limit(limit)
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    try:
        raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    except (TypeError, RecursionError) as exc:
        raise ValueError("Record is not serializable") from exc
    if len(raw) > limit:
        raise ValueError("JSON exceeds the byte limit")
    return gzip.compress(raw, compresslevel=6, mtime=0)


def unpack_record(blob: bytes, limit: int) -> dict:
    _check_limit(limit)
    # One bounded inflate avoids copying a large unconsumed tail on each chunk.
    decoder = zlib.decompressobj(zlib.MAX_WBITS | 16)
    try:
        raw = decoder.decompress(blob, limit + 1)
    except zlib.error as exc:
        raise ValueError("Invalid gzip data") from exc
    if len(raw) > limit or not decoder.eof or decoder.unused_data:
        raise ValueError("Oversized, truncated or trailing gzip data")
    data = json.loads(raw.decode("utf-8"), parse_constant=_constant, object_pairs_hook=_unique_keys)
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    return data
