"""pipeline/bindings.json -> this build's obfuscated names (what the app's datapack/bindings.json holds).

bindings.json names every field a role reads by a clear path: "Message.field.field…" = a message by its clear name (unique
in this build), then fields (or a oneof, last) by their clear names, each step but the last going into the field's message
type; a bare "Message" is the message itself. Names come from the final mapping (schema.mapping(): script table, anchors,
previous build, beta, overrides), so a role survives a game update as long as its names do. A field the beta does not
name gets its name in work/overrides.json (carried to the next build by match_protos.py)."""
import json, pathlib, sys

import builds
from match_build import NUMBERED

SRC = pathlib.Path(__file__).with_name("bindings.json")


def _messages(desc):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools" / "pylib"))
    from match_protos import load
    return load(desc)[0]


def resolve(mapping, desc=builds.DESC):
    """(bindings with obfuscated names, [problems]). A role with an unresolved path is left out (the app idles it)."""
    msgs = _messages(desc)
    by_name = {}
    for k, e in mapping.items():
        if e.get("name") and k in msgs:
            by_name.setdefault(e["name"], []).append(k)

    def field(msg, clear):
        """(obf field or oneof, message type it leads to or None)"""
        names = {fk for fk, fv in mapping.get(msg, {}).get("fields", {}).items() if fv.get("name") == clear}
        m = msgs[msg]
        hits = [(f.name, f.type_name.lstrip(".") or None) for f in m.field if f.name in names] + [(o.name, None) for o in m.oneof_decl if o.name in names]
        if len(hits) != 1:
            raise LookupError(f"{clear!r} : {'introuvable' if not hits else 'ambigu'} dans {mapping.get(msg, {}).get('name') or msg}")
        return hits[0]

    def walk(p):
        """(obf message / field / oneof the path ends at, message type it leads to or None)"""
        first, *rest = p.split(".")
        ks = by_name.get(first, [])
        if len(ks) != 1:
            raise LookupError(f"message {first!r} : {'introuvable' if not ks else f'{len(ks)} messages de ce nom'}")
        obf = typ = ks[0]
        for i, seg in enumerate(rest):
            if typ not in msgs:
                raise LookupError(f"{rest[i - 1]!r} n'est pas un message")
            obf, typ = field(typ, seg)
        return obf, typ

    def path(p):
        return walk(p)[0]

    def paths(ps):
        """A list of paths; same-typed fields told apart by value (x_1, x_2…) = as many as this build has."""
        out, done = [], set()
        for p in ps:
            m = NUMBERED.match(p.rpartition(".")[2])
            if not m:
                out.append(path(p)); continue
            head = p.rpartition(".")[0]
            if (head, m.group(1)) in done:
                continue
            done.add((head, m.group(1)))
            msg = walk(head)[1]
            if msg not in msgs:
                raise LookupError(f"{head!r} n'est pas un message")
            nums = sorted(n for v in mapping.get(msg, {}).get("fields", {}).values()
                          if (x := NUMBERED.match(n := v.get("name") or "")) and x.group(1) == m.group(1))
            if not nums:
                raise LookupError(f"{m.group(1)}_N introuvable dans {mapping.get(msg, {}).get('name') or msg}")
            out += [field(msg, n)[0] for n in nums]
        return out

    src = json.loads(SRC.read_text(encoding="utf-8"))
    out, problems = {}, []
    for role, v in src.items():
        if role.startswith("_"):
            continue
        try:
            out[role] = {k: paths(x) if isinstance(x, list) else path(x) for k, x in v.items() if not k.startswith("_")}
        except LookupError as e:
            problems.append(f"{role} : {e}")
    return out, problems


if __name__ == "__main__":
    import schema
    b, problems = resolve(schema.mapping())
    print(json.dumps(b, indent=1))
    for p in problems:
        print("[!]", p)
