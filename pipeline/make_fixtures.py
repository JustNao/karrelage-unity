"""Write fixtures/ for the Rust golden tests: the synthetic AH packet (framed payload) + the python-formatted expected output."""
import json, pathlib, sys
import schema, pbwire

def _v(n):
    out = bytearray()
    while True:
        b = n & 0x7F; n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _ld(fno, b):
    return _v(fno << 3 | 2) + _v(len(b)) + b


def demo_payload():
    """Built by clear names (bindings.json roles), so that it follows the build."""
    import bindings, game_pb2
    b = bindings.resolve(schema.mapping())[0]
    lst, item, effect = b["ah_list"], b["ah_item"], b["object_effect"]
    m = getattr(game_pb2, lst["message"])()
    named = {v["name"]: f for f, v in schema.mapping()[schema_name(m, lst["items"], item["effects"])]["fields"].items() if v.get("name")}
    dice = [f.name for f in m.DESCRIPTOR.fields_by_name[lst["items"]].message_type.fields_by_name[item["effects"]].message_type
            .fields_by_name[named["dice"]].message_type.fields][:2]
    for uid, prices, effs in ((111111, [500, 4000, 0, 0], [(118, 12), (125, 40), (985, "Bob"), (2825, 0)]), (222222, [700, 0, 0, 0], [(112, None)])):
        it = getattr(m, lst["items"]).add()
        for f, v in zip(item["ints"], (uid, 6, 44)): setattr(it, f, v)
        getattr(it, item["prices"]).extend(prices)
        for a, v in effs:
            e = getattr(it, item["effects"]).add(); setattr(e, effect["action"][0], a)
            if v is None:
                for f, x in zip(dice, (2, 6)): setattr(getattr(e, named["dice"]), f, x)
            else:
                # the value oneof's only string / first plain int
                kind = type(v)
                f = next(f for f in e.DESCRIPTOR.oneofs_by_name[effect["oneof"]].fields if isinstance(f.default_value, kind) and not f.message_type)
                setattr(e, f.name, v)
    for f, v in zip(lst["ints"], (44, 6)): setattr(m, f, v)
    any_ = _ld(1, b"type.ankama.com/" + lst["message"].encode()) + _ld(2, m.SerializeToString())
    return _ld(3, _ld(1, any_))


def schema_name(m, *path):
    """Full name of the message type reached from `m` through the fields `path`."""
    d = m.DESCRIPTOR
    for f in path:
        d = d.fields_by_name[f].message_type
    return d.full_name


root = pathlib.Path(__file__).resolve().parent.parent
fx = root / "fixtures"
fx.mkdir(exist_ok=True)
payload = demo_payload()
(fx / "ah_demo.bin").write_bytes(payload)
env = pbwire.parse_envelope(payload)
info = schema.describe(env["type_url"].rsplit("/", 1)[-1], env["value"])
(fx / "ah_demo.expected.json").write_text(json.dumps({"name": info["name"], "fmt": info["fmt"]}, ensure_ascii=False, indent=1), encoding="utf-8")
print("ok", len(payload))
