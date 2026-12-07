"""Firmware load defenses. No hardware and no network."""

from __future__ import annotations

import struct
import unittest

from fastapi import HTTPException

from cloudhil.firmware import FLASH_KEY1, FLASH_KEY2, OPTKEY1, OPTKEY2, assert_safe_image


def _bin(payload: bytes) -> bytes:
    return payload


class DefenseTests(unittest.TestCase):
    def test_small_f4_bin_is_allowed(self):
        assert_safe_image("nucleo-f4", "fw.bin", b"\x00" * 16)

    def test_option_keys_rejected(self):
        blob = b"\x00" * 8 + OPTKEY1 + b"\x11" + OPTKEY2
        with self.assertRaises(HTTPException) as caught:
            assert_safe_image("nucleo-f4", "fw.bin", blob)
        self.assertEqual(caught.exception.status_code, 400)

    def test_flash_keys_rejected(self):
        blob = FLASH_KEY1 + b"\x00" * 4 + FLASH_KEY2
        with self.assertRaises(HTTPException) as caught:
            assert_safe_image("disco-h7", "fw.bin", blob)
        self.assertEqual(caught.exception.status_code, 400)

    def test_bin_past_flash_rejected(self):
        with self.assertRaises(HTTPException) as caught:
            assert_safe_image("nucleo-f4", "fw.bin", b"\x00" * (0x200000 + 1))
        self.assertEqual(caught.exception.status_code, 400)

    def test_n6_and_lpc_reject_raw_bin(self):
        for board in ("nucleo-n6", "lpc55569-evk"):
            with self.assertRaises(HTTPException):
                assert_safe_image(board, "fw.bin", b"\x00" * 16)

    def test_hex_option_window_rejected(self):
        def rec(addr_hi: int, addr: int, kind: int, payload: bytes) -> bytes:
            raw = bytes([len(payload), (addr >> 8) & 0xFF, addr & 0xFF, kind]) + payload
            raw += bytes([(-sum(raw)) & 0xFF])
            return b":" + raw.hex().upper().encode()

        blob = rec(0, 0, 0x04, struct.pack(">H", 0x1FF0)) + b"\n" + rec(0, 0, 0x00, b"\x00") + b"\n"
        with self.assertRaises(HTTPException) as caught:
            assert_safe_image("nucleo-f4", "bad.hex", blob)
        self.assertEqual(caught.exception.status_code, 400)


if __name__ == "__main__":
    unittest.main()
