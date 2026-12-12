#!/usr/bin/env python3
"""parse_pklg.py: list Bluetooth HID reports in an Apple PacketLogger .pklg capture.

Prints every HIDP SET_REPORT / DATA message on L2CAP dynamic channels, with its time,
direction (host->trackpad or trackpad->host), and bytes. Input touch reports (DATA input,
0xA1) are hidden unless --all is given, so the host->trackpad commands stand out.

  python3 parse_pklg.py capture.pklg [--all] [--since HH:MM:SS]
"""
import struct, sys, datetime

HIDP = {0x5: "SET_REPORT", 0x4: "GET_REPORT", 0xA: "DATA", 0x7: "SET_PROTOCOL", 0x1: "HANDSHAKE"}
RTYPE = {0: "other", 1: "input", 2: "output", 3: "feature"}

def records(buf):
    # PacketLogger records: u32 length, u64 timestamp (secs<<32 | usecs), u8 type, payload.
    # Older files are big-endian, newer little-endian; pick whichever gives a sane first length.
    be = struct.unpack(">I", buf[:4])[0]
    le = struct.unpack("<I", buf[:4])[0]
    endian = ">" if 9 <= be <= 65535 else "<"
    off = 0
    while off + 13 <= len(buf):
        (ln,) = struct.unpack(endian + "I", buf[off:off + 4])
        if ln < 9 or off + 4 + ln > len(buf):
            break
        (ts,) = struct.unpack(endian + "Q", buf[off + 4:off + 12])
        typ = buf[off + 12]
        yield ts >> 32, ts & 0xFFFFFFFF, typ, buf[off + 13:off + 4 + ln]
        off += 4 + ln

def hid_messages(buf):
    for secs, usecs, typ, p in records(buf):
        if typ not in (0x02, 0x03) or len(p) < 8:  # 0x02 ACL sent by host, 0x03 ACL received
            continue
        hdl, acl_len = struct.unpack("<HH", p[:4])
        if (hdl >> 12) & 0x3 == 0x1:  # continuation fragment, skip
            continue
        l2_len, cid = struct.unpack("<HH", p[4:8])
        data = p[8:8 + l2_len]
        if cid < 0x40 or not data:
            continue
        kind = HIDP.get(data[0] >> 4)
        if not kind:
            continue
        yield secs, usecs, ("host->pad" if typ == 0x02 else "pad->host"), kind, RTYPE.get(data[0] & 3, "?"), cid, data

def main():
    args = sys.argv[1:]
    if not args:
        print(__doc__); sys.exit(1)
    show_all = "--all" in args
    since = None
    if "--since" in args:
        since = args[args.index("--since") + 1]
    buf = open(args[0], "rb").read()
    n = 0
    for secs, usecs, d, kind, rt, cid, data in hid_messages(buf):
        if not show_all and kind == "DATA" and rt == "input":
            continue
        t = datetime.datetime.fromtimestamp(secs).strftime("%H:%M:%S") + ".%03d" % (usecs // 1000)
        if since and t < since:
            continue
        print(f"{t} {d:9s} cid=0x{cid:04x} {kind:10s} {rt:7s} {data.hex(' ')}")
        n += 1
    print(f"# {n} messages", file=sys.stderr)

if __name__ == "__main__":
    main()
