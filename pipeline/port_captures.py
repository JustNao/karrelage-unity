"""Recorded packets of the previous build rewritten in this build's types and field numbers, so that the tests replaying them
keep running after a game update (author only: the recordings work/capture_* are not committed).

  python pipeline/port_captures.py            # every work/capture_*.json(l) -> work/ported/ (read first by the Rust tests)
  python pipeline/port_captures.py --hex 1a71…   # one payload, printed (a packet pasted in a test)

The originals are never changed. A recording already ported is carried on from its ported copy at the next update
(work/ported/_build.json = the build each copy is written for); one made since the update is left alone (its first line's
header, or its date). Messages and fields are those paired by match_build.py: a message without a counterpart is given an
unknown type, a field without one is dropped. This checks that what the app reads is found again in the new layout, not
that the pairs are right: only a recording of the new build does."""
import json, pathlib, sys

import builds, match_protos
from match_build import F, ref

work = builds.root / "work"
OUT = work / "ported"
URL = b"type.ankama.com/"


def varint(n):
    out = bytearray()
    while n > 127:
        out.append(n & 127 | 128); n >>= 7
    out.append(n)
    return bytes(out)


def read_varint(b, i):
    n = s = 0
    while True:
        x = b[i]; i += 1
        n |= (x & 127) << s; s += 7
        if x < 128:
            return n, i


def fields(b):
    """[(number, wire type, raw value bytes)] (a length-delimited value without its length)."""
    out, i = [], 0
    while i < len(b):
        tag, i = read_varint(b, i)
        num, wt = tag >> 3, tag & 7
        if wt == 0:
            _, j = read_varint(b, i)
        elif wt == 2:
            n, i = read_varint(b, i); j = i + n
        elif wt in (1, 5):
            j = i + (8 if wt == 1 else 4)
        else:
            raise ValueError(f"wire type {wt}")
        if j > len(b):
            raise ValueError("truncated")
        out.append((num, wt, b[i:j])); i = j
    return out


def field(num, wt, v):
    return varint(num << 3 | wt) + (varint(len(v)) if wt == 2 else b"") + v


class Port:
    def __init__(self, prev):
        cur_msgs, cur_enums = match_protos.load(builds.DESC)
        self.m = match_protos.pair_builds(cur_msgs, cur_enums, prev)
        self.maps = {}

    def plan(self, p):
        """{field number: (new number, message type there or None)} of the previous build's message `p`."""
        if p not in self.maps:
            prev, cur = self.m.prev, self.m.cur
            if p in prev.maps:
                self.maps[p] = {f.number: (f.number, ref(f) if f.type == F.TYPE_MESSAGE else None) for f in prev.msgs[p].field}
            else:
                c = self.m.back[p]
                to, num = self.m.all_fields(c), {f.name: f.number for f in cur.msgs[c].field}
                self.maps[p] = {f.number: (num[to[f.name]], ref(f) if f.type == F.TYPE_MESSAGE else None) for f in prev.msgs[p].field if f.name in to}
        return self.maps[p]

    def message(self, p, b):
        if p not in self.m.prev.maps and p not in self.m.back:
            return b""
        plan, out = self.plan(p), b""
        for num, wt, v in fields(b):
            if num in plan:
                n, sub = plan[num]
                out += field(n, wt, self.message(sub, v) if sub and wt == 2 else v)
        return out

    def payload(self, b):
        """A whole payload: the envelope is kept, its Any's type and value are rewritten."""
        fs = fields(b)
        if fs and fs[0][0] == 1 and fs[0][1] == 2 and fs[0][2].startswith(URL):
            t = fs[0][2][len(URL):].decode()
            to = self.m.back.get(t, "ported_" + t)
            return field(1, 2, URL + to.encode()) + b"".join(field(2, 2, self.message(t, v)) for num, _, v in fs[1:] if num == 2)
        return b"".join(field(n, wt, self.payload(v) if wt == 2 and URL in v else v) for n, wt, v in fs)

    def line(self, rec):
        """A recorded packet; its `decoded` part stays as it was (clear names; the unnamed ones are the old build's)."""
        if not isinstance(rec, dict) or "hex" not in rec:
            return rec
        b = bytes.fromhex(rec["hex"])
        try:
            b = self.payload(b)
        except (ValueError, IndexError):
            return None                     # cut or not a whole message: useless in the new layout
        t = self.m.back.get(rec.get("type"))
        return {**rec, "type": t, "name": t and (self.m.cur.name(t) or self.m.prev.name(rec["type"]) or t),
                "len": len(b), "hex": b.hex()}


def main():
    cur_fp = builds.fingerprint()
    prev = builds.previous(cur_fp)
    if not prev:
        return print("no snapshot of a previous build: nothing to port from")
    if "--hex" in sys.argv:
        return print(Port(prev).payload(bytes.fromhex(sys.argv[sys.argv.index("--hex") + 1])).hex())
    OUT.mkdir(exist_ok=True)
    state_path = OUT / "_build.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    updated = (work / "dump_input" / "version.txt").stat().st_mtime
    port = None
    for src in sorted(work.glob("capture_*.json*")):
        at = state.get(src.name)
        if at == cur_fp or (not at and src.stat().st_mtime > updated):
            continue
        if at and at != prev["fingerprint"]:
            print(f"[!] {src.name}: ported copy of another build ({at}), skipped"); continue
        port = port or Port(prev)
        text = (OUT / src.name if at else src).read_text(encoding="utf-8")
        if src.suffix == ".jsonl":
            rows, cut = [], 0
            for l in text.splitlines():
                if l.strip():
                    r = port.line(json.loads(l))
                    cut += r is None
                    if r is not None:
                        rows.append(json.dumps(r, ensure_ascii=False))
            (OUT / src.name).write_text("\n".join(rows) + "\n", encoding="utf-8")
            print(f"{src.name}: {len(rows)} packets" + (f", {cut} cut ones left out" if cut else ""))
        else:
            (OUT / src.name).write_text(json.dumps(port.line(json.loads(text)), ensure_ascii=False), encoding="utf-8")
            print(src.name)
        state[src.name] = cur_fp
    state_path.write_text(json.dumps(state, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
