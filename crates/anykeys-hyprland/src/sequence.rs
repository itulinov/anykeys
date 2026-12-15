use super::*;
use std::collections::{HashMap, HashSet};
use std::time::{Duration, Instant};

// Hyprland reports evdev codes before XKB translation.
pub fn physical(code: u32) -> Option<String> {
    let c = match code {
        2..=11 => b"1234567890"[(code - 2) as usize],
        16..=25 => b"QWERTYUIOP"[(code - 16) as usize],
        30..=38 => b"ASDFGHJKL"[(code - 30) as usize],
        44..=50 => b"ZXCVBNM"[(code - 44) as usize],
        _ => return None,
    };
    anykeys_core::physical_key(c as char)
}

#[derive(Default)]
struct Node {
    children: HashMap<String, usize>,
    rule: Option<usize>,
}

struct Capture {
    node: usize,
    held: HashSet<String>,
    hard: Instant,
    deadline: Instant,
}

#[derive(Default)]
pub struct Recognizer {
    nodes: Vec<Node>,
    rules: Vec<Rule>,
    timeout: Duration,
    capture: Option<Capture>,
}

impl Recognizer {
    pub(super) fn has_active_rules(&self) -> bool {
        !self.rules.is_empty()
    }

    pub(super) fn accepts(&self, key: &str) -> bool {
        self.capture.as_ref().is_some_and(|c| {
            c.held.contains(key)
                || (!c.held.contains("KEY_LEADER") && self.nodes[c.node].children.contains_key(key))
        })
    }

    pub(super) fn hold_modifiers(&mut self) {
        if let Some(capture) = &mut self.capture {
            capture.held.insert("KEY_MODIFIERS".into());
        }
    }

    pub(super) fn hard_deadline(&self) -> Option<Instant> {
        self.capture.as_ref().map(|c| c.hard)
    }

    pub fn deadline(&self) -> Option<Instant> {
        self.capture.as_ref().map(|c| c.deadline)
    }

    pub fn expire(&mut self, now: Instant) {
        if self.deadline().is_some_and(|end| now >= end) {
            self.capture = None;
        }
    }

    // Leader denotes activation. The adapter sends KEY_LEADER on release.
    pub(super) fn at(&mut self, event: Input<'_>, now: Instant) -> Decision<'_> {
        self.expire(now);
        if matches!(event, Input::Leader) && self.capture.is_none() && self.has_active_rules() {
            let hard = now + Duration::from_secs(10);
            self.capture = Some(Capture {
                node: 0,
                held: HashSet::from(["KEY_LEADER".into()]),
                hard,
                deadline: hard,
            });
            return Decision::Consume;
        }
        let Some(c) = &mut self.capture else {
            return Decision::PassThrough;
        };
        match event {
            Input::Cancel => self.capture = None,
            Input::Leader => (),
            Input::Release(key) => {
                if c.held.remove(key) && key == "KEY_LEADER" {
                    c.deadline = c.hard.min(now + self.timeout);
                }
                if c.held.is_empty() {
                    if let Some(i) = self.nodes[c.node].rule {
                        self.capture = None;
                        return Decision::Execute(&self.rules[i]);
                    }
                }
            }
            Input::Press(key) => {
                if c.held.contains(key) {
                    return Decision::Consume;
                }
                if let Some(&next) = self.nodes[c.node]
                    .children
                    .get(key)
                    .filter(|_| !c.held.contains("KEY_LEADER"))
                {
                    c.held.insert(key.into());
                    c.node = next;
                    c.deadline = if self.nodes[next].rule.is_some() {
                        c.hard
                    } else {
                        c.hard.min(now + self.timeout)
                    };
                } else {
                    self.capture = None;
                }
            }
        }
        Decision::Consume
    }
}

impl KeyHandler for Recognizer {
    fn apply(&mut self, config: Config) -> Result<(), String> {
        anykeys_core::validate(&config)?;
        let mut nodes = vec![Node::default()];
        let rules: Vec<_> = config
            .rules
            .into_iter()
            .filter(|r| config.enabled && r.enabled)
            .collect();
        for (i, rule) in rules.iter().enumerate() {
            let mut node = 0;
            for key in &rule.sequence {
                let fresh = nodes.len();
                node = *nodes[node].children.entry(key.clone()).or_insert(fresh);
                if node == fresh {
                    nodes.push(Node::default());
                }
            }
            nodes[node].rule = Some(i);
        }
        *self = Self {
            nodes,
            rules,
            timeout: Duration::from_millis(config.timeout_ms.into()),
            capture: None,
        };
        Ok(())
    }

    fn handle(&mut self, event: Input<'_>) -> Decision<'_> {
        self.at(event, Instant::now())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use Input::*;

    fn start(now: Instant) -> Recognizer {
        let mut cfg = anykeys_core::parse(anykeys_core::DEFAULT.as_bytes()).unwrap();
        let mut other = cfg.rules[0].clone();
        other.id = "custom".into();
        other.sequence[1] = "KEY_0".into();
        cfg.rules.push(other);
        let mut keys = Recognizer::default();
        keys.apply(cfg).unwrap();
        keys.at(Leader, now);
        keys.at(Release("KEY_LEADER"), now);
        keys
    }

    #[test]
    fn shared_prefix_overlap_and_repeat() {
        let now = Instant::now();
        for (code, id) in [(50, "example"), (11, "custom")] {
            let mut keys = start(now);
            let w = physical(17).unwrap();
            let last = physical(code).unwrap();
            for event in [
                Press(&w),
                Press(&w),
                Press(&last),
                Press(&last),
                Release(&last),
            ] {
                assert!(matches!(keys.at(event, now), Decision::Consume));
            }
            assert!(matches!(keys.at(Release(&w),now),Decision::Execute(r) if r.id==id));
            assert!(matches!(keys.at(Release(&w), now), Decision::PassThrough));
        }
    }

    #[test]
    fn cancel_restores_input() {
        let now = Instant::now();
        for event in [
            Cancel,
            Press("KEY_ESC"),
            Press("KEY_UNKNOWN"),
            Press("KEY_X"),
        ] {
            let mut keys = start(now);
            keys.at(Press("KEY_W"), now);
            keys.at(event, now);
            assert!(matches!(
                keys.at(Press("KEY_M"), now),
                Decision::PassThrough
            ));
        }
    }

    #[test]
    fn step_timeout_resets_and_absolute_limit_survives_match() {
        let now = Instant::now();
        let mut keys = start(now);
        keys.at(Press("KEY_W"), now + Duration::from_secs(1));
        assert_eq!(keys.deadline(), Some(now + Duration::from_secs(3)));
        assert!(matches!(
            keys.at(Press("KEY_M"), now + Duration::from_secs(3)),
            Decision::PassThrough
        ));
        let mut keys = start(now);
        keys.at(Press("KEY_W"), now);
        keys.at(Press("KEY_M"), now);
        keys.expire(now + Duration::from_secs(10));
        assert!(matches!(
            keys.at(Release("KEY_M"), now + Duration::from_secs(11)),
            Decision::PassThrough
        ));
    }

    #[test]
    fn disabled_rules_and_failed_reload() {
        let now = Instant::now();
        let mut keys = start(now);
        let mut cfg = anykeys_core::parse(anykeys_core::DEFAULT.as_bytes()).unwrap();
        cfg.leader = "invalid".into();
        assert!(keys.apply(cfg.clone()).is_err());
        assert!(keys.deadline().is_some());
        cfg.leader = "Ctrl+F9".into();
        cfg.rules[0].enabled = false;
        keys.apply(cfg).unwrap();
        assert!(matches!(keys.at(Leader, now), Decision::PassThrough));
    }
}
