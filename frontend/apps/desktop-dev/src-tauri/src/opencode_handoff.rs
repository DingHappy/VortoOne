use std::{
    fs::{self, DirBuilder, OpenOptions},
    io::{self, Write},
    os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt},
    path::{Component, Path, PathBuf},
    process::Command,
};
use tauri::{Manager, Url};

use crate::{backend, places, LiveAddress, LIVE};

const TERMINAL_PATH: &str = "/settings/native-open-opencode/";
const DESKTOP_PATH: &str = "/settings/native-open-opencode-desktop/";
const DESKTOP_APP: &str = "/Applications/OpenCode.app";
const DESKTOP_PLIST: &str = "/Applications/OpenCode.app/Contents/Info.plist";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Handoff {
    Terminal,
    Desktop,
}

impl Handoff {
    fn from_path(path: &str) -> Option<(Self, &str)> {
        if let Some(rest) = path.strip_prefix(DESKTOP_PATH) {
            return Some((Self::Desktop, rest));
        }
        path.strip_prefix(TERMINAL_PATH)
            .map(|rest| (Self::Terminal, rest))
    }
}

pub fn is_handoff_path(path: &str) -> bool {
    Handoff::from_path(path).is_some()
}

pub fn desktop_available() -> bool {
    let Ok(output) = Command::new("/usr/bin/plutil")
        .args(["-convert", "json", "-o", "-", DESKTOP_PLIST])
        .output()
    else {
        return false;
    };
    output.status.success() && supports_project_handoff(&output.stdout)
}

fn supports_project_handoff(info: &[u8]) -> bool {
    let Ok(bundle) = serde_json::from_slice::<serde_json::Value>(info) else {
        return false;
    };
    // Open Project selects the existing directory's session in the tested 1.4.6
    // layout. Other versions require separate verification of that behavior.
    bundle["CFBundleIdentifier"].as_str() == Some("ai.opencode.desktop")
        && bundle["CFBundleShortVersionString"].as_str() == Some("1.4.6")
}

pub fn open(app: &tauri::AppHandle, target: &Url) {
    let Some(port) = app.state::<backend::Backend>().local_port() else {
        return;
    };
    let managed = backend::origin(port);
    let Some(live) = app.get_webview_window(LIVE) else {
        return;
    };
    let Ok(source) = live.url() else {
        return;
    };
    let Some((org, session, native, handoff)) = session_navigation(
        &source,
        target,
        &app.state::<LiveAddress>().origin(),
        &managed,
    ) else {
        return;
    };
    let Ok(data) = app.path().app_data_dir() else {
        return;
    };
    let Ok(token) = fs::read_to_string(data.join(places::OWNER_KEY_FILE)) else {
        return;
    };
    let token = token.trim();
    if token.len() != 64 || !token.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return;
    }
    let Some(cwd) = backend::ready_opencode_session(
        port,
        token,
        org,
        session,
        native,
        handoff == Handoff::Desktop,
    )
    .and_then(|cwd| managed_cwd(&data, &cwd, session)) else {
        return;
    };
    let opened = match handoff {
        Handoff::Terminal => open_in_terminal(&data, &cwd, native),
        Handoff::Desktop => open_in_desktop(&cwd),
    };
    if let Err(error) = opened {
        eprintln!("无法在 OpenCode 中打开会话: {error}");
    }
}

fn session_navigation<'a>(
    source: &'a Url,
    target: &'a Url,
    live_origin: &str,
    managed_origin: &str,
) -> Option<(&'a str, &'a str, &'a str, Handoff)> {
    if !places::is_loopback(managed_origin)
        || live_origin != managed_origin
        || [source, target].into_iter().any(|url| {
            !url.username().is_empty()
                || url.password().is_some()
                || url.fragment().is_some()
                || places::origin(url.as_str()).as_deref() != Some(managed_origin)
        })
        || target.query().is_some()
    {
        return None;
    }

    let org = source
        .path()
        .strip_prefix("/org/")?
        .strip_suffix("/codex-sessions")?;
    let (handoff, path) = Handoff::from_path(target.path())?;
    let (session, native) = path.split_once('/')?;
    let native_suffix = native.strip_prefix("ses_")?;
    if !uuid(org)
        || !uuid(session)
        || !(1..=124).contains(&native_suffix.len())
        || !native_suffix
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric())
    {
        return None;
    }

    let exact_query = |key: &str, value: &str| {
        let mut matching = source
            .query_pairs()
            .filter(|(name, _)| name.as_ref() == key);
        matching
            .next()
            .is_some_and(|(_, actual)| actual.as_ref() == value)
            && matching.next().is_none()
    };
    (exact_query("backend", "opencode") && exact_query("sessionId", session))
        .then_some((org, session, native, handoff))
}

fn uuid(value: &str) -> bool {
    value.len() == 36
        && value.bytes().enumerate().all(|(index, byte)| match index {
            8 | 13 | 18 | 23 => byte == b'-',
            _ => lower_hex(byte),
        })
}

fn lower_hex(byte: u8) -> bool {
    matches!(byte, b'0'..=b'9' | b'a'..=b'f')
}

fn managed_cwd(data: &Path, cwd: &Path, session: &str) -> Option<PathBuf> {
    let data_root = data.canonicalize().ok()?;
    let relative = cwd
        .strip_prefix(data)
        .or_else(|_| cwd.strip_prefix(&data_root))
        .ok()?;
    let segments = relative.components().collect::<Vec<_>>();
    let [Component::Normal(home), Component::Normal(vorto), Component::Normal(opencode), Component::Normal(binding), Component::Normal(sessions), Component::Normal(id), Component::Normal(chat)] =
        segments.as_slice()
    else {
        return None;
    };
    let binding = binding.to_str()?;
    if *home != "home"
        || *vorto != ".vortoone"
        || *opencode != "personal-opencode"
        || binding.len() != 32
        || !binding.bytes().all(lower_hex)
        || *sessions != "sessions"
        || *id != session
        || *chat != "chat"
    {
        return None;
    }
    let canonical = cwd.canonicalize().ok()?;
    (canonical == data_root.join(relative) && canonical.is_dir()).then_some(canonical)
}

fn desktop_project_link(cwd: &Path) -> io::Result<Url> {
    let cwd = cwd
        .to_str()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "工作目录无效"))?;
    let mut link = Url::parse("opencode://open-project").expect("fixed OpenCode project link");
    link.query_pairs_mut().append_pair("directory", cwd);
    Ok(link)
}

fn open_in_desktop(cwd: &Path) -> io::Result<()> {
    if !desktop_available() {
        return Err(io::Error::new(
            io::ErrorKind::NotFound,
            "本机 OpenCode 桌面版暂不支持此会话交接",
        ));
    }
    let link = desktop_project_link(cwd)?;
    let status = Command::new("/usr/bin/open")
        .args(["-a", DESKTOP_APP, link.as_str()])
        .status()?;
    if status.success() {
        Ok(())
    } else {
        Err(io::Error::other("OpenCode 桌面版没有打开会话"))
    }
}

fn find_opencode_in(candidates: &[PathBuf]) -> Option<PathBuf> {
    candidates.iter().find(|path| {
        fs::metadata(path)
            .is_ok_and(|meta| meta.is_file() && meta.permissions().mode() & 0o111 != 0)
    }).cloned()
}

fn find_opencode_cli(home: Option<&Path>) -> Option<PathBuf> {
    let mut candidates = vec![
        PathBuf::from("/opt/homebrew/bin/opencode"),
        PathBuf::from("/usr/local/bin/opencode"),
    ];
    if let Some(home) = home {
        candidates.push(home.join(".opencode/bin/opencode"));
        candidates.push(home.join(".local/bin/opencode"));
    }
    find_opencode_in(&candidates)
}

fn open_in_terminal(data: &Path, cwd: &Path, native: &str) -> io::Result<()> {
    let executable = find_opencode_cli(places::home_dir().as_deref())
        .ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, "找不到 OpenCode CLI"))?;
    let executable = executable
        .to_str()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "OpenCode CLI 路径无效"))?;
    let cwd = cwd
        .to_str()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "工作目录无效"))?;
    let mut nonce = [0; 16];
    getrandom::fill(&mut nonce).map_err(|error| io::Error::other(error.to_string()))?;
    let nonce: String = nonce.iter().map(|byte| format!("{byte:02x}")).collect();
    let launch_dir = data.join(format!("opencode-open-{nonce}"));
    let quoted_dir = shell_word(
        launch_dir
            .to_str()
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "启动目录无效"))?,
    );
    let script = launch_dir.join("OpenCode.command");
    DirBuilder::new().mode(0o700).create(&launch_dir)?;

    // Terminal opens executable .command documents without an Apple Events permission prompt.
    // Run only the selected session and keep the user's normal OpenCode configuration.
    let result = (|| {
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o700)
            .open(&script)?;
        let cwd = shell_word(cwd);
        let executable = shell_word(executable);
        let native = shell_word(native);
        writeln!(file, "#!/bin/sh\n/bin/rm -f -- \"$0\"\n/bin/rmdir -- {quoted_dir} 2>/dev/null || :\ncd {cwd} || exit 1\nexec {executable} {cwd} --session {native}")?;
        drop(file);
        let status = Command::new("/usr/bin/open")
            .args(["-a", "/System/Applications/Utilities/Terminal.app"])
            .arg(&script)
            .status()?;
        if status.success() {
            Ok(())
        } else {
            Err(io::Error::other("终端没有打开会话"))
        }
    })();
    if result.is_err() {
        let _ = fs::remove_file(&script);
        let _ = fs::remove_dir(&launch_dir);
    }
    result
}

fn shell_word(word: &str) -> String {
    format!("'{}'", word.replace('\'', "'\"'\"'"))
}

#[cfg(test)]
mod tests {
    use super::*;

    const ORIGIN: &str = "http://127.0.0.1:4321";
    const ORG: &str = "00000000-0000-0000-0000-000000000001";
    const SESSION: &str = "00000000-0000-0000-0000-000000000002";
    const OTHER: &str = "00000000-0000-0000-0000-000000000003";
    const NATIVE: &str = "ses_12aB34cD";

    #[test]
    fn native_open_requires_the_selected_opencode_session_on_this_runtime() {
        let manager = format!("{ORIGIN}/org/{ORG}/codex-sessions");
        let selected: Url = format!("{manager}?backend=opencode&sessionId={SESSION}")
            .parse()
            .unwrap();
        let handoff = format!("{ORIGIN}{TERMINAL_PATH}{SESSION}/{NATIVE}");
        let target: Url = handoff.parse().unwrap();
        assert_eq!(
            session_navigation(&selected, &target, ORIGIN, ORIGIN),
            Some((ORG, SESSION, NATIVE, Handoff::Terminal))
        );
        let desktop: Url = format!("{ORIGIN}{DESKTOP_PATH}{SESSION}/{NATIVE}")
            .parse()
            .unwrap();
        assert_eq!(
            session_navigation(&selected, &desktop, ORIGIN, ORIGIN),
            Some((ORG, SESSION, NATIVE, Handoff::Desktop))
        );

        for wrong in [
            format!("{manager}?backend=codex&sessionId={SESSION}"),
            format!("{manager}?backend=opencode&sessionId={OTHER}"),
            format!("{manager}?backend=opencode&sessionId={SESSION}&sessionId={OTHER}"),
            format!("{manager}?backend=opencode&backend=codex&sessionId={SESSION}"),
            format!("{ORIGIN}/org/{ORG}/home?backend=opencode&sessionId={SESSION}"),
        ] {
            assert!(session_navigation(&wrong.parse().unwrap(), &target, ORIGIN, ORIGIN).is_none());
        }
        for wrong in [
            format!("{handoff}?extra=true"),
            format!("{handoff}#extra"),
            format!("{handoff}/extra"),
            format!("{ORIGIN}{TERMINAL_PATH}{SESSION}/ses_abc%2Fdef"),
            format!("https://example.com{TERMINAL_PATH}{SESSION}/{NATIVE}"),
            format!("{ORIGIN}{DESKTOP_PATH}{OTHER}/{NATIVE}"),
            format!("{ORIGIN}{DESKTOP_PATH}{SESSION}/{NATIVE}?directory=/tmp"),
        ] {
            assert!(
                session_navigation(&selected, &wrong.parse().unwrap(), ORIGIN, ORIGIN).is_none()
            );
        }
        assert!(session_navigation(&selected, &target, "http://127.0.0.1:4322", ORIGIN).is_none());
    }

    #[test]
    fn desktop_project_link_encodes_the_managed_directory() {
        let cwd = "/Users/example/Library/Application Support/聊天#1 & 100%/chat";
        let link = desktop_project_link(Path::new(cwd)).unwrap();
        assert_eq!(link.scheme(), "opencode");
        assert_eq!(link.host_str(), Some("open-project"));
        assert_eq!(link.fragment(), None);
        assert_eq!(
            link.query_pairs().into_owned().collect::<Vec<_>>(),
            vec![("directory".into(), cwd.into())]
        );
    }

    #[test]
    fn desktop_discovery_is_limited_to_the_verified_bundle() {
        assert!(supports_project_handoff(
            br#"{
          "CFBundleIdentifier":"ai.opencode.desktop",
          "CFBundleShortVersionString":"1.4.6"
        }"#
        ));
        assert!(!supports_project_handoff(
            br#"{
          "CFBundleIdentifier":"ai.opencode.desktop",
          "CFBundleShortVersionString":"2.4.2"
        }"#
        ));
        assert!(!supports_project_handoff(
            br#"{
          "CFBundleIdentifier":"example.invalid",
          "CFBundleShortVersionString":"1.4.6"
        }"#
        ));
    }

    #[test]
    fn native_open_only_resolves_the_managed_chat_directory() {
        let mut random = [0; 16];
        getrandom::fill(&mut random).unwrap();
        let data = std::env::temp_dir().join(format!(
            "vortoone-opencode-test-{:x}",
            u128::from_ne_bytes(random)
        ));
        let outside = data.join("outside");
        let root =
            data.join("home/.vortoone/personal-opencode/1ab234cd1ab234cd1ab234cd1ab234cd/sessions");
        let cwd = root.join(SESSION).join("chat");
        let redirect = root.join(OTHER).join("chat");
        fs::create_dir(&data).unwrap();
        fs::create_dir(&outside).unwrap();
        fs::create_dir_all(&cwd).unwrap();
        fs::create_dir_all(redirect.parent().unwrap()).unwrap();
        std::os::unix::fs::symlink(&outside, &redirect).unwrap();

        let approved = managed_cwd(&data, &cwd, SESSION);
        let wrong_session = managed_cwd(&data, &cwd, OTHER);
        let symlink = managed_cwd(&data, &redirect, OTHER);
        let canonical = cwd.canonicalize().unwrap();
        fs::remove_dir_all(&data).unwrap();

        assert_eq!(approved, Some(canonical));
        assert_eq!(wrong_session, None);
        assert_eq!(symlink, None);
    }

    #[test]
    fn terminal_arguments_quote_the_entire_word() {
        assert_eq!(shell_word("x y'$(z)"), "'x y'\"'\"'$(z)'");
    }

    #[test]
    fn opencode_cli_discovery_includes_user_opencode_bin_when_executable() {
        let mut random = [0; 16];
        getrandom::fill(&mut random).unwrap();
        let home = std::env::temp_dir().join(format!(
            "vortoone-opencode-home-{:x}",
            u128::from_ne_bytes(random)
        ));
        let bin_dir = home.join(".opencode/bin");
        fs::create_dir_all(&bin_dir).unwrap();
        let cli = bin_dir.join("opencode");
        OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o755)
            .open(&cli)
            .unwrap();
        let found = find_opencode_in(&[home.join(".opencode/bin/opencode")]);
        let found_non_exec = {
            let non_exec = bin_dir.join("opencode-nonexec");
            OpenOptions::new()
                .write(true)
                .create_new(true)
                .mode(0o644)
                .open(&non_exec)
                .unwrap();
            find_opencode_in(&[non_exec])
        };
        let _ = fs::remove_dir_all(&home);
        assert_eq!(found, Some(cli));
        assert_eq!(found_non_exec, None);
    }
}
