"""Bounded, single-member gzip records used for local display assets."""
import copy
import gzip
import json
import unittest

from backend.record_codec import pack_record, unpack_record


def canon(d):
    return json.dumps(d, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode()


def gz(raw):
    return gzip.compress(raw, mtime=0)


class RecordCodecTest(unittest.TestCase):
    def test_roundtrip_boundary_mtime_immutability(self):
        for data in ({}, {"a": 1, "b": [True, None, 2.5]},
                     {"名": "树", "emoji": "🌳", "nested": {"z": "é"}}, {"a": "AB" * 65536}):
            before, raw = copy.deepcopy(data), canon(data)
            blob = pack_record(data, len(raw))
            self.assertEqual(data, before)
            self.assertEqual(unpack_record(blob, len(raw)), data)
            self.assertEqual(blob[4:8], b"\0" * 4)
            self.assertEqual(blob, pack_record(data, len(raw)))
            for limit in (len(raw) - 1, 0, -1):
                self.assertRaises(ValueError, pack_record, data, limit)
                self.assertRaises(ValueError, unpack_record, blob, limit)

    def test_byte_limit_bad_limits_roots(self):
        data = {"名": "😀"}
        raw = canon(data)
        self.assertLess(len(raw.decode()), len(raw))
        self.assertRaises(ValueError, pack_record, data, len(raw.decode()))
        blob = pack_record(data, len(raw))
        self.assertRaises(ValueError, unpack_record, blob, len(raw.decode()))
        good = pack_record({"a": 1}, 7)
        for limit in (0, -2, True, 1.5, "8", None):
            self.assertRaises(ValueError, pack_record, {"a": 1}, limit)
            self.assertRaises(ValueError, unpack_record, good, limit)
        for data in ([], "x", None, {"a": object()}, {"a": float("nan")}):
            self.assertRaises(ValueError, pack_record, data, 100)
        for raw in (b"[]", b'"x"', b"null", b"3"):
            self.assertRaises(ValueError, unpack_record, gz(raw), 100)

    def test_bad_json_gzip_concat_and_cap(self):
        good = pack_record({"a": 1}, 100)
        bomb = gz(b" " * (2 << 20))
        self.assertLess(len(bomb), 4096)
        bad = [b"", b"not gzip", good[:8], good[:-1], good[:-4],
               good[:-8] + bytes([good[-8] ^ 1]) + good[-7:],
               good[:2] + bytes([good[2] ^ 1]) + good[3:],
               good + pack_record({"b": 2}, 100), good + gz(b" "),
               good + b"junk", bomb]
        for blob in bad:
            self.assertRaises(ValueError, unpack_record, blob, 100)
        for cut in range(len(good)):
            self.assertRaises(ValueError, unpack_record, good[:cut], 100)
        for raw in (b"{", b'{"a":1,}', b"no json", b'{"a":"\xff"}',
                    b'{"a":NaN}', b'{"a":Infinity}', b'{"a":1,"a":2}'):
            self.assertRaises(ValueError, unpack_record, gz(raw), 100)
