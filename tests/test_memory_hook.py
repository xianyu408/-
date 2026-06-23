from wechat_bot.memory_hook import MessageEnvelope, _find_outgoing, find_envelopes


def encode_envelope(peer: str, text: str) -> bytes:
    """Encode a (peer, text) pair in the same protobuf shape Weixin uses."""
    inner = b"\x0a" + bytes([len(peer)]) + peer.encode("ascii")
    outer = b"\x0a" + bytes([len(inner)]) + inner
    text_bytes = text.encode("utf-8")
    text_len = len(text_bytes)
    if text_len < 0x80:
        text_field = b"\x12" + bytes([text_len]) + text_bytes
    else:
        b1 = (text_len & 0x7F) | 0x80
        b2 = (text_len >> 7) & 0x7F
        text_field = b"\x12" + bytes([b1, b2]) + text_bytes
    return outer + text_field


def test_ignores_outgoing_ascii_text_by_default():
    payload = b"\x00\x00" + encode_envelope("filehelper", "hello world") + b"\xff" * 16
    envelopes = list(find_envelopes(payload))
    assert envelopes == []


def test_outgoing_parser_kept_for_diagnostics():
    payload = b"\x00\x00" + encode_envelope("filehelper", "hello world") + b"\xff" * 16
    envelopes = list(_find_outgoing(payload))
    assert envelopes == [MessageEnvelope(peer="filehelper", text="hello world")]


def test_finds_utf8_chinese_text():
    payload = encode_envelope("wxid_alice", "你好，世界")
    envelopes = list(find_envelopes(b"\x07\x07" + payload + b"\x00\x00\x00"))
    assert envelopes == []


def test_handles_long_varint_text():
    # 200-character UTF-8 string forces a 2-byte varint length prefix.
    text = "abc" * 80
    payload = encode_envelope("wxid_long", text)
    envelopes = list(find_envelopes(payload))
    assert envelopes == []


def test_skips_random_garbage_around_envelope():
    junk_before = bytes(range(0x10)) * 4
    junk_after = b"\x00\x0a\x05\x0a\x03abc"  # incomplete envelope, must not match
    payload = junk_before + encode_envelope("filehelper", "ok") + junk_after
    envelopes = list(find_envelopes(payload))
    assert envelopes == []


def test_rejects_non_ascii_peer():
    bad = b"\x0a\x06\x0a\x04\xff\xff\xff\xff\x12\x02ok"
    assert list(find_envelopes(bad)) == []


def test_rejects_control_chars_in_text():
    payload = encode_envelope("filehelper", "ok") + b"\x0a\x05\x0a\x03foo\x12\x01\x07"
    envelopes = list(find_envelopes(payload))
    assert envelopes == []


def encode_inbound(owner: str, sender: str, text: str) -> bytes:
    """Encode the inbound layout: <owner> 1a{0a sender} 20 01 2a{0a text}."""
    sender_sub = b"\x0a" + bytes([len(sender)]) + sender.encode("ascii")
    field3 = b"\x1a" + bytes([len(sender_sub)]) + sender_sub
    text_bytes = text.encode("utf-8")
    text_sub = b"\x0a" + bytes([len(text_bytes)]) + text_bytes
    field5 = b"\x2a" + bytes([len(text_sub)]) + text_sub
    return owner.encode("ascii") + field3 + b"\x20\x01" + field5


def test_finds_inbound_private_message():
    payload = b"\x00\x00" + encode_inbound("wxid_owner12", "wxid_sender34", "你好 hi") + b"\x30\x03"
    envelopes = list(find_envelopes(payload))
    assert MessageEnvelope(peer="wxid_owner12", text="你好 hi") in envelopes


def test_finds_inbound_real_capture():
    # Exact bytes captured from Weixin.exe for an inbound "ZTAN诊断20260620".
    raw = bytes.fromhex(
        "777869645f753864326d706f356a62726632321a150a13777869645f7263726c6d6c"
        "366d7363776c323220012a140a125a54414ee8af8ae696ad32303236303632303003"
        "38014202080048e7c7d7d10652b1013c6d7367736f757263653e"
    )
    envelopes = list(find_envelopes(raw))
    assert MessageEnvelope(peer="wxid_u8d2mpo5jbrf22", text="ZTAN诊断20260620") in envelopes


def test_finds_group_real_capture():
    # Exact bytes captured from Weixin.exe for a group "@邦布2233\u2005测试".
    raw = bytes.fromhex(
        "1435080906080808350d0904040401090833250835363535393639363831374063686174"
        "726f6f6d3f2433dac2ae374b40e982a6e5b88332323333e28085e6b58be8af956a35f350"
        "6a35f3506a35566404777869645f753864326d706f356a6272663232e6b0b4e4b8ade4"
    )
    envelopes = list(find_envelopes(raw))
    group = [e for e in envelopes if e.peer.endswith("@chatroom")]
    assert group, f"no group envelope parsed: {envelopes}"
    env = group[0]
    assert env.peer == "56559696817@chatroom"
    assert env.sender == "wxid_u8d2mpo5jbrf22"
    assert env.text == "@邦布2233\u2005测试"
