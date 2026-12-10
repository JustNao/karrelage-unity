"""Which fields of the protocol messages the game's own code reads (static analysis of GameAssembly.dll, nothing is run).

The obfuscator adds decoy fields to real messages, redrawn at every build: plain .proto fields of any type, that the server
never sets and the game logic never reads. A field read by a method taking the message is therefore a real one: on 3.8.4.8
this finds 92 % of the fields known to be real and none of the certain decoys (fields typed with a decoy message).

  * every .proto field is a public instance property of its message class: the getter's code gives the field's offset, or is
    known by its own address (getters of oneof / optional fields);
  * getters of the same offset are folded into one function, or inlined: both a call to a getter and a direct read
    `[message + offset]` count, for a message followed from the method's arguments through moves and sub-messages.

Output: work/field_reads.json {"_build": desc fingerprint, "<obf msg short>": ["<obf field>", ...]}   (messages with a read only)
  python pipeline/field_reads.py
"""
import bisect, collections, json, pathlib, re, struct, sys, time

root = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root / "pipeline"))
import builds
import field_names as fn   # DummyDll reader (addresses, offsets, signatures); puts tools/pylib on sys.path
import capstone

OUT = root / "work" / "field_reads.json"
LOGIC = re.compile(r"(Core|Ankama|Assembly)")          # DummyDlls whose methods are followed
RCX = re.compile(r"\[rcx \+ (0x[0-9a-f]+|\d+)\]")


class Code:
    """GameAssembly.dll's bytes by address."""

    def __init__(self, path):
        self.b = b = path.read_bytes()
        pe = struct.unpack_from("<I", b, 0x3C)[0]
        sec = pe + 24 + struct.unpack_from("<H", b, pe + 20)[0]
        self.sections = [struct.unpack_from("<IIII", b, sec + i * 40 + 8) for i in range(struct.unpack_from("<H", b, pe + 6)[0])]
        self.cs = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
        self.trivial = {}

    def dis(self, rva, size):
        for _, va, rs, rp in self.sections:
            if va <= rva < va + rs:
                o = rva - va + rp
                return self.cs.disasm_lite(self.b[o:o + size], rva)
        return iter(())

    def getter_offset(self, rva):
        """Offset a trivial getter (`mov reg, [rcx + off]; ret`) returns, else None."""
        if rva not in self.trivial:
            ins = list(self.dis(rva, 24))[:2]
            m = RCX.search(ins[0][3]) if len(ins) == 2 and ins[1][2] == "ret" and ins[0][2].startswith("mov") else None
            self.trivial[rva] = int(m.group(1), 0) if m else None
        return self.trivial[rva]


def layouts(code):
    """({msg: {offset: field}}, {getter address: (msg, field)} for the others, {(msg, offset): class of the field there})."""
    lay, getters, ftype = collections.defaultdict(dict), {}, {}
    for d in fn.PROTO_DLLS:
        if not (fn.DUMP / d).exists():
            continue
        dll = fn.Dll(fn.DUMP / d); m = dll.m
        get_of = {}
        for i in range(1, m.rows[24] + 1):
            flags, meth, assoc = m.row(24, i)
            tab, pi = m.decode_coded("HasSemantics", assoc)
            if tab == 23 and flags & 2:
                get_of[pi] = meth
        pmap = [m.row(21, i) for i in range(1, m.rows[21] + 1)]
        for k, (t, first) in enumerate(pmap):
            for pi in range(first, pmap[k + 1][1] if k + 1 < len(pmap) else m.rows[23] + 1):
                g = get_of.get(pi)
                # public instance properties only (not the static Parser / Descriptor)
                if not g or g not in dll.rva or m.row(6, g)[2] & 0x10 or m.row(6, g)[2] & 7 != 6:
                    continue
                name, off = m.row(23, pi)[1], code.getter_offset(dll.rva[g])
                if off is None:
                    getters[dll.rva[g]] = (dll.tname[t], name)
                else:
                    lay[dll.tname[t]][off] = name
        for t, ((fs, fe), _) in dll.trange.items():
            for k in range(fs, fe):
                name, flags, sig = dll.field(k)
                if k in dll.foff and not flags & 0x10 and (st := dll.sig_types(sig, method=False)):
                    ftype[(dll.tname[t], dll.foff[k])] = st[1]
    return lay, getters, ftype


def follow(code, rva, size, state, lay, getters, ftype, reads):
    """One method: `state` = register -> message class it holds."""
    stack = {}

    def read(msg, off):
        f = lay.get(msg, {}).get(off)
        if f:
            reads[msg].add(f)

    def reg(x):
        return fn.R64.get(x)
    for _, _, mn, ops in code.dis(rva, size):
        if mn == "int3":
            break
        a = [x.strip() for x in ops.split(",")] if ops else []
        if mn != "lea":
            for i, x in enumerate(a):
                mem = fn.MEM.match(x)
                if mem and mem.group(2) and (i or mn in ("cmp", "test")) and state.get(reg(mem.group(1))):
                    read(state[reg(mem.group(1))], int(mem.group(2), 0))
        if mn == "call":
            result, msg = None, state.get("rcx")
            if msg and a and a[0].startswith("0x"):
                target = int(a[0], 16)
                if getters.get(target, ("",))[0] == msg:
                    reads[msg].add(getters[target][1])
                off = code.getter_offset(target)
                if off is not None and off in lay.get(msg, {}):
                    read(msg, off); result = ftype.get((msg, off))
            for r in fn.VOLATILE:
                state.pop(r, None)
            if result:
                state["rax"] = result
        elif len(a) == 2 and mn.startswith("mov"):
            dst, src = a
            msrc, mdst = fn.MEM.match(src), fn.MEM.match(dst)
            if dst in fn.R64:
                v = None
                if src in fn.R64:
                    v = state.get(reg(src))
                elif msrc:
                    base = state.get(reg(msrc.group(1)))
                    if base and msrc.group(2):
                        v = ftype.get((base, int(msrc.group(2), 0)))
                    elif reg(msrc.group(1)) in ("rsp", "rbp"):
                        v = stack.get(src.split("ptr ")[-1])
                if v:
                    state[reg(dst)] = v
                else:
                    state.pop(reg(dst), None)
            elif mdst and reg(mdst.group(1)) in ("rsp", "rbp") and src in fn.R64:
                stack[dst.split("ptr ")[-1]] = state.get(reg(src))
        elif a and a[0] in fn.R64 and mn not in ("cmp", "test", "push") and not mn.startswith("j"):
            state.pop(reg(a[0]), None)


def main():
    t0 = time.time()
    code = Code(fn.GA)
    lay, getters, ftype = layouts(code)
    reads, n = collections.defaultdict(set), 0
    for path in sorted(fn.DUMP.glob("*.dll")):
        if "Protocol" in path.name or not LOGIC.match(path.name):
            continue
        dll = fn.Dll(path); m = dll.m
        starts, done = sorted(set(dll.rva.values())), set()
        for k in range(1, m.rows[6] + 1 if 6 in m.tables else 1):
            if k not in dll.rva:
                continue
            row, rva = m.row(6, k), dll.rva[k]
            msgs = tuple(p[1] if p and p[0] and "Dofus.Protocol" in p[0] else None for p in dll.sig_types(row[4])[0])
            if not any(msgs) or (rva, msgs) in done:
                continue
            done.add((rva, msgs)); n += 1
            slots = ([] if row[2] & 0x10 else [None]) + list(msgs)
            j = bisect.bisect_right(starts, rva)
            end = min(starts[j] if j < len(starts) else rva + fn.MAX_FN, rva + fn.MAX_FN)
            follow(code, rva, end - rva, {fn.ARG_REGS[i]: s for i, s in enumerate(slots[:4]) if s}, lay, getters, ftype, reads)
    out = {"_build": builds.fingerprint(), **{k: sorted(v) for k, v in sorted(reads.items())}}
    OUT.write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(f"fields read by the game: {sum(map(len, reads.values()))} in {len(reads)} messages, from {n} methods"
          f" ({time.time() - t0:.0f}s) -> {OUT.relative_to(root)}")


def load():
    """{msg short name: set of its fields the game reads} for the build in work/, {} when not computed for it."""
    d = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    return {k: set(v) for k, v in d.items() if k != "_build"} if d.get("_build") == builds.fingerprint() else {}


if __name__ == "__main__":
    main()
