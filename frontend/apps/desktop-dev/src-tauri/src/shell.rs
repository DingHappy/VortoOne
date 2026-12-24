//! 首次引导和偏好设置窗口（`frontend/apps/desktop` 的窗口界面，连真外壳那一份）要的宿主能力。
//!
//! 接口照上游桌面端窗口与外壳之间的约定（`host/tauri.ts`），实现是自己写的：参照它的 ADR 0066，
//! 不迁入对方的 Rust。第 1 步只实现「家的列表、首次引导、这台电脑上的服务」用得到的；其余能力（连接的电脑、
//! 刘海、菜单栏、更新）按「没有」回答，窗口里对应的地方不显示。
//!
//! 每个命令先核对调用的窗口：只认随包页面 `shell/index.html` 里标签是 welcome / prefs 的窗口。
//! 主窗口打开的是服务的网页，它调不到这里的任何命令。

use crate::{backend, places, reach};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tauri::{Emitter, Manager, WebviewUrl};

pub const PAGE: &str = "shell/index.html";
const WINDOWS: [&str; 2] = ["welcome", "prefs"];
const KEEP_BACKUPS: usize = 2;

#[derive(Default)]
pub struct ShellState {
    phase: Mutex<String>,
    welcome_mode: Mutex<Option<String>>,
    /// 别处交来、还没被欢迎窗口取走的连接链接（只留最新的一个）
    link: Mutex<Option<String>>,
    /// 新界面「连接电脑」打开的配对链接（家的地址, 配对码），等「连接的电脑」窗口来取（只留最新的一个）
    pair_link: Mutex<Option<(String, String)>>,
    installing: AtomicBool,
    cancel: AtomicBool,
    /// 正在打开或关掉「让别的设备连进来」；人点了不等了。
    reaching: AtomicBool,
    reach_stop: AtomicBool,
    backup_copy_failure: Mutex<Option<String>>,
}

pub fn now_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis() as u64).unwrap_or(0)
}

fn stamp() -> String {
    // 文件名里的时间：秒数够分开，不依赖时区库
    format!("{}", now_ms() / 1000)
}

fn trusted(label: &str, url: &tauri::Url) -> bool {
    WINDOWS.contains(&label) && crate::packaged_page(url, PAGE)
}

fn check(window: &tauri::WebviewWindow) -> Result<(), String> {
    let url = window.url().map_err(|_| "无法核对窗口".to_string())?;
    if trusted(window.label(), &url) { Ok(()) } else { Err("这个窗口不能使用宿主命令".into()) }
}

fn dirs(app: &tauri::AppHandle) -> Result<(PathBuf, PathBuf), String> {
    Ok((app.path().app_config_dir().map_err(|e| e.to_string())?, app.path().app_data_dir().map_err(|e| e.to_string())?))
}

// ── 状态 ────────────────────────────────────────────────────────────────────

fn phase(app: &tauri::AppHandle) -> String {
    let found = app.state::<ShellState>().phase.lock().map(|p| p.clone()).unwrap_or_default();
    if found.is_empty() { "off".into() } else { found }
}

/// 本机服务的阶段变了：记下并告诉所有窗口。
pub fn set_phase(app: &tauri::AppHandle, value: &str) {
    record_phase(app, value);
    notify_status(app);
}

pub fn record_phase(app: &tauri::AppHandle, value: &str) {
    if let Ok(mut slot) = app.state::<ShellState>().phase.lock() {
        *slot = value.to_string();
    }
}

pub fn notify_status(app: &tauri::AppHandle) {
    let gate = app.state::<crate::ConnectionGate>();
    let generation = match gate.intent() {
        Ok(intent) => *intent,
        Err(_) => return,
    };
    let snapshot = status(app);
    let Ok(intent) = gate.intent() else { return; };
    if *intent == generation && snapshot["phase"].as_str() == Some(phase(app).as_str()) {
        let _ = app.emit("local-server://status", snapshot);
    }
}

/// 本机服务起来了（端口可能换了）：改列表里它的地址，当前没选别处时就选它。
pub fn local_started(app: &tauri::AppHandle, port: u16, generation: u64, resumed_deadline: Option<u64>) -> Result<(), String> {
    let (config, data) = dirs(app)?;
    let url = backend::origin(port);
    let mut local = places::read_local(&config, &data);
    if let Some(deadline) = resumed_deadline {
        // Admission already checked the wall clock. Keep the deadline on disk until readiness.
        if !local.release_due_hold(deadline, deadline) { return Err("本机暂停状态已变更。".into()); }
    }
    let mut list = places::read_servers(&config);
    list.local_started(local.url.as_deref(), &url)?;
    local.url = Some(url);
    local.installed = true;
    let reshare = local.public_url.clone().filter(|_| local.reach_port != Some(port));
    places::write_local(&config, &local)?;
    places::write_servers(&config, &list)?;
    if let Some(expected_public) = reshare {
        // 端口换了（上次的被占了）：Tailscale 那边改分享新端口；要人去开 HTTPS 的不在这里等
        let handle = app.clone();
        std::thread::spawn(move || {
            if reach::serve(port, &mut |_| {}, &|| true).is_ok() {
                let Ok((config, data)) = dirs(&handle) else { return };
                let gate = handle.state::<crate::ConnectionGate>();
                let Ok(intent) = gate.intent() else { return; };
                if *intent != generation || handle.state::<backend::Backend>().local_port() != Some(port) { return; }
                let mut local = places::read_local(&config, &data);
                if local.public_url.as_deref() != Some(expected_public.as_str()) { return; }
                local.reach_port = Some(port);
                let _ = places::write_local(&config, &local);
            }
        });
    }
    Ok(())
}

fn backups(data: &Path, copy_to: Option<&str>) -> Vec<Value> {
    let mut files: Vec<(u64, String)> = std::fs::read_dir(data.join("backups")).into_iter().flatten().flatten()
        .filter_map(|entry| {
            let path = entry.path();
            let name = path.file_name()?.to_string_lossy().to_string();
            if !(name.starts_with("vortoone-") && name.ends_with(".tar.gz")) { return None; }
            let at = entry.metadata().ok()?.modified().ok()?.duration_since(UNIX_EPOCH).ok()?.as_millis() as u64;
            Some((at, path.display().to_string()))
        }).collect();
    files.sort_by(|a, b| b.0.cmp(&a.0));
    let _ = copy_to;
    files.into_iter().map(|(at, path)| json!({"path": path, "at": at})).collect()
}

pub fn status(app: &tauri::AppHandle) -> Value {
    let Ok((config, data)) = dirs(app) else { return json!({}) };
    let local = places::read_local(&config, &data);
    let bundled = app.path().resource_dir().map(|r| r.join("runtime").join(backend::BUNDLED_RUNTIME).is_file()).unwrap_or(false);
    let phase = phase(app);
    let url = if phase == "running" { local.url.clone() } else { None };
    let reach = local.public_url.is_some();
    // 开着却连不上 Tailscale：别人这会儿连不进来
    let tailnet_down = reach && reach::tailnet()["state"] != "on";
    let backup_copy_failed = local.copy_to.as_ref().is_some_and(|folder| {
        app.state::<ShellState>().backup_copy_failure.lock()
            .is_ok_and(|failure| failure.as_ref() == Some(folder))
    });
    json!({
        "bundled": bundled,
        "installed": if local.installed { "app" } else { "none" },
        "run": local.run,
        // 所有者就是 App 保管的所有者密钥：装好就有
        "owner": local.installed,
        "phase": phase,
        "url": url,
        "publicUrl": local.public_url,
        "reach": reach,
        "usage": false,
        "version": app.package_info().version.to_string(),
        "dir": data.display().to_string(),
        "systemName": std::env::var(if cfg!(windows) { "USERNAME" } else { "USER" }).ok(),
        "serving": false,
        "claim": Value::Null,
        "backTo": Value::Null,
        "held": local.held,
        "heldUntil": local.held_until,
        "tailnetDown": tailnet_down,
        "backups": {"nightly": local.nightly, "copyTo": local.copy_to, "files": backups(&data, local.copy_to.as_deref()),
                    "problem": backup_copy_failed.then_some("copy")},
        "awake": false,
        "eraseTo": local.installed.then(|| data.join(format!("erased-{}", stamp())).display().to_string()),
        "erased": local.erased,
    })
}

// ── 窗口 ────────────────────────────────────────────────────────────────────

/// 打开（或叫到前面）首次引导 / 偏好设置窗口。
pub fn open_window(app: &tauri::AppHandle, name: &str) -> Result<(), String> {
    if !WINDOWS.contains(&name) {
        return Err("没有这个窗口".into());
    }
    if let Some(window) = app.get_webview_window(name) {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
        let _ = app.emit("window://shown", name);
        return Ok(());
    }
    let (title, width, height) = if name == "welcome" { ("VortoOne", 980.0, 700.0) } else { ("偏好设置", 900.0, 680.0) };
    crate::desktop_window(app, name, WebviewUrl::App(PAGE.into()))
        .title(title)
        .inner_size(width, height)
        .min_inner_size(720.0, 540.0)
        .center()
        .on_navigation(crate::packaged_url)
        .on_new_window(|_, _| tauri::webview::NewWindowResponse::Deny)
        .build()
        .map_err(|e| e.to_string())?;
    Ok(())
}

fn open_welcome_after_erase(app: &tauri::AppHandle) -> Result<(), String> {
    let Some(window) = app.get_webview_window("welcome") else { return open_window(app, "welcome"); };
    // The new document consumes the owner mode on mount. A shown event would let the old wizard take it first.
    window.reload().map_err(|error| error.to_string())?;
    let _ = window.unminimize();
    window.show().map_err(|error| error.to_string())?;
    window.set_focus().map_err(|error| error.to_string())
}

/// 首次引导和偏好设置窗口能用的核心权限（收发事件、管自己的窗口）；只给随包页面。
pub fn capability() -> tauri::ipc::CapabilityBuilder {
    tauri::ipc::CapabilityBuilder::new("dev-shell-windows").windows(WINDOWS).permission("core:default")
}

// ── 打开哪个服务 ────────────────────────────────────────────────────────────

fn local_origin(app: &tauri::AppHandle) -> Option<String> {
    let (config, data) = dirs(app).ok()?;
    places::read_local(&config, &data).url
}

fn page_path(page: Option<&str>) -> Result<String, String> {
    match page {
        None => Ok("/".into()),
        Some(p) if p.starts_with('/') && !p.starts_with("//") && !p.contains(['\\', '\r', '\n']) && p.len() <= 512 => Ok(p.into()),
        Some(_) => Err("页面地址不对".into()),
    }
}

/// 主窗口打开别处的服务（它自己的登录页或给定页面）。
pub fn open_remote(app: &tauri::AppHandle, server: &str, page: Option<&str>) -> Result<(), String> {
    let origin = places::origin(server).ok_or("只能打开 https 地址")?;
    let url: tauri::Url = format!("{origin}{}", page_path(page)?).parse().map_err(|_| "地址不对".to_string())?;
    app.state::<crate::LiveAddress>().set_origin(&origin, 0);
    let id = format!("dev-live-{}", origin.replace(|c: char| !c.is_ascii_alphanumeric(), "-"));
    app.add_capability(crate::live_window_capability_for(&origin, &id)).map_err(|e| e.to_string())?;
    crate::show_live(app, url)
}

fn choose(app: &tauri::AppHandle, server: &str, page: Option<&str>) -> Result<(), String> {
    let (config, data) = dirs(app)?;
    let origin = places::origin(server).ok_or("只能打开 https 地址，或这台电脑上的 http 地址")?;
    let page = page_path(page)?;
    let local = {
        let gate = app.state::<crate::ConnectionGate>();
        let _intent = gate.intent()?;
        let mut list = places::read_servers(&config);
        list.choose(&origin)?;
        places::write_servers(&config, &list)?;
        places::read_local(&config, &data)
    };
    // An invitation belongs to its original origin, even when that origin points to this installation.
    if page.starts_with("/invite/") {
        return open_remote(app, &origin, Some(&page));
    }
    if local.owns_server(&origin) {
        // A saved Tailscale alias points to this service. Handover goes to the live loopback child.
        let local_port = app.state::<backend::Backend>().local_port();
        if let Some(port) = local_port.filter(|_| phase(app) == "running") {
            let key = backend::owner_key(&data.join(places::OWNER_KEY_FILE))?;
            let url = backend::sign_in_url(port, &key)?.parse().map_err(|_| "登录地址无效".to_string())?;
            app.state::<crate::LiveAddress>().set(port);
            return crate::show_live(app, url);
        }
        crate::connect(app.clone());
        return Ok(());
    }
    open_remote(app, &origin, Some(&page))
}

// ── 这台电脑上的服务：装、启停、备份、恢复、清空 ──────────────────────────────

fn emit_step(app: &tauri::AppHandle, step: &str, state: &str, reason: Option<Value>) {
    let mut change = json!({"step": step, "state": state});
    if let Some(reason) = reason {
        change["reason"] = reason;
    }
    let _ = app.emit("local-server://step", change);
}

#[derive(Deserialize)]
pub struct LocalChoice {
    #[serde(default)]
    reach: bool,
    #[serde(default)]
    name: Option<String>,
    #[serde(default)]
    email: Option<String>,
}

fn short(value: Option<String>, limit: usize) -> Option<String> {
    value.map(|v| v.trim().chars().filter(|c| !c.is_control()).take(limit).collect::<String>()).filter(|v| !v.is_empty())
}

fn install(app: &tauri::AppHandle, choice: LocalChoice) -> Result<(), String> {
    let state = app.state::<ShellState>();
    let cancelled = || state.cancel.load(Ordering::SeqCst);
    let (config, data) = dirs(app)?;
    let gate = app.state::<crate::ConnectionGate>();
    let preparation = gate.maintenance()?;
    let initial_generation = *gate.intent()?;
    emit_step(app, "database", "active", None);
    let local = places::read_local(&config, &data);
    let bundled = app.path().resource_dir().is_ok_and(|root| {
        root.join("runtime").join(backend::BUNDLED_RUNTIME).is_file()
    });
    let owner_name = short(choice.name, 80);
    places::prepare_local_home(&data, bundled && !local.installed, owner_name.as_deref()).map_err(|e| e.to_string())?;
    backend::owner_key(&data.join(places::OWNER_KEY_FILE))?;
    emit_step(app, "database", "done", None);
    if cancelled() { return Err("cancelled".into()); }
    emit_step(app, "start", "active", None);
    let generation = {
        let intent = gate.intent()?;
        if *intent != initial_generation { return Err("cancelled".into()); }
        let mut local = places::read_local(&config, &data);
        local.run = true;
        local.held = false;
        local.held_until = None;
        local.erased = None;
        if let Some(name) = owner_name { local.owner_name = Some(name); }
        if let Some(email) = short(choice.email.clone(), 254) { local.owner_email = Some(email); }
        places::write_local(&config, &local)?;
        *intent
    };
    drop(preparation);
    let started = crate::start_backend_now(app, crate::BackendStart::Workspace, generation).and_then(|_| {
        // 没有随包后端也没配源码路径时不会启动：那不算起来了
        if phase(app) == "running" { Ok(()) } else { Err("这个安装包里没有本机服务".into()) }
    });
    if let Err(error) = started {
        emit_step(app, "start", "failed", None);
        return Err(format!("start: {error}"));
    }
    emit_step(app, "start", "done", None);
    if cancelled() {
        let mut intent = gate.intent()?;
        if *intent != generation { return Err("cancelled".into()); }
        app.state::<backend::Backend>().stop();
        let mut local = places::read_local(&config, &data);
        local.run = false;
        let _ = places::write_local(&config, &local);
        *intent = intent.wrapping_add(1);
        record_phase(app, "off");
        drop(intent);
        notify_status(app);
        return Err("cancelled".into());
    }
    // 所有者：App 保管的所有者密钥就是所有者，不另建账号
    emit_step(app, "account", "done", None);
    // 这台电脑就是它的 agent 干活的电脑：服务本来就跑在这里
    emit_step(app, "computer", "done", None);
    if choice.reach {
        emit_step(app, "reach", "active", None);
        let answer = set_reach(app, true);
        if answer["ok"] == true {
            emit_step(app, "reach", "done", None);
        } else {
            // 没打开不算装失败：服务照样能在这台电脑上用，之后在偏好设置里再开
            emit_step(app, "reach", "warn", Some(answer["problem"].clone()));
        }
    }
    Ok(())
}

// ── 让别的设备经 Tailscale 连进来 ─────────────────────────────────────────────

fn reach_stage(app: &tauri::AppHandle, stage: Value) {
    let _ = app.emit("local-server://reach", stage);
}

fn write_public(data: &Path, url: Option<&str>) -> Result<(), String> {
    let path = data.join(places::PUBLIC_URL_FILE);
    match url {
        Some(url) => std::fs::write(&path, url).map_err(|e| e.to_string()),
        None => match std::fs::remove_file(&path) {
            Err(error) if error.kind() != std::io::ErrorKind::NotFound => Err(error.to_string()),
            _ => Ok(()),
        },
    }
}

/// 打开或关掉；答复照窗口认的 `ReachResult`。打开后服务带着对外地址重启一次。
fn set_reach(app: &tauri::AppHandle, on: bool) -> Value {
    let problem = |reason: Value| json!({"ok": false, "problem": reason});
    let Ok((config, data)) = dirs(app) else { return problem(json!({"reason": "serve"})) };
    let state = app.state::<ShellState>();
    state.reach_stop.store(false, Ordering::SeqCst);
    let gate = app.state::<crate::ConnectionGate>();
    let Ok(intent) = gate.intent() else { return problem(json!({"reason": "serve"})); };
    let generation = *intent;
    let local = places::read_local(&config, &data);
    let running = phase(app) == "running";
    drop(intent);
    if !on {
        if let Some(url) = local.public_url { reach::unserve(&url); }
        let Ok(intent) = gate.intent() else { return problem(json!({"reason": "back"})); };
        let mut local = places::read_local(&config, &data);
        local.public_url = None;
        local.reach_port = None;
        if write_public(&data, None).and_then(|_| places::write_local(&config, &local)).is_err() {
            return problem(json!({"reason": "back"}));
        }
        drop(intent);
        if running {
            reach_stage(app, json!({"stage": "restarting"}));
            if crate::resume_backend_now(app, generation).is_err() { return problem(json!({"reason": "back"})); }
        }
        let back = places::read_local(&config, &data).url.unwrap_or_default();
        return json!({"ok": true, "url": back});
    }
    let Some(port) = local.url.as_deref().filter(|_| running).and_then(|u| u.rsplit(':').next()?.parse::<u16>().ok()) else {
        return problem(json!({"reason": "start"}));
    };
    reach_stage(app, json!({"stage": "sharing"}));
    let stop = || app.state::<ShellState>().reach_stop.load(Ordering::SeqCst);
    let public = match reach::serve(port, &mut |url| reach_stage(app, json!({"stage": "approve", "url": url})), &stop) {
        Ok(public) => public,
        Err(why) => return problem(why.to_json()),
    };
    {
        let Ok(intent) = gate.intent() else { return problem(json!({"reason": "serve"})); };
        if *intent != generation || app.state::<backend::Backend>().local_port() != Some(port) {
            return problem(json!({"reason": "start"}));
        }
        let mut local = places::read_local(&config, &data);
        local.public_url = Some(public.clone());
        local.reach_port = Some(port);
        if write_public(&data, Some(&public)).and_then(|_| places::write_local(&config, &local)).is_err() {
            return problem(json!({"reason": "serve"}));
        }
    }
    reach_stage(app, json!({"stage": "restarting"}));
    if crate::resume_backend_now(app, generation).is_err() {
        return problem(json!({"reason": "start"}));
    }
    json!({"ok": true, "url": public})
}

fn stop_local(app: &tauri::AppHandle) {
    app.state::<backend::Backend>().stop();
    set_phase(app, "stopped");
}

fn private_backup_file(target: &Path) -> Result<std::fs::File, String> {
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)] {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let archive = options.open(target).map_err(|_| "无法创建私有备份文件，或同名备份已存在")?;
    #[cfg(unix)] {
        use std::os::unix::fs::PermissionsExt;
        if archive.set_permissions(std::fs::Permissions::from_mode(0o600)).is_err() {
            drop(archive);
            let _ = std::fs::remove_file(target);
            return Err("无法限制备份文件权限".into());
        }
    }
    Ok(archive)
}

fn validate_backup_copy_folder(data: &Path, folder: &Path) -> Result<(), String> {
    if !folder.is_absolute() || !folder.is_dir() { return Err("要选一个已有的文件夹".into()); }
    let selected = folder.canonicalize().map_err(|_| "无法打开备份副本文件夹")?;
    if data.join("backups").canonicalize().is_ok_and(|local| local == selected) {
        return Err("backup-copy-local-folder".into());
    }
    Ok(())
}

fn copy_backup(source: &Path, folder: &Path) -> Result<(), String> {
    let name = source.file_name().ok_or("备份文件缺少文件名")?;
    let destination = folder.join(name);
    let mut archive = std::fs::File::open(source).map_err(|e| e.to_string())?;
    // A destination that already exists might be another path to the source.
    let mut copy = private_backup_file(&destination)?;
    let result = std::io::copy(&mut archive, &mut copy).and_then(|_| copy.sync_all());
    drop(copy);
    if let Err(error) = result {
        let _ = std::fs::remove_file(&destination);
        return Err(error.to_string());
    }
    Ok(())
}

fn backup(app: &tauri::AppHandle) -> Result<String, String> {
    let gate = app.state::<crate::ConnectionGate>();
    let _operation = gate.maintenance()?;
    let (config, data) = dirs(app)?;
    let local = places::read_local(&config, &data);
    let backend = app.state::<backend::Backend>();
    let generation = *gate.intent()?;
    let was_running = backend.local_port().is_some();
    // 停着备份：数据库和文件不会写到一半
    if was_running { stop_local(app); }
    let result = (|| {
    let folder = data.join("backups");
    std::fs::create_dir_all(&folder).map_err(|e| e.to_string())?;
    let target = folder.join(format!("vortoone-{}.tar.gz", stamp()));
    let made = runtime_tool(app, [
        std::ffi::OsStr::new("desktop-home-backup"),
        std::ffi::OsStr::new("--data-dir"), data.as_os_str(),
        std::ffi::OsStr::new("--archive"), target.as_os_str(),
    ]);
    match made {
        Ok(_) => {
            let failed_copy = local.copy_to.filter(|folder| copy_backup(&target, Path::new(folder)).is_err());
            let mut files = backups(&data, None);
            for old in files.drain(KEEP_BACKUPS.min(files.len())..) {
                if let Some(path) = old["path"].as_str() { let _ = std::fs::remove_file(path); }
            }
            let copy_failed = failed_copy.is_some();
            if let Ok(mut failure) = app.state::<ShellState>().backup_copy_failure.lock() {
                *failure = failed_copy;
            }
            if copy_failed { return Err("backup-copy".into()); }
            Ok(target.display().to_string())
        }
        _ => {
            Err("备份没有完成".into())
        }
    }
    })();
    notify_status(app);
    if was_running { crate::resume_backend(app.clone(), generation); }
    result
}

fn restore(app: &tauri::AppHandle, file: &str) -> Result<(), String> {
    let (config, data) = dirs(app)?;
    let local = places::read_local(&config, &data);
    let path = Path::new(file).canonicalize().map_err(|_| "没有这份备份".to_string())?;
    let mut allowed = vec![data.join("backups")];
    if let Some(copy_to) = local.copy_to.as_deref() { allowed.push(PathBuf::from(copy_to)); }
    let name = path.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default();
    if !(name.starts_with("vortoone-") && name.ends_with(".tar.gz"))
        || !allowed.iter().filter_map(|d| d.canonicalize().ok()).any(|d| path.starts_with(&d)) {
        return Err("只能从这里的备份恢复".into());
    }
    if !ask(app, "恢复这份家的备份", "恢复聊天、设置等家数据；备份中的额外文件另存保留，供你找回。当前家数据会在旁边保留。\n\n恢复后，已连接的电脑需要重新配对。", "确认恢复") {
        return Err("cancelled".into());
    }
    let gate = app.state::<crate::ConnectionGate>();
    let _operation = gate.maintenance()?;
    let generation = *gate.intent()?;
    let was_running = app.state::<backend::Backend>().local_port().is_some();
    stop_local(app);
    let restored = crate::connector::restore_home(app, &data, &path);
    if restored.is_ok() || was_running { crate::resume_backend(app.clone(), generation); }
    restored
}

fn destroy_live_window(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window(crate::LIVE) {
        // The normal close request only hides LIVE on macOS; destroy it when its home is gone/removed.
        if window.destroy().is_err() {
            let _ = window.hide();
        }
    }
}

fn archive_erased_files(
    data: &Path,
    target: &Path,
    commit: impl FnOnce() -> Result<(), String>,
) -> Result<(), String> {
    let mut folder = std::fs::DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        folder.mode(0o700);
    }
    folder.create(target).map_err(|_| "move".to_string())?;
    let mut moved = Vec::new();
    let result = (|| {
        for name in ["home", places::OWNER_KEY_FILE, "model.env", "backend.port", places::PUBLIC_URL_FILE] {
            let source = data.join(name);
            match std::fs::symlink_metadata(&source) {
                Ok(_) => {}
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => continue,
                Err(_) => return Err("move".into()),
            }
            std::fs::rename(&source, target.join(name)).map_err(|_| "move".to_string())?;
            moved.push(name);
        }
        commit()
    })();
    if let Err(error) = &result {
        let mut rollback_failed = false;
        for name in moved.into_iter().rev() {
            let source = data.join(name);
            if std::fs::symlink_metadata(&source).is_ok() || std::fs::rename(target.join(name), &source).is_err() {
                rollback_failed = true;
            }
        }
        if rollback_failed {
            return Err(format!("move-partial:{}", target.display()));
        }
        if !error.starts_with("move-partial:") {
            let _ = std::fs::remove_dir(target);
        }
    }
    result
}

fn erase(app: &tauri::AppHandle) -> Result<String, String> {
    let gate = app.state::<crate::ConnectionGate>();
    let _operation = gate.maintenance()?;
    let (config, data) = dirs(app)?;
    let mut intent = gate.intent()?;
    let local = places::read_local(&config, &data);
    *intent = intent.wrapping_add(1);
    app.state::<backend::Backend>().stop();
    record_phase(app, "stopped");
    let target = data.join(format!("erased-{}", stamp()));
    let result = archive_erased_files(&data, &target, || {
        let original = places::read_servers(&config);
        let mut list = original.clone();
        if let Some(url) = local.url.as_deref() { list.remove(url); }
        if let Some(public) = local.public_url.as_deref() { list.remove(public); }
        places::write_servers(&config, &list).map_err(|_| "move".to_string())?;
        let reset = places::LocalState {
            erased: Some(target.display().to_string()),
            ignore_legacy_model_env: true,
            ..places::LocalState::default()
        };
        if places::write_local(&config, &reset).is_err() {
            if places::write_servers(&config, &original).is_err() {
                return Err(format!("move-partial:{}", target.display()));
            }
            return Err("move".into());
        }
        Ok(())
    });
    drop(intent);
    if let Err(error) = result {
        notify_status(app);
        return Err(error);
    }
    if let Some(public) = local.public_url.as_deref() {
        reach::unserve(public);
    }
    app.state::<crate::LiveAddress>().clear();
    destroy_live_window(app);
    set_phase(app, "off");
    if let Ok(mut mode) = app.state::<ShellState>().welcome_mode.lock() { *mode = Some("owner".into()); }
    if let Err(error) = open_welcome_after_erase(app) {
        eprintln!("无法打开清除后的设置窗口: {error}");
    }
    Ok(target.display().to_string())
}

// ── 搬家：导出并停用这里、从搬家包导入（菜单「开发版」；排除规则只在后端 home_move.py 一处） ──────

/// 用随包后端（源码开发时用 backend.json 的 Python）在这个家的目录里跑一个子命令，读它打的那一行 JSON。
fn runtime_tool(app: &tauri::AppHandle, args: impl IntoIterator<Item = impl AsRef<std::ffi::OsStr>>) -> Result<Value, String> {
    let (config, data) = dirs(app)?;
    let runtime = app.path().resource_dir().map_err(|e| e.to_string())?.join("runtime").join(backend::BUNDLED_RUNTIME);
    let home = data.join("home");
    std::fs::create_dir_all(&home).map_err(|e| e.to_string())?;
    let mut command = if runtime.is_file() {
        let mut command = backend::runtime_command(&runtime);
        command.env_remove("PYTHONPATH");
        command
    } else {
        let text = std::fs::read_to_string(config.join(backend::CONFIG_FILE)).map_err(|_| "这个安装包里没有本机服务".to_string())?;
        let source = backend::parse_config(&text)?;
        let mut command = Command::new(&source.python);
        command.args(["-m", "src.runtime_entry"]).env("PYTHONPATH", &source.source);
        command
    };
    let output = command.args(args).current_dir(&home).env("PYTHONNOUSERSITE", "1").env_remove("PYTHONHOME")
        .stdin(std::process::Stdio::null()).output().map_err(|e| format!("后端没能运行：{e}"))?;
    let text = String::from_utf8_lossy(&output.stdout);
    let answer: Value = text.lines().rev().find(|l| !l.trim().is_empty()).and_then(|l| serde_json::from_str(l).ok())
        .ok_or_else(|| "后端没有给出结果".to_string())?;
    if answer["ok"] == true { Ok(answer) } else { Err(answer["error"].as_str().unwrap_or("没有完成").to_string()) }
}

fn tell(app: &tauri::AppHandle, title: &str, text: &str, error: bool) {
    use tauri_plugin_dialog::{DialogExt, MessageDialogKind};
    let kind = if error { MessageDialogKind::Error } else { MessageDialogKind::Info };
    app.dialog().message(text).title(title).kind(kind).blocking_show();
}

fn ask(app: &tauri::AppHandle, title: &str, text: &str, yes: &str) -> bool {
    use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
    app.dialog().message(text).title(title).kind(MessageDialogKind::Warning)
        .buttons(MessageDialogButtons::OkCancelCustom(yes.into(), "取消".into())).blocking_show()
}

/// 「搬家：导出并停用这里…」：导出成搬家包，这台电脑上不再启动这个家；数据挪到 `moved-<时间>` 留着。
pub fn move_out(app: tauri::AppHandle) {
    std::thread::spawn(move || {
        use tauri_plugin_dialog::DialogExt;
        let Ok((config, data)) = dirs(&app) else { return };
        if !data.join("home").join(".vortoone").is_dir() {
            return tell(&app, "搬家", "这台电脑上还没有可以搬的家。", true);
        }
        if !ask(&app, "搬家", "把这台电脑上的家导出成一个搬家包，在新的地方导入。\n\n导出后这里不再启动它（同一个空间不能在两处同时接活）；\
                  这里的数据挪到旁边留着，不删。手机、AI 应用到新家要重新连，模型要重新填。", "导出并停用这里") {
            return;
        }
        let Some(path) = app.dialog().file().add_filter("VortoOne 搬家包", &["gz"])
            .set_file_name(format!("vortoone-home-{}.tar.gz", stamp())).blocking_save_file()
            .and_then(|f| f.into_path().ok()) else { return };
        let gate = app.state::<crate::ConnectionGate>();
        let Ok(_operation) = gate.maintenance() else {
            return tell(&app, "搬家", "本机服务正在启动或维护，请稍后重试。", true);
        };
        let was_running = phase(&app) == "running";
        stop_local(&app);
        let target = path.display().to_string();
        match runtime_tool(&app, &["home-export", &target, "--move"]) {
            Ok(_) => {
                let aside = data.join(format!("moved-{}", stamp()));
                let moved = std::fs::create_dir_all(&aside).and_then(|_| std::fs::rename(data.join("home"), aside.join("home")));
                let mut list = places::read_servers(&config);
                let mut local = places::read_local(&config, &data);
                if let Some(public) = local.public_url.as_deref() {
                    reach::unserve(public);
                    list.remove(public);
                }
                let _ = write_public(&data, None);
                if let Some(url) = local.url.as_deref() { list.remove(url); }
                local = places::LocalState { erased: Some(aside.display().to_string()), owner_name: local.owner_name,
                                             owner_email: local.owner_email, ..places::LocalState::default() };
                let _ = places::write_servers(&config, &list);
                let _ = places::write_local(&config, &local);
                app.state::<crate::LiveAddress>().clear();
                destroy_live_window(&app);
                set_phase(&app, "off");
                let note = if moved.is_ok() { format!("这里的数据留在 {}。", aside.display()) } else { String::new() };
                tell(&app, "搬家", &format!("搬家包在 {target}。\n\n在新的地方打开 {}，用菜单「{} → 从搬家包导入…」导入它。{note}", app.package_info().name, crate::desktop_menu_name(app.config())), false);
                let _ = open_window(&app, "welcome");
            }
            Err(error) => {
                if was_running { crate::connect(app.clone()); }
                tell(&app, "搬家没有完成", &error, true);
            }
        }
    });
}

/// 「从搬家包导入…」：导入到这台电脑上的家；这里已有数据时先问要不要替换（原来的挪到旁边留着）。
pub fn move_in(app: tauri::AppHandle) {
    std::thread::spawn(move || {
        use tauri_plugin_dialog::DialogExt;
        let Ok((config, data)) = dirs(&app) else { return };
        let Some(path) = app.dialog().file().add_filter("VortoOne 搬家包", &["gz"]).blocking_pick_file()
            .and_then(|f| f.into_path().ok()) else { return };
        let gate = app.state::<crate::ConnectionGate>();
        let Ok(_operation) = gate.maintenance() else {
            return tell(&app, "搬家", "本机服务正在启动或维护，请稍后重试。", true);
        };
        let package = path.display().to_string();
        stop_local(&app);
        let mut result = runtime_tool(&app, &["home-import", &package]);
        if matches!(&result, Err(e) if e.contains("已经有数据")) {
            if !ask(&app, "导入搬家包", "这台电脑上的家里已经有数据。要用搬家包替换吗？原来的会挪到旁边留着，不删。", "替换") {
                if places::read_local(&config, &data).should_start(now_ms()) { crate::connect(app.clone()); }
                return;
            }
            result = runtime_tool(&app, &["home-import", &package, "--replace"]);
        }
        match result {
            Ok(_) => {
                let mut local = places::read_local(&config, &data);
                local.installed = true;
                local.run = true;
                local.held = false;
                local.held_until = None;
                local.erased = None;
                let _ = places::write_local(&config, &local);
                if let Some(welcome) = app.get_webview_window("welcome") { let _ = welcome.hide(); }
                crate::connect(app.clone());
                tell(&app, "导入好了", &format!("聊天、记忆、agent 和成员都搬过来了。手机、AI 应用要重新连；模型在「{} → 模型连接…」重新填。", crate::desktop_menu_name(app.config())), false);
            }
            Err(error) => {
                if places::read_local(&config, &data).should_start(now_ms()) { crate::connect(app.clone()); }
                tell(&app, "导入没有完成", &error, true);
            }
        }
    });
}

// ── Tailscale：只读状态（让别的设备连进来在第 3 个 PR 做） ─────────────────────


// ── 命令 ────────────────────────────────────────────────────────────────────

#[derive(Serialize)]
pub struct Candidate {
    server: String,
    #[serde(rename = "where")]
    place: &'static str,
}

#[tauri::command]
pub fn servers_get(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<places::ServerList, String> {
    check(&window)?;
    Ok(places::read_servers(&dirs(&app)?.0))
}

#[tauri::command]
pub fn server_choose(window: tauri::WebviewWindow, app: tauri::AppHandle, server: String, page: Option<String>) -> Result<(), String> {
    check(&window)?;
    choose(&app, &server, page.as_deref())
}

#[tauri::command]
pub fn server_remove(window: tauri::WebviewWindow, app: tauri::AppHandle, server: String) -> Result<(), String> {
    check(&window)?;
    let config = dirs(&app)?.0;
    {
        let gate = app.state::<crate::ConnectionGate>();
        let _intent = gate.intent()?;
        let mut list = places::read_servers(&config);
        list.remove(&server);
        places::write_servers(&config, &list)?;
    }
    if places::origin(&server).is_some_and(|o| o == app.state::<crate::LiveAddress>().origin()) {
        app.state::<crate::LiveAddress>().clear();
        destroy_live_window(&app);
    }
    Ok(())
}

#[tauri::command]
pub fn server_sign_out(window: tauri::WebviewWindow, app: tauri::AppHandle, server: String) -> Result<(), String> {
    check(&window)?;
    // 退出登录要带着主窗口在那个服务上的 Cookie：由主窗口自己的页面发出
    if places::origin(&server).is_some_and(|o| o == app.state::<crate::LiveAddress>().origin()) {
        if let Some(live) = app.get_webview_window(crate::LIVE) {
            live.eval("fetch('/api/auth/sign-out',{method:'POST'}).finally(()=>location.replace('/login'))")
                .map_err(|e| e.to_string())?;
        }
    }
    Ok(())
}

#[tauri::command]
pub fn workspaces_get(window: tauri::WebviewWindow) -> Result<Vec<Value>, String> {
    check(&window)?;
    Ok(Vec::new())
}

#[tauri::command]
pub fn welcome_mode_take(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<Option<String>, String> {
    check(&window)?;
    Ok(app.state::<ShellState>().welcome_mode.lock().ok().and_then(|mut mode| mode.take()))
}

#[tauri::command]
pub fn welcome_add(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<(), String> {
    check(&window)?;
    if let Ok(mut mode) = app.state::<ShellState>().welcome_mode.lock() { *mode = Some("add".into()); }
    open_window(&app, "welcome")
}

#[tauri::command]
pub async fn discover(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<Vec<Candidate>, String> {
    check(&window)?;
    let mut found = Vec::new();
    if phase(&app) == "running" {
        if let Some(url) = local_origin(&app) { found.push(Candidate { server: url, place: "here" }); }
    }
    // tailnet 里按约定起名的设备（`tailscale status` 最多等 3 秒：放到后台线程）
    let tailnet = tauri::async_runtime::spawn_blocking(|| reach::status_json().map(|s| reach::candidates(&s)))
        .await.ok().flatten().unwrap_or_default();
    found.extend(tailnet.into_iter().map(|server| Candidate { server, place: "tailnet" }));
    Ok(found)
}

// ── 连接链接（vortoone://connect）────────────────────────────────────────────
// 外壳只收、只转交：链接原样交给欢迎窗口，由它解析、核对那个服务、用大字显示地址并等人确认。
// 链接本身不能配对电脑、启动服务或安装任何东西（HOME_AND_MEMBERS_DESIGN 第 4 节）。

const LINK_MAX: usize = 2048;

/// 收不收这个链接：只收 `vortoone://connect`，2 KB 以内，没有空白和控制字符。别的一律丢掉不提示。
pub fn accepted_link(raw: &str) -> Option<String> {
    let text = raw.trim();
    if text.is_empty() || text.len() > LINK_MAX || text.chars().any(|c| c.is_control() || c.is_whitespace()) {
        return None;
    }
    let lower = text.to_ascii_lowercase();
    let rest = lower.strip_prefix("vortoone://")?;
    let after = rest.strip_prefix('/').unwrap_or(rest).strip_prefix("connect")?;
    matches!(after.chars().next(), None | Some('?') | Some('/') | Some('#')).then(|| text.to_string())
}

/// 新界面「连接电脑」的配对链接 `vortoone://pair?server=<家的 https 地址>&link=<12 位配对码>`。
/// 只用来**填好**「连接的电脑」窗口：人照旧核对家的身份、点确认，再过本机系统确认窗口（链接本身不能配对）。
/// 地址只收 https、不带账号密码和路径；码只收 12 位 A–Z、2–7。别的一律丢掉不提示。
pub fn accepted_pair_link(raw: &str) -> Option<(String, String)> {
    let text = raw.trim();
    if text.is_empty() || text.len() > LINK_MAX || text.chars().any(|c| c.is_control() || c.is_whitespace()) {
        return None;
    }
    let parsed = tauri::Url::parse(text).ok()?;
    if !parsed.scheme().eq_ignore_ascii_case("vortoone") || parsed.host_str() != Some("pair")
        || !matches!(parsed.path(), "" | "/") || parsed.fragment().is_some() {
        return None;
    }
    let (mut server, mut code) = (None, None);
    for (key, value) in parsed.query_pairs() {
        match key.as_ref() {
            "server" if server.is_none() => server = Some(value.into_owned()),
            "link" if code.is_none() => code = Some(value.into_owned()),
            _ => return None,
        }
    }
    let home = tauri::Url::parse(&server?).ok()?;
    if home.scheme() != "https" || home.host_str().is_none() || !home.username().is_empty() || home.password().is_some()
        || !matches!(home.path(), "" | "/") || home.query().is_some() || home.fragment().is_some() {
        return None;
    }
    let code = code?.to_ascii_uppercase();
    if code.len() != 12 || !code.chars().all(|c| c.is_ascii_uppercase() || ('2'..='7').contains(&c)) {
        return None;
    }
    Some((home.origin().ascii_serialization(), code))
}

impl ShellState {
    #[cfg(any(target_os = "windows", target_os = "linux"))]
    pub fn is_installing_local_service(&self) -> bool {
        self.installing.load(Ordering::Acquire)
    }

    /// 「连接的电脑」窗口来取配对链接（取走就没了）。
    pub fn take_pair_link(&self) -> Option<(String, String)> {
        self.pair_link.lock().ok().and_then(|mut slot| slot.take())
    }
}

/// 系统交来一个链接（点了链接、扫了码）：留着，打开欢迎窗口，告诉它来取。
pub fn receive_link(app: &tauri::AppHandle, raw: &str) {
    if let Some(pair) = accepted_pair_link(raw) {
        if let Ok(mut slot) = app.state::<ShellState>().pair_link.lock() {
            *slot = Some(pair);
        }
        if let Err(error) = crate::connector::open(app) {
            eprintln!("无法打开连接的电脑窗口: {error}");
        }
        return;
    }
    let link = if crate::join::is_native(raw, &app.config().identifier) {
        raw.to_owned()
    } else if let Some(link) = accepted_link(raw) {
        link
    } else { return; };
    if let Ok(mut slot) = app.state::<ShellState>().link.lock() {
        *slot = Some(link);
    }
    if let Err(error) = open_window(app, "welcome") {
        eprintln!("无法打开欢迎窗口: {error}");
    }
    let _ = app.emit("link://pending", ());
}

#[tauri::command]
pub fn link_take(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<Option<String>, String> {
    check(&window)?;
    if window.label() != "welcome" {
        return Ok(None);                  // 只交给欢迎窗口
    }
    Ok(app.state::<ShellState>().link.lock().ok().and_then(|mut link| link.take()))
}

/// Join is a local action. Never pass the invitation through server_choose, discovery or an opener.
#[tauri::command]
pub async fn workspace_join(window: tauri::WebviewWindow, app: tauri::AppHandle, raw: String) -> Result<(), String> {
    check(&window)?;
    if window.label() != "welcome" || app.state::<ShellState>().installing.load(Ordering::Acquire) {
        return Err("当前无法接受邀请".into());
    }
    let invitation = crate::join::Invitation::parse(&raw).ok_or("邀请无效")?;
    tauri::async_runtime::spawn_blocking(move || crate::join::open(&app, invitation))
        .await.map_err(|_| "未能打开本机服务".to_string())?
}

fn own_server_path(parsed: &tauri::Url, live_origin: &str, local: &places::LocalState) -> Option<String> {
    let target_origin = places::origin(parsed.as_str())?;
    let matches_live = !live_origin.is_empty() && target_origin == live_origin;
    let matches_local = local.is_public(&target_origin)
        && !live_origin.is_empty()
        && places::is_loopback(live_origin);
    if !matches_live && !matches_local {
        return None;
    }
    let mut path = parsed.path().to_string();
    if let Some(query) = parsed.query() {
        path.push('?');
        path.push_str(query);
    }
    if let Some(fragment) = parsed.fragment() {
        path.push('#');
        path.push_str(fragment);
    }
    page_path(Some(&path)).ok()
}

#[tauri::command]
pub fn open_external(window: tauri::WebviewWindow, app: tauri::AppHandle, url: String) -> Result<(), String> {
    check(&window)?;
    let parsed: tauri::Url = url.parse().map_err(|_| "地址不对".to_string())?;
    if !matches!(parsed.scheme(), "https" | "http") { return Err("只能打开网页地址".into()); }
    let live_origin = app.state::<crate::LiveAddress>().origin();
    let local = dirs(&app).map(|(c, d)| places::read_local(&c, &d)).unwrap_or_default();
    if let Some(path) = own_server_path(&parsed, &live_origin, &local) {
        if let Some(live) = app.get_webview_window(crate::LIVE) {
            let _ = live.show();
            let _ = live.unminimize();
            let _ = live.set_focus();
            if let Ok(path_json) = serde_json::to_string(&path) {
                let _ = live.eval(format!(
                    "if (typeof window.__vortooneNavigate === 'function') window.__vortooneNavigate({path_json}); else window.location.assign({path_json});"
                ));
            }
            return Ok(());
        }
    }
    tauri_plugin_opener::open_url(parsed.as_str(), None::<&str>).map_err(|e| e.to_string())
}

#[tauri::command]
pub fn show_window(window: tauri::WebviewWindow, app: tauri::AppHandle, name: String) -> Result<(), String> {
    check(&window)?;
    open_window(&app, &name)
}

#[tauri::command]
pub fn hide_window(window: tauri::WebviewWindow, app: tauri::AppHandle, name: String) -> Result<(), String> {
    check(&window)?;
    if let Some(target) = WINDOWS.contains(&name.as_str()).then(|| app.get_webview_window(&name)).flatten() {
        let _ = target.hide();
    }
    Ok(())
}

#[tauri::command]
pub fn open_versions(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<(), String> {
    check(&window)?;
    crate::show_versions(&app).map_err(|e| e.to_string())
}

#[tauri::command]
pub fn open_model_settings(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<(), String> {
    check(&window)?;
    crate::show_model_settings(&app).map_err(|e| e.to_string())
}

#[tauri::command]
pub fn open_computers(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<(), String> {
    check(&window)?;
    crate::connector::open(&app)
}

#[tauri::command]
pub fn check_native_update(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<bool, String> {
    check(&window)?;
    #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
    if crate::is_stable_channel(app.config()) && crate::stable_update::supported() {
        crate::stable_update::check(app, true);
        return Ok(true);
    }
    Ok(false)
}

#[tauri::command]
pub fn app_info(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<Value, String> {
    check(&window)?;
    #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
    let native_updater = crate::is_stable_channel(app.config()) && crate::stable_update::supported();
    #[cfg(not(any(target_os = "macos", target_os = "windows", target_os = "linux")))]
    let native_updater = false;
    Ok(json!({
        "version": app.package_info().version.to_string(),
        "os": std::env::consts::OS,
        "arch": std::env::consts::ARCH,
        "system": Value::Null,
        "graphics": Value::Null,
        "capabilities": {
            "autostart": false,
            "siteNotify": false,
            "localUsage": false,
            "nightlyBackups": false,
            "awake": false,
            "localEmailRequired": false,
            "nativeUpdater": native_updater,
            "versionsWindow": true,
            "modelSettingsWindow": true,
            "computersWindow": true,
            "pickFolder": true,
        }
    }))
}

#[tauri::command]
pub fn local_server_status(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<Value, String> {
    check(&window)?;
    Ok(status(&app))
}

#[tauri::command]
pub async fn local_server_install(window: tauri::WebviewWindow, app: tauri::AppHandle, choice: LocalChoice) -> Result<(), String> {
    check(&window)?;
    let state = app.state::<ShellState>();
    if state.installing.swap(true, Ordering::SeqCst) { return Err("正在设置".into()); }
    state.cancel.store(false, Ordering::SeqCst);
    let handle = app.clone();
    let result = tauri::async_runtime::spawn_blocking(move || install(&handle, choice)).await
        .map_err(|e| e.to_string()).and_then(|r| r);
    app.state::<ShellState>().installing.store(false, Ordering::SeqCst);
    result
}

#[tauri::command]
pub fn local_server_cancel(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<(), String> {
    check(&window)?;
    app.state::<ShellState>().cancel.store(true, Ordering::SeqCst);
    Ok(())
}

#[tauri::command]
pub fn local_server_start(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<(), String> {
    check(&window)?;
    let (config, data) = dirs(&app)?;
    let gate = app.state::<crate::ConnectionGate>();
    let mut intent = gate.intent()?;
    let mut local = places::read_local(&config, &data);
    if !local.installed { return Err("这台电脑上还没有设置服务".into()); }
    local.run = true;
    local.held = false;
    local.held_until = None;
    places::write_local(&config, &local)?;
    *intent = intent.wrapping_add(1);
    let generation = *intent;
    drop(intent);
    crate::queue_backend_start(app, crate::BackendStart::Workspace, generation);
    Ok(())
}

pub fn schedule_resume(app: tauri::AppHandle, deadline: u64, generation: u64) {
    std::thread::spawn(move || {
        let gate = app.state::<crate::ConnectionGate>();
        loop {
            if !gate.is_current(generation) { return; }
            let remaining = deadline.saturating_sub(now_ms());
            if remaining == 0 { break; }
            std::thread::sleep(Duration::from_millis(remaining.min(60_000)));
        }
        crate::queue_backend_start(app, crate::BackendStart::TimedResume(deadline), generation);
    });
}

#[tauri::command]
pub fn local_server_stop(window: tauri::WebviewWindow, app: tauri::AppHandle, forget: bool, minutes: Option<u64>) -> Result<(), String> {
    check(&window)?;
    let (config, data) = dirs(&app)?;
    let gate = app.state::<crate::ConnectionGate>();
    let mut intent = gate.intent()?;
    let mut local = places::read_local(&config, &data);
    if forget {
        local.run = false;
        local.held = false;
        local.held_until = None;
    } else {
        local.held = true;
        local.held_until = minutes.map(|m| now_ms() + m.min(24 * 60) * 60_000);
    }
    places::write_local(&config, &local)?;
    *intent = intent.wrapping_add(1);
    let generation = *intent;
    app.state::<backend::Backend>().stop();
    record_phase(&app, "stopped");
    drop(intent);
    notify_status(&app);
    if let Some(deadline) = local.timed_hold() {
        schedule_resume(app.clone(), deadline, generation);
    }
    Ok(())
}

#[tauri::command]
pub fn local_server_restart(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<(), String> {
    check(&window)?;
    crate::connect(app);
    Ok(())
}

#[tauri::command]
pub async fn local_server_reach(window: tauri::WebviewWindow, app: tauri::AppHandle, on: bool) -> Result<Value, String> {
    check(&window)?;
    if app.state::<ShellState>().reaching.swap(true, Ordering::SeqCst) { return Err("正在设置".into()); }
    let handle = app.clone();
    // 可能要等人去 Tailscale 的管理页打开 HTTPS：放到后台线程，不卡窗口
    let answer = tauri::async_runtime::spawn_blocking(move || set_reach(&handle, on)).await.map_err(|e| e.to_string());
    app.state::<ShellState>().reaching.store(false, Ordering::SeqCst);
    answer
}

#[tauri::command]
pub fn local_server_reach_stop(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<(), String> {
    check(&window)?;
    app.state::<ShellState>().reach_stop.store(true, Ordering::SeqCst);
    Ok(())
}

#[tauri::command]
pub async fn local_server_backup(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<String, String> {
    check(&window)?;
    tauri::async_runtime::spawn_blocking(move || backup(&app))
        .await
        .map_err(|_| "备份没有完成".to_string())?
}

#[tauri::command]
pub fn local_server_backups_set(window: tauri::WebviewWindow, app: tauri::AppHandle, nightly: bool, copy_to: Option<String>) -> Result<(), String> {
    check(&window)?;
    let (config, data) = dirs(&app)?;
    if let Some(folder) = copy_to.as_deref() {
        validate_backup_copy_folder(&data, Path::new(folder))?;
    }
    let copy_target_changed = {
        let gate = app.state::<crate::ConnectionGate>();
        let _intent = gate.intent()?;
        let mut local = places::read_local(&config, &data);
        let changed = local.copy_to != copy_to;
        local.nightly = nightly;
        local.copy_to = copy_to;
        places::write_local(&config, &local)?;
        changed
    };
    if copy_target_changed {
        if let Ok(mut failure) = app.state::<ShellState>().backup_copy_failure.lock() {
            *failure = None;
        }
    }
    notify_status(&app);
    Ok(())
}

#[tauri::command]
pub async fn local_server_restore(window: tauri::WebviewWindow, app: tauri::AppHandle, file: String) -> Result<(), String> {
    check(&window)?;
    tauri::async_runtime::spawn_blocking(move || restore(&app, &file)).await.map_err(|_| "本机恢复未完成，请检查当前服务状态")?
}

#[tauri::command]
pub async fn local_server_erase(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<String, String> {
    check(&window)?;
    tauri::async_runtime::spawn_blocking(move || erase(&app)).await.map_err(|_| "清除没有完成")?
}

#[tauri::command]
pub fn local_server_diagnostics(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<String, String> {
    check(&window)?;
    let (_, data) = dirs(&app)?;
    let home = places::home_dir();
    let log = std::fs::read_to_string(data.join("backend.log")).unwrap_or_default();
    let tail: Vec<&str> = log.lines().rev().take(40).collect();
    Ok(format!("{} {} · {} {}\n状态：{}\n\n这台电脑上的环境：\n{}\n\n后端日志（末尾）：\n{}",
               app.package_info().name, app.package_info().version, std::env::consts::OS, std::env::consts::ARCH, status(&app),
               places::tools_report(&places::tools(home.as_deref())),
               tail.into_iter().rev().collect::<Vec<_>>().join("\n")))
}

#[tauri::command]
pub async fn tailscale_status(window: tauri::WebviewWindow) -> Result<Value, String> {
    check(&window)?;
    tauri::async_runtime::spawn_blocking(reach::tailnet).await.map_err(|e| e.to_string())
}

/// Tailscale 的 Mac App、下载页，或 tailnet 管理里打开 HTTPS 的那一页。
#[tauri::command]
pub fn tailscale_open(window: tauri::WebviewWindow, page: Option<String>) -> Result<(), String> {
    check(&window)?;
    #[cfg(target_os = "macos")]
    if matches!(page.as_deref(), Some("app") | None) && reach::has_app() {
        Command::new("open").arg("-a").arg("Tailscale").status().map_err(|e| e.to_string())?;
        return Ok(());
    }
    let url = match page.as_deref() {
        Some("https") => "https://login.tailscale.com/admin/dns",
        _ => "https://tailscale.com/download",
    };
    tauri_plugin_opener::open_url(url, None::<&str>).map_err(|e| e.to_string())
}

#[tauri::command]
pub fn keep_running(window: tauri::WebviewWindow) -> Result<Value, String> {
    check(&window)?;
    Ok(json!({"autoLogin": Value::Null, "autoRestart": Value::Null}))
}

#[tauri::command]
pub async fn pick_folder(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<Option<String>, String> {
    check(&window)?;
    tauri::async_runtime::spawn_blocking(move || {
        use tauri_plugin_dialog::DialogExt;
        Ok(app
            .dialog()
            .file()
            .blocking_pick_folder()
            .and_then(|folder| folder.into_path().ok())
            .map(|path| path.display().to_string()))
    })
    .await
    .map_err(|_| "无法选择文件夹".to_string())?
}

fn reveal_in_file_manager(target: &Path) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    {
        Command::new("open").arg("-R").arg(target).status().map_err(|e| e.to_string())?;
        return Ok(());
    }
    #[cfg(target_os = "windows")]
    {
        let raw = target.display().to_string();
        let display = raw.strip_prefix(r"\\?\").unwrap_or(&raw);
        let mut command = Command::new("explorer");
        if target.is_file() {
            command.arg(format!("/select,{display}"));
        } else {
            command.arg(display);
        }
        command.status().map_err(|e| e.to_string())?;
        return Ok(());
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    {
        let dir = if target.is_file() {
            target.parent().unwrap_or(target)
        } else {
            target
        };
        Command::new("xdg-open").arg(dir).status().map_err(|e| e.to_string())?;
        Ok(())
    }
}

#[tauri::command]
pub async fn reveal_folder(window: tauri::WebviewWindow, app: tauri::AppHandle, path: String) -> Result<(), String> {
    check(&window)?;
    let (_, data_dir) = dirs(&app)?;
    tauri::async_runtime::spawn_blocking(move || {
        // 只在文件管理器里显示 App 自己的数据目录里的文件或文件夹
        let data = data_dir.canonicalize().map_err(|e| e.to_string())?;
        let requested = PathBuf::from(&path);
        let resolved = if requested.exists() {
            requested
        } else if requested.file_name().and_then(|n| n.to_str()) == Some("logs")
            && data.join("backend.log").is_file()
        {
            data.join("backend.log")
        } else {
            return Err("没有这个文件夹".to_string());
        };
        let target = resolved.canonicalize().map_err(|_| "没有这个文件夹".to_string())?;
        if !target.starts_with(&data) { return Err("只能显示 App 自己的数据".into()); }
        reveal_in_file_manager(&target)
    })
    .await
    .map_err(|_| "无法打开文件夹".to_string())?
}

#[tauri::command]
pub fn workbench_host_info(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<Value, String> {
    check(&window)?;
    let local_origin = app
        .state::<backend::Backend>()
        .local_origin()
        .filter(|origin| places::is_loopback(origin));
    let mode = if local_origin.is_some() {
        "local_sidecar"
    } else {
        "same_origin"
    };
    Ok(json!({
        "localOrigin": local_origin,
        "mode": mode,
    }))
}

#[tauri::command]
pub fn quit_app(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<(), String> {
    check(&window)?;
    app.exit(0);
    Ok(())
}

/// 第 1 步没有的能力：连接的电脑（运行器）、自动更新、系统权限、配对。窗口里对应的地方据此不显示；
/// 要新东西的（加运行器、配对、替页面发请求）如实回答没有。参数一律不读。
macro_rules! absent {
    ($($name:ident => $answer:expr),* $(,)?) => {
        $(
            #[tauri::command]
            pub fn $name(window: tauri::WebviewWindow) -> Result<Value, String> {
                check(&window)?;
                $answer
            }
        )*
    };
}

absent! {
    runners_list => Ok(json!([])),
    setup_state_get => Ok(Value::Null),
    autostart_get => Ok(json!(false)),
    update_install => Ok(json!(false)),
    screen_access => Ok(json!(false)),
    screen_request => Ok(json!(false)),
    disk_access => Ok(json!(false)),
    pair_ask => Ok(json!(false)),
    runner_send => Ok(Value::Null),
    runner_remove => Ok(Value::Null),
    notify => Ok(Value::Null),
    update_cancel => Ok(Value::Null),
    notify_site_set => Ok(Value::Null),
    local_server_usage => Ok(Value::Null),
    local_server_sync => Ok(Value::Null),
    open_system_settings => Ok(Value::Null),
    privacy_open => Ok(Value::Null),
    setup_state_set => Ok(Value::Null),
    autostart_set => Ok(Value::Null),
    network_ask => Ok(Value::Null),
    runner_add => Err("这一版还不能把这台电脑接给 agent 用".into()),
    pair_link_info => Err("unreachable".into()),
    site_fetch => Err("这一版还没有这项功能".into()),
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn erase_moves_the_saved_model_and_rolls_back_files_if_the_reset_cannot_commit() {
        let root = std::env::temp_dir().join(format!("vortoone-erase-{}", crate::connector_secrets::random_id().unwrap()));
        let old = root.join("erased");
        std::fs::create_dir_all(root.join("home")).unwrap();
        std::fs::write(root.join("home").join("chat"), "fixture chat").unwrap();
        std::fs::write(root.join("model.env"), "fixture model settings").unwrap();
        let model = root.join("model.env");
        let commit_error = archive_erased_files(&root, &old, || Err("move".into()));
        assert_eq!(commit_error.unwrap_err(), "move");
        assert_eq!(std::fs::read_to_string(&model).unwrap(), "fixture model settings");
        assert!(root.join("home").join("chat").is_file());
        assert!(!old.exists());

        archive_erased_files(&root, &old, || Ok(())).unwrap();
        assert!(!model.exists());
        assert!(!root.join("home").exists());
        assert_eq!(std::fs::read_to_string(old.join("model.env")).unwrap(), "fixture model settings");
        assert!(old.join("home").join("chat").is_file());
        assert!(archive_erased_files(&root, &old, || Ok(())).is_err());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    #[cfg(unix)]
    fn credential_backup_file_is_private_before_writing_and_cannot_replace_a_saved_backup() {
        use std::io::Write;
        use std::os::unix::fs::PermissionsExt;
        let root = std::env::temp_dir().join(format!("vortoone-private-archive-{}", crate::connector_secrets::random_id().unwrap()));
        std::fs::create_dir_all(&root).unwrap();
        let path = root.join("vortoone-backup.tar.gz");
        let mut archive = private_backup_file(&path).unwrap();
        assert_eq!(archive.metadata().unwrap().permissions().mode() & 0o777, 0o600);
        archive.write_all(b"private backup fixture").unwrap();
        drop(archive);
        assert!(private_backup_file(&path).is_err());
        assert_eq!(std::fs::read(&path).unwrap(), b"private backup fixture");
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn backup_copy_preserves_the_local_archive_and_refuses_existing_destinations() {
        let root = std::env::temp_dir().join(format!("vortoone-backup-copy-{}", crate::connector_secrets::random_id().unwrap()));
        let local = root.join("backups");
        let mirror = root.join("mirror");
        std::fs::create_dir_all(&local).unwrap();
        std::fs::create_dir_all(&mirror).unwrap();
        let source = local.join("vortoone-backup.tar.gz");
        let replica = mirror.join("vortoone-backup.tar.gz");
        let original = b"private backup fixture";
        std::fs::write(&source, original).unwrap();

        let same_folder = local.join(".");
        assert_eq!(
            validate_backup_copy_folder(&root, &same_folder).unwrap_err(),
            "backup-copy-local-folder",
        );
        #[cfg(unix)]
        {
            let alias = root.join("alias");
            std::os::unix::fs::symlink(&local, &alias).unwrap();
            assert_eq!(
                validate_backup_copy_folder(&root, &alias).unwrap_err(),
                "backup-copy-local-folder",
            );
            assert!(copy_backup(&source, &alias).is_err());
        }
        assert!(copy_backup(&source, &same_folder).is_err());
        assert!(copy_backup(&source, &root.join("disconnected-drive")).is_err());
        assert_eq!(std::fs::read(&source).unwrap(), original);

        validate_backup_copy_folder(&root, &mirror).unwrap();
        copy_backup(&source, &mirror).unwrap();
        assert_eq!(std::fs::read(&replica).unwrap(), original);
        std::fs::write(&replica, b"existing backup").unwrap();
        assert!(copy_backup(&source, &mirror).is_err());
        assert_eq!(std::fs::read(&replica).unwrap(), b"existing backup");
        assert_eq!(std::fs::read(&source).unwrap(), original);
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn only_the_packaged_shell_page_may_call() {
        for (label, url) in [("welcome", "tauri://localhost/shell/index.html"), ("prefs", "http://tauri.localhost/shell/index.html")] {
            assert!(trusted(label, &url.parse().unwrap()), "{label} {url}");
        }
        for (label, url) in [
            ("live", "tauri://localhost/shell/index.html"),
            ("welcome", "http://127.0.0.1:4321/shell/index.html"),
            ("welcome", "tauri://localhost/model-settings.html"),
            ("prefs", "https://evil.example/shell/index.html"),
            ("prefs", "tauri://localhost/shell/index.html?x=1"),
            ("prefs", "http://tauri.localhost:8080/shell/index.html"),
            ("welcome", "tauri://localhost/shell/index.html#frag"),
        ] {
            assert!(!trusted(label, &url.parse().unwrap()), "{label} {url}");
        }
    }

    #[test]
    fn own_server_external_links_route_to_live_window_only_for_active_home() {
        let local = places::LocalState {
            installed: true,
            public_url: Some("https://box.tail1.ts.net".into()),
            ..places::LocalState::default()
        };
        assert_eq!(
            own_server_path(&"http://127.0.0.1:4321/?open=phone".parse().unwrap(), "http://127.0.0.1:4321", &local).as_deref(),
            Some("/?open=phone")
        );
        assert_eq!(
            own_server_path(&"https://box.tail1.ts.net/?open=phone".parse().unwrap(), "http://127.0.0.1:4321", &local).as_deref(),
            Some("/?open=phone")
        );
        assert_eq!(
            own_server_path(&"https://vortoone.com/docs/".parse().unwrap(), "http://127.0.0.1:4321", &local),
            None
        );
        assert_eq!(
            own_server_path(&"http://127.0.0.1:4322/?open=phone".parse().unwrap(), "http://127.0.0.1:4321", &local),
            None
        );
    }

    #[test]
    fn only_connect_links_are_taken() {
        for ok in ["vortoone://connect?server=https%3A%2F%2Fbox.tail1.ts.net#token=abc",
                   "VortoOne:///connect", "vortoone://connect/?server=x"] {
            assert_eq!(accepted_link(ok).as_deref(), Some(ok), "{ok}");
        }
        let long = format!("vortoone://connect?server=x&pad={}", "a".repeat(LINK_MAX));
        for no in ["vortoone://pair?server=x&link=ABCD-EFGH", "vortoone://connectx?server=x", "other://connect?server=x",
                   "https://box.example/connect", "vortoone://connect?server=x y", "vortoone://connect?server=\u{7}x", "", long.as_str()] {
            assert_eq!(accepted_link(no), None, "{no}");
        }
    }

    #[test]
    fn pair_links_only_fill_in_a_https_home_and_a_twelve_letter_code() {
        let ok = "vortoone://pair?server=https%3A%2F%2Fhome.example&link=abcdefgh2345";
        assert_eq!(accepted_pair_link(ok), Some(("https://home.example".into(), "ABCDEFGH2345".into())));
        assert_eq!(accepted_pair_link("vortoone://pair?server=https%3A%2F%2Fhome.example%3A8443%2F&link=ABCDEFGH2345")
                   .map(|pair| pair.0).as_deref(), Some("https://home.example:8443"));
        for no in ["vortoone://pair?server=http%3A%2F%2Fhome.example&link=ABCDEFGH2345",          // 不是 https
                   "vortoone://pair?server=https%3A%2F%2Fu%3Ap%40home.example&link=ABCDEFGH2345",  // 带账号密码
                   "vortoone://pair?server=https%3A%2F%2Fhome.example%2Fx&link=ABCDEFGH2345",      // 带路径
                   "vortoone://pair?server=https%3A%2F%2Fhome.example&link=ABCD-EFGH",              // 码不对
                   "vortoone://pair?server=https%3A%2F%2Fhome.example&link=ABCDEFGH2341",           // 1 不在码表里
                   "vortoone://pair?server=https%3A%2F%2Fhome.example&link=ABCDEFGH2345&x=1",       // 多余参数
                   "vortoone://pair?server=https%3A%2F%2Fa.example&server=https%3A%2F%2Fb.example&link=ABCDEFGH2345",
                   "vortoone://connect?server=https%3A%2F%2Fhome.example", "other://pair?server=x&link=y", ""] {
            assert_eq!(accepted_pair_link(no), None, "{no}");
        }
    }

    #[test]
    fn pages_stay_on_the_server() {
        assert_eq!(page_path(None).unwrap(), "/");
        assert_eq!(page_path(Some("/login")).unwrap(), "/login");
        let invitation = "/invite/abc?mail=proof&join=1";
        assert_eq!(page_path(Some(invitation)).unwrap(), invitation);
        for bad in ["//evil.example/x", "https://evil.example", "/a\nb", "login"] {
            assert!(page_path(Some(bad)).is_err(), "{bad}");
        }
    }
}
