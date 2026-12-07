"""Conformance tests for framing.py and protocol.py (ai_prompts.md 3.3)."""
from __future__ import annotations

import json
import unittest

from framing import MAX_FRAME_BYTES, FrameReader, FrameTooLarge, encode_frame
from protocol import (ProtocolError, build_connect, build_disconnect,
                      build_error, build_game_over, build_game_start,
                      build_lobby_wait, build_move, build_state_resume,
                      build_state_update, is_valid_alias, parse_frame,
                      validate_envelope, validate_payload,
                      validate_server_message)
from tests import blueprint


def rebuild(msg: dict) -> dict:
    """Build the same message again with the protocol.py builder."""
    p, ts = msg.get("payload", {}), msg["timestamp"]
    msg_type = msg["msg_type"]
    if msg_type == "CONNECT":
        return build_connect(msg["player_id"], p.get("session_token"), ts=ts)
    if msg_type == "LOBBY_WAIT":
        return build_lobby_wait(p["message"], ts=ts)
    if msg_type == "GAME_START":
        return build_game_start(
            p["game_number"], p["your_role"],
            p["players"]["PLAYER_1"]["player_id"],
            p["players"]["PLAYER_2"]["player_id"], p["first_turn"],
            p["turn_timeout_s"], ts=ts)
    if msg_type == "MOVE":
        return build_move(msg["player_id"], p["row"], p["col"], ts=ts)
    if msg_type == "STATE_UPDATE":
        return build_state_update(p["board"], p["current_turn"],
                                  p["move_number"], p["last_move"],
                                  p["scores"], p["draws"],
                                  waiting_for=p.get("waiting_for"),
                                  reconnect_in_s=p.get("reconnect_in_s"),
                                  message=p.get("message"), ts=ts)
    if msg_type == "STATE_RESUME":
        return build_state_resume(
            p["game_number"], p["your_role"],
            p["players"]["PLAYER_1"]["player_id"],
            p["players"]["PLAYER_2"]["player_id"], p["board"],
            p["current_turn"], p["move_number"], p["last_move"],
            p["scores"], p["draws"], p["turn_timeout_s"],
            p["resumed_player"], ts=ts)
    if msg_type == "ERROR":
        return build_error(p["code"], p["message"], p["ref_msg_type"],
                           p["fatal"], ts=ts)
    if msg_type == "DISCONNECT":
        return build_disconnect(msg["player_id"], p.get("reason"), ts=ts)
    if msg_type == "GAME_OVER":
        return build_game_over(p["result"], p["winner"], p["winning_line"],
                               p["forfeit_reason"], p["scores"], p["draws"],
                               p["next_game_in_s"], ts=ts)
    raise AssertionError(f"no builder for {msg_type}")


def frame(text: str) -> dict:
    """Parse a JSON text the way the receiver does."""
    return parse_frame(text.encode("utf-8"))


class FramingTests(unittest.TestCase):
    """Blueprint sections 2.2-2.4 and the section 8.4 worked examples."""

    def test_coalescing_and_fragmentation_give_the_same_two_frames(self):
        stream = blueprint.continuous_stream()
        self.assertEqual(len(stream), 157)
        splits = {
            "A: coalescing (one recv)": [157],
            "B: fragmentation (40 + 117)": [40, 117],
            "C: both (96 + 61)": [96, 61],
            "D: one byte per recv": [1] * 157,
        }
        for name, sizes in splits.items():
            with self.subTest(name):
                reader, frames, offset = FrameReader(), [], 0
                for size in sizes:
                    frames += reader.feed(stream[offset:offset + size])
                    offset += size
                types = [parse_frame(f)["msg_type"] for f in frames]
                self.assertEqual(types, ["CONNECT", "MOVE"])
                self.assertEqual(reader.buffer, b"")

    def test_partial_frame_stays_buffered_until_its_delimiter(self):
        reader = FrameReader()
        self.assertEqual(reader.feed(b'{"msg_type":"MOVE","pay'), [])
        self.assertEqual(reader.buffer, b'{"msg_type":"MOVE","pay')

    def test_crlf_and_blank_lines_are_tolerated(self):
        frames = FrameReader().feed(b'{"a":1}\r\n\n{"b":2}\n')
        self.assertEqual(frames, [b'{"a":1}', b'{"b":2}'])

    def test_no_delimiter_within_the_limit_is_rejected(self):
        with self.assertRaises(FrameTooLarge):
            FrameReader().feed(b"x" * MAX_FRAME_BYTES)

    def test_complete_but_oversized_line_is_rejected(self):
        with self.assertRaises(FrameTooLarge):
            FrameReader().feed(b"x" * MAX_FRAME_BYTES + b"\n")

    def test_largest_legal_frame_is_accepted(self):
        line = b"y" * (MAX_FRAME_BYTES - 1)
        self.assertEqual(FrameReader().feed(line + b"\n"), [line])


class EncodingTests(unittest.TestCase):
    """Builders must reproduce the blueprint examples byte for byte."""

    def test_section_4_wire_forms(self):
        forms = blueprint.wire_forms()
        self.assertEqual(len(forms), 13)
        for expected in forms:
            with self.subTest(expected[:40]):
                msg = json.loads(expected)
                self.assertEqual(encode_frame(rebuild(msg)), expected)

    def test_every_section_8_transcript_message(self):
        messages = blueprint.all_transcript_messages()
        self.assertGreater(len(messages), 50)
        for text in messages:
            with self.subTest(text[:50]):
                expected = text.encode("utf-8") + b"\n"
                self.assertEqual(encode_frame(rebuild(json.loads(text))),
                                 expected)

    def test_frame_has_exactly_one_delimiter(self):
        data = encode_frame(build_disconnect("Bob", "line one\nline two"))
        self.assertEqual(data.count(b"\n"), 1)
        self.assertTrue(data.endswith(b"\n"))


class AliasTests(unittest.TestCase):
    """Blueprint section 2.5: user-typed names can never break framing."""

    def test_alias_rules(self):
        for alias in ("Alice", "Player_1", "bob-2", "a", "A" * 16):
            self.assertTrue(is_valid_alias(alias), alias)
        for alias in ("", "A" * 17, "Al ice", "Alice\n", "Al\nice",
                      "SERVER", "server", "Al!ce", None, 7):
            self.assertFalse(is_valid_alias(alias), repr(alias))

    def test_newline_in_alias_stays_one_frame_and_is_rejected(self):
        data = encode_frame(build_connect("Al\nice"))
        self.assertEqual(data.count(b"\n"), 1)          # escaped, not raw
        frames = FrameReader().feed(data)
        self.assertEqual(len(frames), 1)
        with self.assertRaises(ProtocolError) as caught:
            validate_envelope(parse_frame(frames[0]), None)
        self.assertEqual(caught.exception.code, "INVALID_NAME")


class ParserTests(unittest.TestCase):
    """Server-side validation, blueprint section 5.2 steps 1-4 and 6."""

    def assert_code(self, code: str, func, *args) -> None:
        with self.assertRaises(ProtocolError) as caught:
            func(*args)
        self.assertEqual(caught.exception.code, code)
        self.assertFalse(caught.exception.fatal)

    def test_malformed_frames(self):
        for data in (b'{"msg_type":"MOVE","player_id":"Bob","pay',
                     b"[1, 2]", b'"just a string"', b"\xff\xfe",
                     b"[" * 3000 + b"]" * 3000):
            with self.subTest(data[:20]):
                self.assert_code("MALFORMED_JSON", parse_frame, data)

    def test_unknown_message_types(self):
        for text in ('{"msg_type":"STATE_UPDATE","player_id":"Bob",'
                     '"timestamp":1}',
                     '{"player_id":"Bob","timestamp":1}',
                     '{"msg_type":["MOVE"],"player_id":"Bob","timestamp":1}',
                     '{"msg_type":"move","player_id":"Bob","timestamp":1}'):
            with self.subTest(text):
                self.assert_code("UNKNOWN_MSG_TYPE", validate_envelope,
                                 frame(text), "Bob")

    def test_envelope_field_types(self):
        for text in ('{"msg_type":"MOVE","player_id":5,"timestamp":1}',
                     '{"msg_type":"MOVE","player_id":"Bob","timestamp":1.5}',
                     '{"msg_type":"MOVE","player_id":"Bob"}',
                     '{"msg_type":"MOVE","player_id":"Bob","timestamp":1,'
                     '"payload":[0,1]}'):
            with self.subTest(text):
                self.assert_code("INVALID_FIELD", validate_envelope,
                                 frame(text), "Bob")

    def test_identity_comes_from_the_socket(self):
        msg = build_move("Alice", 2, 0)             # sent on Bob's socket
        self.assert_code("PLAYER_ID_MISMATCH", validate_envelope, msg, "Bob")
        self.assertEqual(validate_envelope(msg, None), "MOVE")  # unregistered

    def test_connect_alias_is_validated(self):
        self.assert_code("INVALID_NAME", validate_envelope,
                         build_connect("bad name"), None)
        self.assertEqual(validate_envelope(build_connect("Bob"), None),
                         "CONNECT")

    def test_connect_session_token(self):
        good = build_connect("Bob", "0123456789abcdef0123456789abcdef")
        self.assertEqual(validate_payload(good)["session_token"],
                         "0123456789abcdef0123456789abcdef")
        self.assertEqual(validate_payload(build_connect("Bob")), {})
        for bad in ("short", "x" * 65, "has space 0123456789", 12345):
            msg = dict(good, payload={"session_token": bad})
            self.assert_code("INVALID_FIELD", validate_payload, msg)

    def test_move_payload_types(self):
        for payload in ({"row": "0", "col": 1}, {"row": True, "col": 1},
                        {"row": 0}, {"row": 1.0, "col": 1}):
            with self.subTest(payload):
                msg = {"msg_type": "MOVE", "player_id": "Bob",
                       "payload": payload, "timestamp": 1}
                self.assert_code("INVALID_FIELD", validate_payload, msg)

    def test_range_is_not_checked_by_the_parser(self):
        # OUT_OF_BOUNDS is reported by the FSM (step 8), after the turn
        # check, so the parser accepts any integer.
        msg = build_move("Bob", 3, -1)
        self.assertEqual(validate_payload(msg), {"row": 3, "col": -1})

    def test_disconnect_reason(self):
        self.assertEqual(validate_payload(build_disconnect("Bob")), {})
        too_long = build_disconnect("Bob", "x" * 129)
        self.assert_code("INVALID_FIELD", validate_payload, too_long)

    def test_unknown_fields_are_ignored(self):
        msg = frame('{"msg_type":"MOVE","player_id":"Bob","extra":1,'
                    '"payload":{"row":0,"col":2,"note":"hi"},"timestamp":1}')
        self.assertEqual(validate_envelope(msg, "Bob"), "MOVE")
        self.assertEqual(validate_payload(msg)["col"], 2)


class ServerMessageTests(unittest.TestCase):
    """Client-side validation of server -> client messages."""

    def server_examples(self) -> list[dict]:
        texts = [f.decode().strip() for f in blueprint.wire_forms()]
        texts += blueprint.all_transcript_messages()
        msgs = [json.loads(text) for text in texts]
        return [m for m in msgs if m["player_id"] == "SERVER"]

    def test_every_blueprint_server_message_is_accepted(self):
        examples = self.server_examples()
        self.assertGreater(len(examples), 30)
        for msg in examples:
            with self.subTest(msg["msg_type"]):
                self.assertEqual(validate_server_message(msg),
                                 msg["payload"])

    def test_broken_server_messages_are_rejected(self):
        good = build_state_update([["X", "-", "-"]] * 3, "Bob", 1, None,
                                  {"Alice": 0, "Bob": 0}, 0, ts=1)
        broken = [
            dict(good, payload=dict(good["payload"], board=[["Z"] * 3] * 3)),
            dict(good, payload=dict(good["payload"], move_number="1")),
            dict(good, player_id="Bob"),
            build_error("NOT_YOUR_TURN", "x", "MOVE", "no", ts=1),
            build_game_over("WIN", "Alice", [[0, 0], [1, 1]], None, {}, 0,
                            5, ts=1),
            {"msg_type": "MOVE", "player_id": "SERVER", "payload": {},
             "timestamp": 1},
            dict(good, payload=dict(good["payload"], waiting_for=7)),
            build_state_resume(1, "PLAYER_3", "Alice", "Bob",
                               [["-"] * 3] * 3, "Alice", 0, None, {}, 0, 60,
                               "Alice", ts=1),
        ]
        for msg in broken:
            with self.subTest(msg):
                with self.assertRaises(ProtocolError):
                    validate_server_message(msg)


if __name__ == "__main__":
    unittest.main()
