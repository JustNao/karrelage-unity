//! Named fields the pack could not tell from a decoy. The game's obfuscator adds fake fields to its messages, redrawn at
//! every update and never set by the server: when several fields of one type could be the named one, names.json gives the
//! others as its `twins`, and the one that is set is the real one. Its value is moved to the named field once decoded, so
//! that modules only know that one.
use prost_reflect::{DescriptorPool, DynamicMessage, FieldDescriptor, Kind, MessageDescriptor, ReflectMessage, Value as PbValue};
use serde_json::Value;
use std::collections::{HashMap, HashSet};

#[derive(Default)]
pub struct Twins {
    /// message -> [(named field, its twins)]
    of: HashMap<String, Vec<(FieldDescriptor, Vec<FieldDescriptor>)>>,
    /// messages with twins somewhere under them (themselves included): the others are not walked
    above: HashSet<String>,
}

impl Twins {
    /// `names` = names.json.
    pub fn new(pool: &DescriptorPool, names: &Value) -> Self {
        let mut t = Twins::default();
        for (msg, e) in names.as_object().into_iter().flatten() {
            let Some(md) = pool.get_message_by_name(msg) else { continue };
            for (field, f) in e["fields"].as_object().into_iter().flatten() {
                let twins: Vec<FieldDescriptor> = f["twins"].as_array().into_iter().flatten().filter_map(|x| md.get_field_by_name(x.as_str()?)).collect();
                if let Some(fd) = md.get_field_by_name(field).filter(|_| !twins.is_empty()) {
                    t.of.entry(msg.clone()).or_default().push((fd, twins));
                }
            }
        }
        // who holds whom, followed upwards from the messages with twins
        let mut holders: HashMap<String, Vec<String>> = HashMap::new();
        for md in pool.all_messages() {
            for sub in md.fields().filter_map(|f| message_of(&f)) {
                holders.entry(sub.full_name().to_string()).or_default().push(md.full_name().to_string());
            }
        }
        let mut todo: Vec<String> = t.of.keys().cloned().collect();
        while let Some(m) = todo.pop() {
            if t.above.insert(m.clone()) {
                todo.extend(holders.get(&m).into_iter().flatten().cloned());
            }
        }
        t
    }

    pub fn settle(&self, m: &mut DynamicMessage) {
        let md = m.descriptor();
        if !self.above.contains(md.full_name()) {
            return;
        }
        let nested: Vec<FieldDescriptor> =
            md.fields().filter(|f| m.has_field(f) && message_of(f).is_some_and(|s| self.above.contains(s.full_name()))).collect();
        for f in nested {
            match m.get_field_mut(&f) {
                PbValue::Message(x) => self.settle(x),
                PbValue::List(l) => l.iter_mut().filter_map(PbValue::as_message_mut).for_each(|x| self.settle(x)),
                PbValue::Map(v) => v.values_mut().filter_map(PbValue::as_message_mut).for_each(|x| self.settle(x)),
                _ => {}
            }
        }
        for (field, twins) in self.of.get(md.full_name()).into_iter().flatten() {
            if let Some(set) = twins.iter().find(|t| m.has_field(t)).filter(|_| !m.has_field(field)) {
                let v = m.get_field(set).into_owned();
                m.clear_field(set);
                m.set_field(field, v);
            }
        }
    }
}

/// Message type a field leads to (a map: the entry message, which holds the value's).
fn message_of(f: &FieldDescriptor) -> Option<MessageDescriptor> {
    match f.kind() {
        Kind::Message(m) => Some(m),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use prost_reflect::prost_types::{
        field_descriptor_proto::{Label, Type},
        DescriptorProto, FieldDescriptorProto, FileDescriptorProto, FileDescriptorSet,
    };
    use serde_json::json;

    #[test]
    fn the_set_field_takes_the_name() {
        let field = |name: &str, number: i32, kind: Type, of: Option<&str>| FieldDescriptorProto {
            name: Some(name.into()),
            number: Some(number),
            label: Some(if of.is_some() { Label::Repeated } else { Label::Optional } as i32),
            r#type: Some(kind as i32),
            type_name: of.map(Into::into),
            ..Default::default()
        };
        let msg = |name: &str, field: Vec<FieldDescriptorProto>| DescriptorProto { name: Some(name.into()), field, ..Default::default() };
        let file = FileDescriptorProto {
            name: Some("t.proto".into()),
            syntax: Some("proto3".into()),
            message_type: vec![
                msg("abc", vec![field("xa", 1, Type::Int32, None), field("xb", 2, Type::Int32, None), field("xc", 3, Type::Int32, None)]),
                msg("top", vec![field("l", 1, Type::Message, Some(".abc"))]),
            ],
            ..Default::default()
        };
        let pool = DescriptorPool::from_file_descriptor_set(FileDescriptorSet { file: vec![file] }).unwrap();
        let twins = Twins::new(&pool, &json!({"abc": {"fields": {"xa": {"name": "object_uid", "twins": ["xb"]}, "xc": {"name": "count"}}}}));
        // top { l: abc { xb: 7 }, l: abc { xa: 5, xb: 9 } }
        let mut m = DynamicMessage::decode(pool.get_message_by_name("top").unwrap(), &[10u8, 2, 16, 7, 10, 4, 8, 5, 16, 9][..]).unwrap();
        twins.settle(&mut m);
        let get = |i: usize, f: &str| crate::util::int(m.get_field_by_name("l").unwrap().as_list().unwrap()[i].as_message().unwrap(), f);
        assert_eq!((get(0, "xa"), get(0, "xb")), (7, 0), "the twin that is set is the named field");
        assert_eq!((get(1, "xa"), get(1, "xb")), (5, 9), "both set: nothing moves");
    }
}
