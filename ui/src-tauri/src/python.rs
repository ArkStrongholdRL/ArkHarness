//! Finds the program folder and runs tools/desktop.py in it.

use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use serde_json::Value;

const RUNTIMES: &[&str] = if cfg!(windows) {
    &["runtime/python.exe", ".venv/Scripts/python.exe"]
} else {
    &["runtime/bin/python3.12", ".venv/bin/python"]
};

/// The nearest folder above this program that holds harness/, or the app/ folder beside a macOS bundle.
pub fn root() -> Result<PathBuf, String> {
    let exe = std::env::current_exe().and_then(|p| p.canonicalize()).map_err(|e| e.to_string())?;
    exe.ancestors()
        .flat_map(|dir| [dir.to_path_buf(), dir.join("app")])
        .find(|dir| dir.join("harness/live.py").is_file())
        .ok_or_else(|| "找不到程序文件，请重新解压完整的安装包。".into())
}

pub fn command(args: &[&str]) -> Result<Command, String> {
    let root = root()?;
    let python = RUNTIMES
        .iter()
        .map(|name| root.join(name))
        .find(|path| path.is_file())
        .ok_or("找不到 Python。发行包请重新解压，源码请先运行 uv run tools/setup_workspace.py。")?;
    let mut command = Command::new(&python);
    command
        .args(["-B", "-X", "utf8", "-u", "-m", "tools.desktop"])
        .args(args)
        .current_dir(&root)
        .env("PATH", search_path(&python))
        .env_remove("ARK_HARNESS_CONFIG")
        .env_remove("PYTHONHOME")
        .env_remove("PYTHONPATH")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    hidden(&mut command);
    Ok(command)
}

/// Keeps Windows from opening a console window for a child process.
pub fn hidden(command: &mut Command) -> &mut Command {
    #[cfg(windows)]
    std::os::windows::process::CommandExt::creation_flags(command, 0x0800_0000); // CREATE_NO_WINDOW
    command
}

fn search_path(python: &Path) -> std::ffi::OsString {
    let inherited = std::env::var_os("PATH").unwrap_or_default();
    let folders = python.parent().map(Path::to_path_buf).into_iter().chain(std::env::split_paths(&inherited));
    std::env::join_paths(folders).unwrap_or(inherited)
}

/// Runs one short command and returns the JSON it prints.
pub fn query(args: &[&str], input: Option<Value>) -> Result<Value, String> {
    let mut child = command(args)?.spawn().map_err(|e| format!("无法启动 Python：{e}"))?;
    let mut stdin = child.stdin.take().unwrap();
    if let Some(input) = input {
        writeln!(stdin, "{input}").map_err(|e| e.to_string())?;
    }
    drop(stdin);
    let output = child.wait_with_output().map_err(|e| e.to_string())?;
    if !output.status.success() {
        let error = String::from_utf8_lossy(&output.stderr);
        return Err(error.trim().lines().last().unwrap_or("Python 异常退出").to_owned());
    }
    serde_json::from_slice(&output.stdout).map_err(|e| e.to_string())
}
