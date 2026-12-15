use std::{
    env,
    io::{self, BufRead, BufReader},
    os::unix::net::UnixStream,
    path::PathBuf,
};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let dir = env::current_exe()?.parent().unwrap().to_owned();
    let plugin = dir.join("anykeys.so");
    if env::args().nth(1).as_deref() == Some("--binding") {
        println!(
            "hl.on(\"hyprland.start\", function() hl.exec_cmd({}) end)",
            serde_json::to_string(&format!(
                "hyprctl plugin load '{}'",
                plugin.display().to_string().replace('\'', "'\\''")
            ))?
        );
        return Ok(());
    }
    let socket = PathBuf::from(env::var("XDG_RUNTIME_DIR")?)
        .join("hypr")
        .join(env::var("HYPRLAND_INSTANCE_SIGNATURE")?)
        .join(".socket2.sock");
    forward(BufReader::new(UnixStream::connect(socket)?), io::stdout()).map_err(Into::into)
}

fn forward(reader: impl BufRead, mut out: impl io::Write) -> io::Result<()> {
    for line in reader.lines() {
        if let Some(id) = line?.strip_prefix("anykeys>>") {
            if let Ok(id) = serde_json::from_str::<String>(id) {
                writeln!(out, "{}", serde_json::to_string(&id)?)?;
            }
        }
    }
    Ok(())
}

#[test]
fn only_forward_valid_rule_ids() {
    let events = b"workspace>>2\nanykeys>>invalid\nanykeys>>\"example\"\n";
    let mut out = Vec::new();
    forward(&events[..], &mut out).unwrap();
    assert_eq!(out, b"\"example\"\n");
}
