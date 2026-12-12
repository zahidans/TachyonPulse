use std::collections::BTreeMap;

#[derive(Debug, Clone, PartialEq)]
pub struct FlameNode {
    pub name: String,
    pub value: u64,
    pub baseline_value: u64,
    pub delta: i64,
    pub delta_pct: f64,
    pub children: BTreeMap<String, FlameNode>,
}

impl FlameNode {
    pub fn new(name: impl Into<String>) -> Self {
        Self {
            name: name.into(),
            value: 0,
            baseline_value: 0,
            delta: 0,
            delta_pct: 0.0,
            children: BTreeMap::new(),
        }
    }

    pub fn insert_stack(&mut self, frames: &[&str], target_count: u64, baseline_count: u64) {
        self.value += target_count;
        self.baseline_value += baseline_count;
        if let Some((first, rest)) = frames.split_first() {
            let child = self
                .children
                .entry((*first).to_string())
                .or_insert_with(|| FlameNode::new(*first));
            child.insert_stack(rest, target_count, baseline_count);
        }
    }

    pub fn finalize_deltas(&mut self) {
        self.delta = self.value as i64 - self.baseline_value as i64;
        self.delta_pct = if self.baseline_value == 0 {
            if self.value > 0 {
                100.0
            } else {
                0.0
            }
        } else {
            ((self.delta as f64) / (self.baseline_value as f64)) * 100.0
        };
        for child in self.children.values_mut() {
            child.finalize_deltas();
        }
    }

    pub fn to_json(&self) -> String {
        let mut out = String::with_capacity(256);
        self.write_json(&mut out);
        out
    }

    fn write_json(&self, out: &mut String) {
        out.push_str("{\"name\":\"");
        push_escaped(out, &self.name);
        out.push_str(&format!(
            "\",\"value\":{},\"baseline_value\":{},\"delta\":{},\"delta_pct\":{:.2},\"children\":[",
            self.value, self.baseline_value, self.delta, self.delta_pct
        ));
        let mut sorted: Vec<&FlameNode> = self.children.values().collect();
        sorted.sort_by(|a, b| b.value.cmp(&a.value).then_with(|| a.name.cmp(&b.name)));
        for (idx, child) in sorted.iter().enumerate() {
            if idx > 0 {
                out.push(',');
            }
            child.write_json(out);
        }
        out.push_str("]}");
    }
}

fn push_escaped(out: &mut String, s: &str) {
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c => out.push(c),
        }
    }
}

pub fn parse_folded(input: &str) -> BTreeMap<String, u64> {
    let mut map = BTreeMap::new();
    for raw_line in input.lines() {
        let line = raw_line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if let Some((stack, count_str)) = line.rsplit_once(' ') {
            if let Ok(count) = count_str.trim().parse::<u64>() {
                if count > 0 {
                    *map.entry(stack.to_string()).or_insert(0) += count;
                }
            }
        }
    }
    map
}

pub fn compile_flamegraph(folded_text: &str) -> FlameNode {
    let counts = parse_folded(folded_text);
    let mut root = FlameNode::new("root");
    for (stack, count) in &counts {
        let frames: Vec<&str> = stack.split(';').filter(|s| !s.is_empty()).collect();
        root.insert_stack(&frames, *count, *count);
    }
    root.finalize_deltas();
    root
}

pub fn compile_differential(baseline_text: &str, target_text: &str) -> FlameNode {
    let baseline = parse_folded(baseline_text);
    let target = parse_folded(target_text);

    let baseline_total: u64 = baseline.values().sum();
    let target_total: u64 = target.values().sum();

    // Normalize baseline counts to target sample scale when both are non-empty
    // so differential delta reflects share/CPU shifts even across different durations.
    let scale = if baseline_total > 0 && target_total > 0 {
        (target_total as f64) / (baseline_total as f64)
    } else {
        1.0
    };

    let mut all_stacks: BTreeMap<&str, (u64, u64)> = BTreeMap::new();
    for (k, v) in &baseline {
        let scaled_base = ((*v as f64) * scale).round() as u64;
        all_stacks.entry(k.as_str()).or_insert((0, 0)).1 += scaled_base;
    }
    for (k, v) in &target {
        all_stacks.entry(k.as_str()).or_insert((0, 0)).0 += *v;
    }

    let mut root = FlameNode::new("root");
    for (stack, (t_count, b_count)) in all_stacks {
        let frames: Vec<&str> = stack.split(';').filter(|s| !s.is_empty()).collect();
        root.insert_stack(&frames, t_count, b_count);
    }
    root.finalize_deltas();
    root
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_differential_regression() {
        let base = "tid:1;main;fast_fn 80\ntid:1;main;json.loads 20\n";
        let target = "tid:1;main;fast_fn 30\ntid:1;main;json.loads 70\n";
        let diff = compile_differential(base, target);
        assert_eq!(diff.value, 100);
        let main_node = &diff.children["tid:1"].children["main"];
        assert_eq!(main_node.children["json.loads"].delta, 50);
        assert_eq!(main_node.children["fast_fn"].delta, -50);
    }
}
