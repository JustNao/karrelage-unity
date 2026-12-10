"""Match a game build against the snapshot of another one (builds.py): which message / field of one is which of the other.

What an update does (3.7.14.18 -> 3.8.4.8, the first one seen): every name changes, declaration order and field numbers are
shuffled, the set of names leaked by the script table changes, and the *decoys* are redrawn: fake messages (known from the
script table), and fake fields in the real messages, of any type, never set by the server nor read by the game. What it
keeps: the .proto file, the clear name's length, the nesting, and the types of the real fields.

`match`: candidates = same file, name length and nesting, names not contradicting; the messages whose clear name is known on
both sides are paired first, then the others by field types (decoys weighing little where the real fields are known:
field_reads.py for this build, "real" of the snapshot for the other), round after round as their neighbours get paired. A
pair needs a margin over every other candidate on both sides. Measured on that update by hiding 40 % of the leaked names:
99 % of the names given were right.
`match_fields`: the named fields of each pair, by type, among this build's real fields."""
import collections, pathlib, re, sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools" / "pylib"))
from google.protobuf import descriptor_pb2

F = descriptor_pb2.FieldDescriptorProto
NUMBERED = re.compile(r"^(.+)_\d+$")     # x_1, x_2…: same-typed fields the app tells apart by their values
DECOY_WEIGHT = 0.3                       # a field not known to be real, in a message whose real fields are
# (margin over the runners-up, lowest score, lowest score of an only candidate), round by round
ROUNDS = [(.5, .8, .8), (.4, .7, .6), (.3, .6, .5), (.2, .5, .4), (.2, .5, .3), (.15, .5, .3), (.1, .4, .3), (.1, .4, .3), (.06, .4, .3), (.06, .4, .3)]


def short(full):
    return full.rsplit(".", 1)[-1]


def ref(f):
    return f.type_name.lstrip(".")


class Build:
    """msgs / enums = match_protos.load; `script` {short: (file, name length, clear name or None)} without the decoys;
    `real` {short: set of fields known to be real}; `names` {msg: {"name"?, "fields": {field: clear}}}."""

    def __init__(self, msgs, enums, script, real=None, names=None):
        self.script, self.names = script, names or {}
        self.maps = {k for k, m in msgs.items() if m.options.map_entry}
        self.msgs = {k: m for k, m in msgs.items() if k in self.maps or short(k) in script}
        # fields typed with a decoy message are decoys
        self.fields = {k: [f for f in m.field if not (f.type == F.TYPE_MESSAGE and ref(f) in msgs and ref(f) not in self.msgs)]
                       for k, m in self.msgs.items()}
        self.real = real or {}
        self.values = {k: frozenset(v.number for v in e.value) for k, e in enums.items()}

    def entry(self, k):
        return self.names.get(k) or self.names.get(short(k)) or {}   # reference names key nested messages by their own name

    def name(self, k):
        return self.script[short(k)][2] or self.entry(k).get("name") if short(k) in self.script else None

    def parent(self, k):
        p = k.rpartition(".")[0]
        return p if p in self.msgs else None

    def is_real(self, k, field):
        """True / False when known, None when nothing is known of this message's fields."""
        r = self.real.get(short(k))
        return None if not r else field in r


class Match:
    def __init__(self, cur, prev):
        self.cur, self.prev = cur, prev
        self.pairs, self.back, self.enums, self.enums_back = {}, {}, {}, {}
        buckets = collections.defaultdict(list)
        for p in prev.msgs:
            if p not in prev.maps:
                buckets[prev.script[short(p)][:2]].append(p)
        self.cands = {}
        for c in cur.msgs:
            if c not in cur.maps:
                file, ln, name = cur.script[short(c)]
                self.cands[c] = {p for p in buckets[(file, ln)] if (cur.parent(c) is None) == (prev.parent(p) is None)
                                 and (not name or not prev.name(p) or name == prev.name(p))}

    def possible(self, c, p):
        if c in self.pairs or p in self.back:
            return self.pairs.get(c) == p
        if p not in self.cands.get(c, ()):
            return False
        a, b = self.cur.parent(c), self.prev.parent(p)
        return not a or (a not in self.pairs and b not in self.back) or self.pairs.get(a) == b

    def values_alike(self, x, y):
        a, b = self.cur.values.get(x, frozenset()), self.prev.values.get(y, frozenset())
        return len(a & b) / max(1, len(a | b))

    def alike(self, a, b):
        """How much field `a` of this build can be field `b` of the other, from their types alone (0 = cannot)."""
        if a.label != b.label or a.type != b.type:
            return 0
        kind = lambda f: "opt" if f.proto3_optional else "oneof" if f.HasField("oneof_index") else ""
        same = 1 if kind(a) == kind(b) else .5
        if a.type == F.TYPE_ENUM:
            if ref(a) in self.enums or ref(b) in self.enums_back:
                return 1.2 * same if self.enums.get(ref(a)) == ref(b) else 0
            return (.3 + .6 * self.values_alike(ref(a), ref(b))) * same
        if a.type == F.TYPE_MESSAGE:
            x, y = ref(a), ref(b)
            if x in self.cur.maps or y in self.prev.maps:
                if x not in self.cur.maps or y not in self.prev.maps:
                    return 0
                kx, ky = ({f.number: f for f in m.field} for m in (self.cur.msgs[x], self.prev.msgs[y]))
                return min(self.alike(kx[1], ky[1]), self.alike(kx[2], ky[2]))
            if x in self.pairs or y in self.back:
                return 1.5 * same if self.pairs.get(x) == y else 0
            return .7 * same if self.possible(x, y) else 0
        return same

    def score(self, c, p):
        A, B = self.cur.fields[c], self.prev.fields[p]
        if not A and not B:
            return 1
        wa = [DECOY_WEIGHT if self.cur.is_real(c, f.name) is False else 1 for f in A]
        wb = [DECOY_WEIGHT if self.prev.is_real(p, f.name) is False else 1 for f in B]
        best = sorted(((self.alike(a, b) * min(wa[i], wb[j]), i, j) for i, a in enumerate(A) for j, b in enumerate(B)), reverse=True)
        ua, ub, s = set(), set(), 0
        for w, i, j in best:
            if w > 0 and i not in ua and j not in ub:
                ua.add(i); ub.add(j); s += w
        named = self.prev.entry(p).get("fields", {})
        missing = sum(1 for j, b in enumerate(B) if j not in ub and b.name in named and wb[j] == 1)
        return 2 * s / (sum(wa) + sum(wb)) - .5 * missing / max(1, len(B))

    def pair(self, c, p):
        self.pairs[c] = p; self.back[p] = c

    def pair_names(self):
        """Pair the messages with the same clear name, the only ones (nested: under paired parents). Returns how many."""
        hits = collections.defaultdict(list)
        for c, ps in self.cands.items():
            name = self.cur.name(c)
            if name and c not in self.pairs:
                same = [p for p in ps if self.prev.name(p) == name and self.possible(c, p)]
                for p in same:
                    hits[p].append((c, len(same)))
        found = [(l[0][0], p) for p, l in hits.items() if len(l) == 1 and l[0][1] == 1]
        for c, p in found:
            self.pair(c, p)
        return len(found)

    def pair_enums(self):
        votes = collections.Counter()
        for c, p in self.pairs.items():
            for label in (F.LABEL_OPTIONAL, F.LABEL_REPEATED):
                a, b = ([ref(f) for f in fs if f.type == F.TYPE_ENUM and f.label == label] for fs in (self.cur.fields[c], self.prev.fields[p]))
                for x in a:
                    for y in b:
                        votes[x, y] += self.values_alike(x, y) / max(len(a), len(b))
        self.enums.clear(); self.enums_back.clear()
        for (x, y), v in sorted(votes.items(), key=lambda t: (-t[1], t[0])):
            if v >= .6 and x not in self.enums and y not in self.enums_back:
                self.enums[x] = y; self.enums_back[y] = x

    def pair_references(self):
        """Pair the messages that paired messages refer to: the only unpaired type left on both sides for a field, agreed on
        by every message doing so. Returns how many."""
        votes = collections.defaultdict(set)
        for c, p in self.pairs.items():
            for label in (F.LABEL_OPTIONAL, F.LABEL_REPEATED):
                a, b = ({ref(f) for f in b_.fields[k] if f.type == F.TYPE_MESSAGE and f.label == label and ref(f) not in paired
                         and ref(f) not in b_.maps and ref(f) in b_.msgs and b_.is_real(k, f.name) is not False}
                        for b_, k, paired in ((self.cur, c, self.pairs), (self.prev, p, self.back)))
                if len(a) == len(b) == 1:
                    x, y = a.pop(), b.pop()
                    if self.possible(x, y) and self.score(x, y) >= .3:
                        votes["c", x].add(y); votes["p", y].add(x)
        found = [(x, next(iter(ys))) for (side, x), ys in votes.items() if side == "c" and len(ys) == 1 and len(votes["p", next(iter(ys))]) == 1]
        for x, y in found:
            self.pair(x, y)
        return len(found)

    def settle(self):
        """What the pairs so far make certain."""
        while self.pair_names() or self.pair_references():
            pass
        self.pair_enums()

    def run(self, log=print):
        while self.pair_names():
            pass
        self.pair_enums()
        log(f"previous build: {len(self.pairs)} pairs by clear name")
        for margin, low, alone in ROUNDS:
            of_c, of_p = collections.defaultdict(list), collections.defaultdict(list)
            for c, ps in self.cands.items():
                for p in sorted(ps):
                    if c not in self.pairs and p not in self.back and self.possible(c, p):
                        s = self.score(c, p)
                        of_c[c].append((s, p)); of_p[p].append((s, c))
            for l in (*of_c.values(), *of_p.values()):
                l.sort(reverse=True)
            for c, l in of_c.items():
                (s, p), q = l[0], of_p[l[0][1]]
                if q[0][1] != c:
                    continue
                if len(l) == len(q) == 1:
                    good = s >= alone
                else:
                    good = s >= low and all(s - x[1][0] >= margin for x in (l, q) if len(x) > 1)
                if good:
                    self.pair(c, p)
            self.settle()
        log(f"previous build: {len(self.pairs)} messages paired of {len(self.cands)} here, {len(self.prev.msgs) - len(self.prev.maps)} there")
        return self

    def fields(self, c):
        """(cur field -> clear name, {clear name: cur fields it could be}) for the named fields of message `c`'s pair."""
        p = self.pairs[c]
        A, B, named = self.cur.fields[c], self.prev.fields[p], self.prev.entry(p).get("fields", {})
        out, unsure = {}, {}
        groups = []                                       # fields of one type on both sides
        for b in B:
            likes = [a for a in A if self.alike(a, b) >= .3]
            exact = [a for a in likes if self.alike(a, b) >= 1] or likes
            g = next((g for g in groups if g[0] == {a.name for a in exact}), None)
            if g:
                g[1].append(b.name)
            else:
                groups.append(({a.name for a in exact}, [b.name]))
        order = {a.name: i for i, a in enumerate(A)}
        for here, there in groups:
            names = [x for x in there if x in named]
            if not names or not here:
                continue
            # decoys aside, on both sides (a name may sit on one: x_1, x_2 given before telling them apart)
            real_there = [x for x in there if self.prev.is_real(p, x)] or [x for x in there if self.prev.is_real(p, x) is None or x in named]
            kept = [x for x in names if x in real_there] or names
            others = [x for x in real_there if x not in named]
            read = sorted((x for x in here if self.cur.is_real(c, x)), key=order.get)
            here = sorted(here, key=order.get)
            stems = {m.group(1) if (m := NUMBERED.match(named[x])) else None for x in kept}
            if len(stems) == 1 and None not in stems and not others:
                # every field that can be one of them: an unset one changes nothing for fields told apart by value
                pool = read if len(read) >= len(kept) else here
                for i, x in enumerate(pool, 1):
                    out[x] = f"{next(iter(stems))}_{i}"
            elif len(kept) == 1 and not others:
                pool = here if len(here) == 1 else read if len(read) == 1 else []
                if pool:
                    out[pool[0]] = named[kept[0]]
                else:
                    unsure[named[kept[0]]] = read or here
            else:
                for x in kept:
                    unsure[named[x]] = read if len(read) >= len(kept) else here
        # a oneof follows its member fields
        pm, cm = self.prev.msgs[p], self.cur.msgs[c]
        by_clear = {v: k for k, v in out.items()}
        member = {f.name: f.oneof_index for f in cm.field if f.HasField("oneof_index")}
        for j, o in enumerate(pm.oneof_decl):
            if o.name in named:
                idx = {self._oneof_of(f, A, member) for f in pm.field if f.HasField("oneof_index") and f.oneof_index == j} - {None}
                if len(idx) == 1:
                    out[cm.oneof_decl[idx.pop()].name] = named[o.name]
        return out, {k: v for k, v in unsure.items() if k not in by_clear}

    def all_fields(self, c):
        """{other build's field: this build's} for every field of `c`'s pair that has one, real fields first: the named ones by
        name, the others by type (same-typed ones in any order). Used to carry recorded packets over (port_captures.py)."""
        p = self.pairs[c]
        A, B, named = self.cur.fields[c], self.prev.fields[p], self.prev.entry(p).get("fields", {})
        fields, unsure = self.fields(c)
        here = {n: fs[0] for n, fs in unsure.items()} | {n: f for f, n in fields.items()} | {n: f for f, n in self.cur.entry(c).get("fields", {}).items()}
        out, taken = {}, set()
        for b in sorted(B, key=lambda b: self.prev.is_real(p, b.name) is False):
            f = here.get(named.get(b.name))
            if f and f not in taken:
                out[b.name] = f; taken.add(f)
        best = sorted(((self.prev.is_real(p, b.name) is not False, self.cur.is_real(c, a.name) is not False, self.alike(a, b), -i, -j)
                       for i, a in enumerate(A) for j, b in enumerate(B)), reverse=True)
        for _, _, w, i, j in best:
            a, b = A[-i].name, B[-j].name
            if w > 0 and a not in taken and b not in out:
                out[b] = a; taken.add(a)
        return out

    def _oneof_of(self, b, A, member):
        hits = [a for a in A if a.name in member and self.alike(a, b) >= 1]
        return member[hits[0].name] if len(hits) == 1 else None
