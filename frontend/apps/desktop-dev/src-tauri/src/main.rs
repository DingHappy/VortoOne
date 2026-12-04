#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod backend;
mod places;
mod reach;
mod shell;
mod model_settings;
#[cfg(target_os = "macos")]
mod opencode_handoff;
mod connector;
mod connector_secrets;
#[cfg(target_os = "linux")]
mod deb_update;
#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
mod gray_update;
#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
mod stable_update;
#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
mod update_progress;

use tauri::{
    menu::{Menu, SubmenuBuilder},
    webview::{DownloadEvent, NewWindowResponse},
    Manager, WebviewUrl, WebviewWindowBuilder,
};

const RELEASES: &str = "https://github.com/DingHappy/VortoOne/releases";
const STABLE: &str = "https://github.com/DingHappy/VortoOne/releases/latest";
#[cfg(target_os = "windows")]
const AI_CONTENT_REPORT_ADDRESS: &str = "service@vortotech.com";

fn is_stable_channel(config: &tauri::utils::config::Config) -> bool {
    config.identifier == "com.vorto.vortoone"
}

fn desktop_menu_name(config: &tauri::utils::config::Config) -> &'static str {
    if is_stable_channel(config) { "工作区" } else { "开发版" }
}

/// Keep these macOS windows alive when they are dismissed.
fn hides_on_close(label: &str) -> bool {
    cfg!(target_os = "macos") && matches!(label, LIVE | "welcome" | MODEL_SETTINGS_WINDOW)
}

fn desktop_window<'a>(
    app: &'a tauri::AppHandle,
    label: &str,
    url: WebviewUrl,
) -> WebviewWindowBuilder<'a, tauri::Wry, tauri::AppHandle> {
    let window = WebviewWindowBuilder::new(app, label, url);
    // WKWebView supports separate persistent stores on macOS 14 and later.
    // Keep a single stable store across this app's windows and releases.
    if cfg!(target_os = "macos") && is_stable_channel(app.config()) {
        return window.data_store_identifier([
            0x05, 0xd6, 0x30, 0x93, 0x9c, 0x2e, 0x4f, 0x95,
            0xb8, 0x08, 0x64, 0xe0, 0x64, 0xb5, 0xdd, 0x17,
        ]);
    }
    window
}

fn computer_download(url: &tauri::Url) -> bool {
    url.query().is_none() && url.fragment().is_none()
        && url.path().strip_prefix("/api/computers/downloads/").is_some_and(|id| {
            id.len() == 32 && id.bytes().all(|byte| byte.is_ascii_digit() || matches!(byte, b'a'..=b'f'))
        })
}
#[derive(Default)]
struct ConnectionGate(std::sync::Mutex<()>);
#[cfg(target_os = "macos")]
#[derive(Default)]
struct LiveFullscreen(std::sync::atomic::AtomicBool);
/// 主窗口现在打开的服务（scheme://host[:port]）。导航闸据此放行：只在这个服务自己的页面里走，别的交给系统浏览器。
/// 本机服务另记端口，盯授权请求的线程据此知道后端换没换。
#[derive(Clone, Default)]
struct LiveAddress(std::sync::Arc<std::sync::Mutex<(String, u16)>>);

impl LiveAddress {
    fn set(&self, port: u16) { self.set_origin(&backend::origin(port), port); }
    fn set_origin(&self, origin: &str, local_port: u16) {
        if let Ok(mut slot) = self.0.lock() { *slot = (origin.to_string(), local_port); }
    }
    fn reconnect_local(&self, previous: &str, port: u16) -> bool {
        let Ok(mut slot) = self.0.lock() else { return false; };
        if slot.0 != previous || slot.1 == 0 { return false; }
        *slot = (backend::origin(port), port);
        true
    }
    fn clear(&self) { self.set_origin("", 0); }
    fn port(&self) -> u16 { self.0.lock().map(|slot| slot.1).unwrap_or(0) }
    fn origin(&self) -> String { self.0.lock().map(|slot| slot.0.clone()).unwrap_or_default() }
    fn allows(&self, url: &tauri::Url) -> bool {
        let current = self.origin();
        !current.is_empty() && url.username().is_empty() && url.password().is_none()
            && places::origin(url.as_str()).is_some_and(|o| o == current)
    }

    #[cfg(target_os = "macos")]
    fn reopen_labels(&self) -> &'static [&'static str] {
        if self.origin().is_empty() { &["welcome"] } else { &[LIVE, "welcome"] }
    }
}

fn packaged_url(url: &tauri::Url) -> bool {
    if url.as_str() == "about:blank" {
        return true;
    }
    url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none()
        && ((url.scheme() == "tauri" && url.host_str() == Some("localhost"))
            || (url.scheme() == "http" && url.host_str() == Some("tauri.localhost")))
}

/// 严格校验打包静态页来源：必须是无端口/无凭据的打包 URL、精确匹配目标路径、且无 query/fragment。
pub(crate) fn packaged_page(url: &tauri::Url, expected_path: &str) -> bool {
    packaged_url(url)
        && url.path().strip_prefix('/') == Some(expected_path.trim_start_matches('/'))
        && url.query().is_none()
        && url.fragment().is_none()
}

#[derive(Debug, PartialEq, Eq)]
enum NewWindowAction {
    OpenExternal,
    NavigateLive,
    Deny,
}

fn is_native_action_path(path: &str) -> bool {
    path == SETUP_MODEL_PATH
        || path == NATIVE_UPDATE_CHECK_PATH
        || path.starts_with("/settings/native-open-codex/")
        || path.starts_with("/settings/native-open-opencode/")
        || path.starts_with("/settings/native-open-opencode-desktop/")
}

fn is_browser_sign_in(target: &tauri::Url, address: &LiveAddress) -> bool {
    address.allows(target)
        && target.path() == BROWSER_SIGN_IN_PATH
        && target.fragment().is_none()
}

fn classify_new_window(target: &tauri::Url, address: &LiveAddress) -> NewWindowAction {
    if is_browser_sign_in(target, address) {
        return NewWindowAction::OpenExternal;
    }
    if address.allows(target) {
        return if is_native_action_path(target.path()) {
            NewWindowAction::Deny
        } else {
            NewWindowAction::NavigateLive
        };
    }
    if matches!(target.scheme(), "https" | "http" | "mailto" | "tel")
        && !target.as_str().chars().any(char::is_control)
    {
        return NewWindowAction::OpenExternal;
    }
    NewWindowAction::Deny
}

fn show(
    app: &tauri::AppHandle,
    label: &str,
    path: &str,
    title: &str,
    width: f64,
    height: f64,
) -> tauri::Result<()> {
    if let Some(window) = app.get_webview_window(label) {
        if label == MODEL_SETTINGS_WINDOW && hides_on_close(label) {
            if window.is_minimized()? {
                window.unminimize()?;
            } else if !window.is_visible()? {
                window.reload()?;
            }
        }
        window.show()?;
        window.set_focus()?;
        return Ok(());
    }
    desktop_window(app, label, WebviewUrl::App(path.into()))
        .title(title)
        .inner_size(width, height)
        .min_inner_size(900.0_f64.min(width), 600.0_f64.min(height))
        .center()
        .on_navigation(packaged_url)
        .on_new_window(|_, _| NewWindowResponse::Deny)
        .build()?;
    Ok(())
}

fn show_versions(app: &tauri::AppHandle) -> tauri::Result<()> {
    if let Some(window) = app.get_webview_window("versions") {
        let _ = window.unminimize();
    }
    show(
        app,
        "versions",
        "versions.html",
        &format!("{} · 版本管理", app.package_info().name),
        900.0,
        660.0,
    )
}

const LIVE: &str = "live";
const MODEL_SETTINGS_WINDOW: &str = "model-settings";
const SETUP_MODEL_PATH: &str = "/onboarding/native-model-settings";
const NATIVE_UPDATE_CHECK_PATH: &str = "/settings/native-check-update";
const BROWSER_SIGN_IN_PATH: &str = "/desktop/sign-in";
const SIGNED_IN_PATH: &str = "/desktop/signed-in";

fn show_model_settings(app: &tauri::AppHandle) -> tauri::Result<()> {
    let open = |handle: &tauri::AppHandle| {
        show(handle, MODEL_SETTINGS_WINDOW, "model-settings.html", "配置模型", 620.0, 690.0)
    };
    if !hides_on_close(MODEL_SETTINGS_WINDOW) {
        return open(app);
    }
    // Serialize the visibility check and reopening on the AppKit thread.
    let handle = app.clone();
    app.run_on_main_thread(move || {
        if let Err(error) = open(&handle) {
            eprintln!("无法打开模型配置窗口: {error}");
        }
    })
}

fn ai_connections_target(mut url: tauri::Url) -> Option<tauri::Url> {
    places::origin(url.as_str())?;
    if let Some(org) = url.path().strip_prefix("/org/").and_then(|path| path.split('/').next())
        .filter(|org| org.len() == 36 && org.bytes().all(|byte| byte.is_ascii_hexdigit() || byte == b'-'))
    {
        let path = format!("/org/{org}/settings/usage");
        url.set_path(&path);
        url.set_query(Some("executors=1"));
    } else {
        url.set_path("/");
        url.set_query(Some("open=ai"));
    }
    url.set_fragment(None);
    Some(url)
}

fn show_ai_connections(app: &tauri::AppHandle) -> tauri::Result<()> {
    if let Some(window) = app.get_webview_window(LIVE) {
        if let Some(target) = ai_connections_target(window.url()?) {
            window.navigate(target)?;
            window.show()?;
            window.set_focus()?;
            return Ok(());
        }
    }
    let _ = shell::open_window(app, "welcome");
    Ok(())
}

#[cfg(target_os = "macos")]
const OPEN_PERSONAL_CODEX_PREFIX: &str = "/settings/native-open-codex/";

#[cfg(target_os = "macos")]
fn personal_codex_thread<'a>(
    source: &'a tauri::Url,
    target: &'a tauri::Url,
    live_origin: &str,
    managed_origin: &str,
) -> Option<(&'a str, &'a str, Option<&'a str>, &'a str)> {
    let (org, page) = source.path().strip_prefix("/org/")?.split_once('/')?;
    if !places::is_loopback(managed_origin)
        || live_origin != managed_origin
        || places::origin(source.as_str()).as_deref() != Some(managed_origin)
        || places::origin(target.as_str()).as_deref() != Some(managed_origin)
        || target.query().is_some()
        || target.fragment().is_some()
    {
        return None;
    }
    let uuid = |value: &str| value.len() == 36
        && value.bytes().enumerate().all(|(index, byte)| match index {
            8 | 13 | 18 | 23 => byte == b'-',
            _ => matches!(byte, b'0'..=b'9' | b'a'..=b'f'),
        });
    if !uuid(org) { return None; }
    let matches_query = |key: &str, value: &str, allows_missing: bool| {
        let mut matches = source.query_pairs().filter(|(name, _)| name.as_ref() == key);
        let matched = matches.next().map_or(allows_missing, |(_, actual)| actual.as_ref() == value);
        matched && matches.next().is_none()
    };
    let mut segments = target.path().strip_prefix(OPEN_PERSONAL_CODEX_PREFIX)?.split('/');
    let first = segments.next()?;
    let Some(session) = segments.next() else {
        // Older web bundles only know the original conversation's handoff route.
        let agent = page.strip_prefix("dm/agent/")?;
        return (uuid(agent) && uuid(first) && matches_query("sessionId", "default", true))
            .then_some((org, agent, None, first));
    };
    let thread = segments.next()?;
    if segments.next().is_some() || !uuid(first) || (session != "default" && !uuid(session)) || !uuid(thread) {
        return None;
    }
    let agent = first;
    let source_allowed = if page == "codex-sessions" {
        matches_query("agentId", agent, true)
    } else {
        page.strip_prefix("dm/agent/") == Some(agent)
            && matches_query("sessionId", session, session == "default")
    };
    source_allowed.then_some((org, agent, Some(session), thread))
}

#[cfg(target_os = "macos")]
fn open_personal_codex(app: &tauri::AppHandle, target: &tauri::Url) {
    let Some(port) = app.state::<backend::Backend>().local_port() else { return; };
    let managed = backend::origin(port);
    let Some(live) = app.get_webview_window(LIVE) else { return; };
    let Ok(source) = live.url() else { return; };
    let Some((org, agent, session, thread)) =
        personal_codex_thread(&source, target, &app.state::<LiveAddress>().origin(), &managed)
    else { return; };
    let Ok(data) = app.path().app_data_dir() else { return; };
    let Ok(token) = std::fs::read_to_string(data.join(places::OWNER_KEY_FILE)) else { return; };
    let token = token.trim();
    if token.len() != 64 || !token.bytes().all(|byte| byte.is_ascii_hexdigit())
        || !backend::ready_codex_thread(port, token, org, agent, session, thread)
    {
        return;
    }
    if let Err(error) = tauri_plugin_opener::open_url(format!("codex://threads/{thread}"), None::<&str>) {
        eprintln!("无法在 Codex 中打开会话: {error}");
    }
}

fn setup_model_navigation(source: &tauri::Url, target: &tauri::Url, live_origin: &str, managed_origin: &str) -> bool {
    let workspace_page = source.path().strip_prefix("/org/")
        .and_then(|path| path.split_once('/'))
        .is_some_and(|(org, page)| !org.is_empty() && matches!(page, "home" | "settings/usage"));
    (source.path() == "/onboarding" || workspace_page)
        && target.path() == SETUP_MODEL_PATH
        && target.query().is_none() && target.fragment().is_none()
        && live_origin == managed_origin
        && places::origin(source.as_str()).as_deref() == Some(managed_origin)
        && places::origin(target.as_str()).as_deref() == Some(managed_origin)
}

fn open_setup_model_settings(app: &tauri::AppHandle, target: &tauri::Url) {
    let Some(managed) = app.state::<backend::Backend>().local_origin() else { return; };
    let Some(live) = app.get_webview_window(LIVE) else { return; };
    let Ok(source) = live.url() else { return; };
    let Ok(data) = app.path().app_data_dir() else { return; };
    if setup_model_navigation(&source, target, &app.state::<LiveAddress>().origin(), &managed)
        && (source.path() != "/onboarding" || places::desktop_setup_at_model(&data.join("home"))) {
        if let Err(error) = show_model_settings(app) {
            eprintln!("无法打开模型配置窗口: {error}");
        }
    }
}

#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
fn native_update_origin(url: &tauri::Url, live_origin: &str, managed_origin: &str) -> bool {
    places::is_loopback(managed_origin)
        && live_origin == managed_origin
        && places::origin(url.as_str()).as_deref() == Some(managed_origin)
}

#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
fn native_update_navigation(
    source: &tauri::Url,
    target: &tauri::Url,
    live_origin: &str,
    managed_origin: &str,
) -> bool {
    let workspace_about = source.path().strip_prefix("/org/")
        .and_then(|path| path.split_once('/'))
        .is_some_and(|(org, page)| !org.is_empty() && page == "settings/about");
    workspace_about
        && target.path() == NATIVE_UPDATE_CHECK_PATH
        && target.query().is_none()
        && target.fragment().is_none()
        && native_update_origin(source, live_origin, managed_origin)
        && places::origin(target.as_str()).as_deref() == Some(managed_origin)
}

#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
fn native_update_origin_for(app: &tauri::AppHandle) -> Option<String> {
    if !is_stable_channel(app.config()) || !stable_update::supported() {
        return None;
    }
    app.state::<backend::Backend>().local_origin()
}

#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
fn advertise_native_update(window: &tauri::WebviewWindow, page: &tauri::Url) {
    let app = window.app_handle();
    let Some(managed) = native_update_origin_for(app) else { return; };
    if native_update_origin(page, &app.state::<LiveAddress>().origin(), &managed) {
        let Ok(origin_json) = serde_json::to_string(&managed) else { return; };
        // The WebView may navigate again before evaluation reaches the document.
        let _ = window.eval(format!(
            "if (window.location.origin === {origin_json}) {{
                window.__vortooneNativeUpdateCheck = true;
                window.dispatchEvent(new Event('vortoone:native-update-check-availability'));
            }}"
        ));
    }
}

#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
fn check_update_from_about(app: &tauri::AppHandle, target: &tauri::Url) {
    let Some(managed) = native_update_origin_for(app) else { return; };
    let Some(live) = app.get_webview_window(LIVE) else { return; };
    let Ok(source) = live.url() else { return; };
    if native_update_navigation(&source, target, &app.state::<LiveAddress>().origin(), &managed) {
        stable_update::check(app.clone(), true);
    }
}

fn live_window_capability(port: u16) -> tauri::ipc::CapabilityBuilder {
    live_window_capability_for(&backend::origin(port), &format!("dev-live-window-{port}"))
}

/// 主窗口里服务自己的页面只能拖动、双击标题栏放大窗口；拿不到任何宿主命令。
fn live_window_capability_for(origin: &str, id: &str) -> tauri::ipc::CapabilityBuilder {
    tauri::ipc::CapabilityBuilder::new(id)
        .local(false)
        .remote(format!("{origin}/*"))
        .webview(LIVE)
        .permission("core:window:allow-start-dragging")
        .permission("core:window:allow-internal-toggle-maximize")
}

/// 优先启动随包后端；源码模式只供未打包运行时的开发环境使用。
/// 在后台线程里跑：后端冷启动要几秒到几十秒，不能卡住界面。
fn connect(app: tauri::AppHandle) {
    start_backend(app, true);
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum BackendStart {
    Workspace,
    Background,
    ReloadModels,
}

fn start_backend(app: tauri::AppHandle, open_workspace: bool) {
    let mode = if open_workspace { BackendStart::Workspace } else { BackendStart::Background };
    spawn_backend_start(app, mode);
}

fn reload_model_settings(app: tauri::AppHandle) {
    spawn_backend_start(app, BackendStart::ReloadModels);
}

fn spawn_backend_start(app: tauri::AppHandle, mode: BackendStart) {
    std::thread::spawn(move || {
        if let Err(error) = start_backend_now(&app, mode) {
            eprintln!("连接后端失败: {error}");
            let message = format!("{} · 没有连上后端：{error}", app.package_info().name);
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.set_title(&message);
            }
        }
    });
}

fn connect_now(app: &tauri::AppHandle) -> Result<(), String> {
    start_backend_now(app, BackendStart::Workspace)
}

fn should_reload_local(config: &std::path::Path, data: &std::path::Path) -> bool {
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
        .map(|duration| duration.as_millis() as u64).unwrap_or(0);
    places::read_local(config, data).should_start(now)
}

fn start_backend_now(app: &tauri::AppHandle, mode: BackendStart) -> Result<(), String> {
    let gate = app.state::<ConnectionGate>();
    let _guard = gate.0.lock().map_err(|_| "本机服务状态不可用，请稍后重试。")?;
    let config_dir = app.path().app_config_dir().map_err(|e| e.to_string())?;
    let data = app.path().app_data_dir().map_err(|e| e.to_string())?;
    let backend = app.state::<backend::Backend>();
    let previous_origin = if mode == BackendStart::ReloadModels {
        let Some(origin) = backend.local_origin().filter(|_| should_reload_local(&config_dir, &data)) else {
            return Ok(());
        };
        Some(origin)
    } else {
        None
    };
    let resources = app.path().resource_dir().map_err(|e| e.to_string())?;
    let ui = resources.join("web");
    let runtime = resources.join("runtime").join(backend::BUNDLED_RUNTIME);
    let env_file = model_settings::env_file(&config_dir, &data);
    let config = if runtime.is_file() { None } else {
        let Ok(text) = std::fs::read_to_string(config_dir.join(backend::CONFIG_FILE)) else { return Ok(()); };
        let mut config = backend::parse_config(&text)?;
        if let Some(path) = &env_file {
            config.env_file = Some(path.clone());
        }
        Some(config)
    };
    std::fs::create_dir_all(&data).map_err(|e| e.to_string())?;
    backend.stop();
    shell::set_phase(app, "starting");
    let key = backend::owner_key(&data.join(places::OWNER_KEY_FILE))?;
    let started = if let Some(config) = config {
        backend::start(&config, &data.join("home"), &ui, &data.join("backend.log"), &key)
    } else {
        backend::start_bundled(
            &runtime, env_file.as_deref(), &data.join("home"), &ui, &data.join("backend.log"), &key,
            &app.package_info().version.to_string(),
        )
    };
    let (mut child, port, token, native) = match started {
        Ok(found) => found,
        Err(error) => {
            shell::set_phase(app, "failing");
            return Err(error);
        }
    };
    if previous_origin.is_some() && !should_reload_local(&config_dir, &data) {
        let _ = child.kill();
        let _ = child.wait();
        shell::set_phase(app, "stopped");
        return Ok(());
    }
    if let Err(error) = shell::local_started(app, port) {
        let _ = child.kill();
        let _ = child.wait();
        return Err(error);
    }
    backend.install(child, native)?;
    if previous_origin.is_some() && !should_reload_local(&config_dir, &data) {
        backend.stop();
        shell::set_phase(app, "stopped");
        return Ok(());
    }
    let address = app.state::<LiveAddress>();
    let showing_local = previous_origin.as_ref().is_some_and(|origin| {
        address.origin() == *origin && places::read_servers(&config_dir).current.as_deref()
            .is_none_or(|current| places::read_local(&config_dir, &data).owns_server(current))
    });
    if mode == BackendStart::Background || (mode == BackendStart::ReloadModels && !showing_local) {
        connector::resume(app.clone());
        return Ok(());
    }
    let outcome = (|| {
        let url: tauri::Url = backend::sign_in_url(port, &token)?.parse().map_err(|_| "登录地址无效".to_string())?;
        app.add_capability(live_window_capability(port)).map_err(|e| e.to_string())?;
        if let Some(previous) = previous_origin.as_deref() {
            if !address.reconnect_local(previous, port) { return Ok(()); }
        } else {
            address.set(port);
        }
        watch_consents(app.clone(), port, token.clone());
        show_live(app, url)
    })();
    if outcome.is_ok() || mode == BackendStart::ReloadModels { connector::resume(app.clone()); }
    else { backend.stop(); }
    outcome
}

#[cfg(target_os = "macos")]
fn sync_live_fullscreen(window: &tauri::WebviewWindow, force: bool) {
    if window.label() != LIVE {
        return;
    }
    let Ok(fullscreen) = window.is_fullscreen() else { return; };
    let state = window.app_handle().state::<LiveFullscreen>();
    let previous = state.0.swap(fullscreen, std::sync::atomic::Ordering::Relaxed);
    if force || previous != fullscreen {
        let flag = if fullscreen { "true" } else { "false" };
        let _ = window.eval(format!(
            "document.documentElement?.toggleAttribute('data-fullscreen', {flag});"
        ));
    }
}

fn desktop_titlebar_script() -> String {
    let platform = if cfg!(target_os = "macos") {
        "mac"
    } else {
        std::env::consts::OS
    };
    #[cfg(target_os = "macos")]
    let desktop_opencode = opencode_handoff::desktop_available();
    #[cfg(not(target_os = "macos"))]
    let desktop_opencode = false;
    let script = include_str!("../../desktop-titlebar.js");
    let platform_json = serde_json::to_string(platform).unwrap_or_else(|_| "\"mac\"".into());
    format!("((platform, desktopOpenCode) => {{\n{script}\n}})({platform_json}, {desktop_opencode});")
}

/// 主窗口打开 url（本机服务的交接登录地址，或别处服务的页面）。已开着就原地导航。
fn show_live(app: &tauri::AppHandle, url: tauri::Url) -> Result<(), String> {
    let handle = app.clone();
    app.run_on_main_thread(move || {
        let address = handle.state::<LiveAddress>().inner().clone();
        if !address.allows(&url) {
            return;
        }
        if let Some(window) = handle.get_webview_window(LIVE) {
            // 同名 WebView 销毁后的异步清理会影响刚重建的窗口；重连只导航现有窗口。
            // 导航闸读取当前端口，仍不允许旧服务或其它本机地址进入主窗口。
            if let Err(error) = window.navigate(url) {
                eprintln!("无法重新连接主窗口: {error}");
            }
            let _ = window.show();
            let _ = window.set_focus();
            return;
        }
        let download_address = address.clone();
        let new_window_address = address.clone();
        let new_window_handle = handle.clone();
        let setup_handle = handle.clone();
        let builder = desktop_window(&handle, LIVE, WebviewUrl::External(url))
            .title(&handle.package_info().name)
            .initialization_script(desktop_titlebar_script())
            .inner_size(1440.0, 960.0)
            .min_inner_size(900.0, 600.0)
            .center()
            // 窗口只在后端自己的地址里走；外部链接交给系统浏览器
            .on_navigation(move |target| {
                #[cfg(target_os = "macos")]
                if opencode_handoff::is_handoff_path(target.path()) {
                    if address.allows(target) {
                        let app = setup_handle.clone();
                        let target = target.clone();
                        tauri::async_runtime::spawn_blocking(move || opencode_handoff::open(&app, &target));
                    }
                    return false;
                }
                #[cfg(target_os = "macos")]
                if target.path().starts_with(OPEN_PERSONAL_CODEX_PREFIX) {
                    if address.allows(target) {
                        let app = setup_handle.clone();
                        let target = target.clone();
                        tauri::async_runtime::spawn_blocking(move || open_personal_codex(&app, &target));
                    }
                    return false;
                }
                if target.path() == NATIVE_UPDATE_CHECK_PATH {
                    #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
                    if address.allows(target) {
                        // WebView2 must finish the navigation callback before querying the window.
                        let app = setup_handle.clone();
                        let target = target.clone();
                        tauri::async_runtime::spawn_blocking(move || check_update_from_about(&app, &target));
                    }
                    return false;
                }
                if target.path() == SETUP_MODEL_PATH && address.allows(target) {
                    // WebView2 must finish this navigation callback before opening another window.
                    let app = setup_handle.clone();
                    let target = target.clone();
                    tauri::async_runtime::spawn_blocking(move || open_setup_model_settings(&app, &target));
                    return false;
                }
                if is_browser_sign_in(target, &address) {
                    let _ = tauri_plugin_opener::open_url(target.as_str(), None::<&str>);
                    return false;
                }
                if address.allows(target) {
                    if target.path() == SIGNED_IN_PATH {
                        let app = setup_handle.clone();
                        let _ = setup_handle.run_on_main_thread(move || {
                            if let Some(window) = app.get_webview_window(LIVE) {
                                let _ = window.show();
                                let _ = window.unminimize();
                                let _ = window.set_focus();
                            }
                        });
                    }
                    return true;
                }
                if matches!(target.scheme(), "https" | "http") {
                    let _ = tauri_plugin_opener::open_url(target.as_str(), None::<&str>);
                }
                false
            })
            .on_new_window(move |target, _| {
                match classify_new_window(&target, &new_window_address) {
                    NewWindowAction::OpenExternal => {
                        let _ = tauri_plugin_opener::open_url(target.as_str(), None::<&str>);
                    }
                    NewWindowAction::NavigateLive => {
                        let app = new_window_handle.clone();
                        let _ = new_window_handle.run_on_main_thread(move || {
                            if let Some(window) = app.get_webview_window(LIVE) {
                                let _ = window.navigate(target);
                            }
                        });
                    }
                    NewWindowAction::Deny => {}
                }
                NewWindowResponse::Deny
            })
            .on_download(move |window, event| match event {
                DownloadEvent::Requested { url, destination } => {
                    download_address.allows(&url) && computer_download(&url)
                        && window.app_handle().path().download_dir().ok()
                            .is_some_and(|directory| destination.parent() == Some(directory.as_path()))
                        && !destination.exists()
                }
                _ => true,
            });
        #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
        let builder = builder.on_page_load(|window, payload| {
            if matches!(payload.event(), tauri::webview::PageLoadEvent::Finished) {
                advertise_native_update(&window, payload.url());
                #[cfg(target_os = "macos")]
                sync_live_fullscreen(&window, true);
            }
        });
        #[cfg(target_os = "macos")]
        let builder = builder
            .title_bar_style(tauri::TitleBarStyle::Overlay)
            .hidden_title(true)
            .traffic_light_position(tauri::LogicalPosition::new(18.0, 18.0));
        let built = builder.build();
        match built {
            // 连上了：预览窗口让位（菜单里仍可打开）
            Ok(_) => {
                if let Some(preview) = handle.get_webview_window("main") {
                    let _ = preview.close();
                }
            }
            Err(error) => eprintln!("无法打开主窗口: {error}"),
        }
    })
    .map_err(|e| e.to_string())
}

const CONSENT: &str = "consent";

/// Claude Code 这类本机 AI 应用登录时会打开 `/autorizar` 确认页，可主人在系统浏览器里登录不了
/// （主人令牌只在本进程手里）。这里盯着后端：本机应用一发起授权，就在已登录的小窗口里打开确认页。
/// 点「允许」后页面跳往应用的回调地址，那是别的地址，交给系统浏览器送到应用手里，小窗口随即关掉。
/// 后端换了端口（重连）就停下，由新连接自己的线程接着看。
fn watch_consents(app: tauri::AppHandle, port: u16, token: String) {
    std::thread::spawn(move || {
        let mut opened = std::collections::HashSet::new();
        loop {
            std::thread::sleep(std::time::Duration::from_millis(1500));
            if app.state::<LiveAddress>().port() != port {
                return;
            }
            for id in backend::consent_requests(port, &token) {
                if opened.insert(id.clone()) {
                    open_consent(&app, port, &id);
                }
            }
        }
    });
}

fn open_consent(app: &tauri::AppHandle, port: u16, id: &str) {
    let Ok(url) = backend::consent_url(port, id).parse::<tauri::Url>() else { return; };
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        if let Some(window) = handle.get_webview_window(CONSENT) {
            let _ = window.navigate(url);
            let _ = window.show();
            let _ = window.set_focus();
            return;
        }
        let closer = handle.clone();
        let built = desktop_window(&handle, CONSENT, WebviewUrl::External(url))
            .title("连接 AI 应用")
            .inner_size(560.0, 760.0)
            .center()
            .on_navigation(move |target| {
                if backend::own_page(target, port) {
                    return true;
                }
                // 应用的回调（本机回环或 cursor://）：交给系统去打开，确认页的事办完了
                if matches!(target.scheme(), "https" | "http" | "cursor") {
                    let _ = tauri_plugin_opener::open_url(target.as_str(), None::<&str>);
                    let later = closer.clone();
                    let _ = closer.run_on_main_thread(move || {
                        if let Some(window) = later.get_webview_window(CONSENT) {
                            let _ = window.close();
                        }
                    });
                }
                false
            })
            .on_new_window(|_, _| NewWindowResponse::Deny)
            .build();
        match built {
            Ok(window) => { let _ = window.set_focus(); }
            Err(error) => eprintln!("无法打开授权确认窗口: {error}"),
        }
    });
}

fn main() {
    let context = tauri::generate_context!();
    #[cfg(target_os = "windows")]
    let context = {
        let mut context = context;
        if stable_update::is_msix() {
            use tauri::utils::config::AppDirectoriesOverride;
            // The two installers can coexist. Never open the NSIS user's database from both apps.
            context.config_mut().app.app_directories_override = Some(AppDirectoriesOverride::Root(
                "$LOCALDATA/com.vorto.vortoone/store-home".into(),
            ));
        }
        context
    };
    if std::env::args_os().any(|arg| arg == "--check-standalone") {
        #[cfg(any(target_os = "windows", target_os = "linux"))]
        if is_stable_channel(context.config()) && !stable_update::supported() && !stable_update::is_msix() {
            eprintln!("安装验收失败：正式版安装包缺少更新组件所需的安装类型。");
            std::process::exit(1);
        }
        let result = tauri::utils::platform::resource_dir(context.package_info(), &tauri::utils::Env::default())
            .map_err(|error| error.to_string())
            .and_then(|resources| backend::verify_standalone(&resources, &context.package_info().version.to_string()));
        match result {
            #[cfg(target_os = "windows")]
            Ok(()) if stable_update::is_msix() => println!(
                "{{\"standalone\":true,\"freshProfile\":true,\"login\":true,\"ui\":true,\"inferenceSent\":false,\"msix\":true,\"nativeUpdater\":{}}}",
                stable_update::supported(),
            ),
            Ok(()) => println!("{{\"standalone\":true,\"freshProfile\":true,\"login\":true,\"ui\":true,\"inferenceSent\":false}}"),
            Err(error) => { eprintln!("安装验收失败：{error}"); std::process::exit(1); }
        }
        return;
    }
    let builder = tauri::Builder::default().plugin(tauri_plugin_dialog::init());
    #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
    let builder = if is_stable_channel(context.config()) && stable_update::supported() {
        builder
            .manage(stable_update::UpdateGate::default())
            .plugin(tauri_plugin_updater::Builder::new().build())
    } else {
        builder
    };
    #[cfg(target_os = "macos")]
    let builder = builder.manage(LiveFullscreen::default());
    builder
        .manage(backend::Backend::default())
        .manage(ConnectionGate::default())
        .manage(LiveAddress::default())
        .manage(shell::ShellState::default())
        .manage(connector::ConnectorManager::default())
        .invoke_handler(tauri::generate_handler![
            #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
            gray_update::gray_update_status,
            #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
            gray_update::gray_update_machine_code,
            #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
            gray_update::gray_update_enroll,
            #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
            gray_update::gray_update_open_versions,
            #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
            gray_update::gray_update_leave,
            #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
            gray_update::gray_update_check,
            #[cfg(any(target_os = "windows", target_os = "linux"))]
            gray_update::gray_update_open_enrollment,
            model_settings::model_settings_get, model_settings::model_settings_save,
            model_settings::model_settings_set_default,
            #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
            model_settings::model_settings_list_models,
            connector::computers_get, connector::computer_pair_preview, connector::computer_pair_confirm,
            connector::computer_remove, connector::computers_open, connector::computer_folder_settings,
            connector::pair_link_take,
            connector::computer_browser_share,
            connector::computer_desktop_share,
            connector::task_browser_enabled, connector::task_browser_set,
            shell::servers_get, shell::server_choose, shell::server_remove, shell::server_sign_out, shell::workspaces_get,
            shell::welcome_mode_take, shell::welcome_add, shell::discover, shell::link_take, shell::open_external,
            shell::show_window, shell::hide_window, shell::app_info, shell::quit_app, shell::reveal_folder,
            shell::local_server_status, shell::local_server_install, shell::local_server_cancel, shell::local_server_start,
            shell::local_server_stop, shell::local_server_restart, shell::local_server_reach, shell::local_server_backup,
            shell::local_server_backups_set, shell::local_server_restore, shell::local_server_erase,
            shell::local_server_diagnostics, shell::tailscale_status, shell::tailscale_open, shell::keep_running,
            shell::runners_list, shell::pick_folder, shell::setup_state_get, shell::notch_info, shell::notch_place,
            shell::autostart_get, shell::update_install, shell::screen_access, shell::screen_request, shell::disk_access,
            shell::pair_ask, shell::runner_send, shell::runner_remove, shell::set_tray_state, shell::tray_visible,
            shell::notify, shell::update_cancel, shell::notch_set, shell::this_mac_reply, shell::app_menu_set,
            shell::this_mac_listening, shell::notify_site_set, shell::local_server_reach_stop, shell::local_server_usage,
            shell::local_server_sync, shell::open_system_settings, shell::privacy_open, shell::setup_state_set,
            shell::autostart_set, shell::network_ask, shell::runner_add, shell::pair_link_info, shell::site_fetch,
            shell::open_versions, shell::open_model_settings, shell::open_computers, shell::check_native_update,
        ])
        // macOS：关掉这些窗口只是藏起来；⌘Q 才退出 App。
        .on_window_event(|window, event| match event {
            tauri::WindowEvent::CloseRequested { api, .. } if hides_on_close(window.label()) => {
                api.prevent_close();
                let _ = window.hide();
            }
            #[cfg(target_os = "macos")]
            tauri::WindowEvent::Resized(_) if window.label() == LIVE => {
                if let Some(live) = window.app_handle().get_webview_window(LIVE) {
                    sync_live_fullscreen(&live, false);
                }
            }
            _ => {}
        })
        .setup(|app| {
            let stable = is_stable_channel(app.config());
            let menu = Menu::default(app.handle())?;
            let mut product_menu = SubmenuBuilder::new(app, desktop_menu_name(app.config()))
                .text("connect", "连接本机后端")
                .text("models", "模型配置…")
                .text("executors", "AI 接入…")
                .text("computers", "连接的电脑…")
                .separator();
            if !stable {
                product_menu = product_menu
                    .text("desktop", "桌面界面（示例数据）")
                    .text("characters", "史莱姆外观");
            }
            product_menu = product_menu
                .text("settings", "偏好设置…")
                .text("welcome", "添加或切换服务…")
                .text("move-out", "搬家：导出并停用这里…")
                .text("move-in", "从搬家包导入…");
            if !stable {
                product_menu = product_menu.text("preferences", "偏好设置预览（示例数据）");
            }
            product_menu = product_menu.separator().text("versions", "版本管理");
            if stable {
                #[cfg(target_os = "windows")]
                if stable_update::is_msix() {
                    product_menu = product_menu.text("report-ai-content", "举报 AI 生成内容…");
                }
                #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
                if stable_update::supported() {
                    product_menu = product_menu.text("check-update", "检查更新…");
                }
                #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
                if !stable_update::is_msix() {
                    product_menu = product_menu.text("stable", "下载最新版本…");
                }
            } else {
                product_menu = product_menu
                    .text("stable", "公开稳定版下载…")
                    .text("releases", "管理 GitHub 发布…");
            }
            menu.append(&product_menu.build()?)?;
            app.set_menu(menu)?;
            app.add_capability(shell::capability())?;
            let bundled = app.path().resource_dir()?
                .join("runtime").join(backend::BUNDLED_RUNTIME).is_file();
            if stable && !bundled {
                return Err(std::io::Error::other("正式版缺少随包后端，请重新安装 VortoOne").into());
            }
            connector::resume(app.handle().clone());
            // 先打开哪个：上次选的服务；什么都还没选就是首次引导（HOME_AND_MEMBERS_DESIGN 第 4 节）
            let (config, data) = (app.path().app_config_dir()?, app.path().app_data_dir()?);
            let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_millis() as u64).unwrap_or(0);
            match places::opening(&places::read_servers(&config), &places::read_local(&config, &data), now) {
                places::Opening::Local => {
                    show(
                        app.handle(),
                        "main",
                        if bundled { "starting.html" } else { "index.html?lang=zh-Hans" },
                        if bundled { &app.package_info().name } else { "VortoOne Dev · 界面预览" },
                        1440.0,
                        960.0,
                    )?;
                    connect(app.handle().clone());
                }
                places::Opening::Remote(server) => {
                    if let Err(error) = shell::open_remote(app.handle(), &server, None) {
                        eprintln!("无法打开 {server}: {error}");
                        shell::open_window(app.handle(), "welcome").map_err(std::io::Error::other)?;
                    }
                }
                places::Opening::Welcome => shell::open_window(app.handle(), "welcome").map_err(std::io::Error::other)?,
            }
            #[cfg(any(target_os = "windows", target_os = "linux"))]
            if stable && stable_update::supported() {
                stable_update::check(app.handle().clone(), false);
            }
            #[cfg(target_os = "macos")]
            if stable && gray_update::check_at_startup(app.handle()) {
                stable_update::check(app.handle().clone(), false);
            }
            Ok(())
        })
        .on_menu_event(|app, event| {
            let result = match event.id().as_ref() {
                #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
                "check-update" if is_stable_channel(app.config()) && stable_update::supported() => {
                    stable_update::check(app.clone(), true);
                    return;
                }
                "connect" => {
                    connect(app.clone());
                    return;
                }
                "models" => show_model_settings(app),
                "executors" => show_ai_connections(app),
                "computers" => {
                    if let Err(error) = connector::open(app) { eprintln!("{error}"); }
                    return;
                }
                "move-out" => {
                    shell::move_out(app.clone());
                    return;
                }
                "move-in" => {
                    shell::move_in(app.clone());
                    return;
                }
                #[cfg(target_os = "windows")]
                "report-ai-content" if stable_update::is_msix() => {
                    use tauri_plugin_dialog::{DialogExt, MessageDialogKind};
                    let url = format!("mailto:{AI_CONTENT_REPORT_ADDRESS}?subject=VortoOne%20AI%20content%20report");
                    if tauri_plugin_opener::open_url(url, None::<&str>).is_err() {
                        app.dialog()
                            .message(format!("请将要举报的 AI 生成内容发到 {AI_CONTENT_REPORT_ADDRESS}。"))
                            .title("举报 AI 生成内容")
                            .kind(MessageDialogKind::Info)
                            .show(|_| {});
                    }
                    return;
                }
                "settings" | "welcome" => {
                    if let Err(error) = shell::open_window(app, if event.id().as_ref() == "settings" { "prefs" } else { "welcome" }) {
                        eprintln!("无法打开窗口: {error}");
                    }
                    return;
                }
                "desktop" if !is_stable_channel(app.config()) => show(
                    app,
                    "main",
                    "index.html?lang=zh-Hans",
                    "VortoOne Dev · 界面预览",
                    1440.0,
                    960.0,
                ),
                "characters" if !is_stable_channel(app.config()) => show(
                    app,
                    "characters",
                    "character-lab.html",
                    "VortoOne Dev · 史莱姆外观",
                    1280.0,
                    960.0,
                ),
                "preferences" if !is_stable_channel(app.config()) => show(
                    app,
                    "preferences",
                    "windows/index.html?window=prefs&scenario=selfhost&lang=zh-Hans&bare=1",
                    "VortoOne Dev · 偏好设置预览",
                    1100.0,
                    800.0,
                ),
                "versions" => show_versions(app),
                "stable" | "releases" => {
                    let url = if event.id().as_ref() == "stable" {
                        STABLE
                    } else {
                        RELEASES
                    };
                    if let Err(error) = tauri_plugin_opener::open_url(url, None::<&str>) {
                        eprintln!("无法打开发布页: {error}");
                    }
                    return;
                }
                _ => return,
            };
            if let Err(error) = result {
                eprintln!("无法打开 VortoOne 窗口: {error}");
            }
        })
        .build(context)
        .expect("VortoOne failed to start")
        .run(|app, event| match event {
            // 退出时带走后端；被强杀时由后端看监护进程 pid 自己退出
            tauri::RunEvent::Exit => {
                app.state::<connector::ConnectorManager>().stop();
                app.state::<backend::Backend>().stop();
            }
            // 点 Dock 图标而没有窗口在显示：只恢复仍有连接地址的主窗口，清空后回欢迎页。
            #[cfg(target_os = "macos")]
            tauri::RunEvent::Reopen { has_visible_windows: false, .. } => {
                let address = app.state::<LiveAddress>();
                if let Some(window) = address.reopen_labels().iter().find_map(|label| app.get_webview_window(label)) {
                    let _ = window.show();
                    let _ = window.unminimize();
                    let _ = window.set_focus();
                }
            }
            // Info.plist 登记的链接，冷启动时也走这里。
            #[cfg(target_os = "macos")]
            tauri::RunEvent::Opened { urls } => {
                for url in urls {
                    if gray_update::accepted_enrollment_link(url.as_str()) {
                        if let Err(error) = gray_update::open_enrollment(app) {
                            eprintln!("无法打开设备登记窗口: {error}");
                        }
                        continue;
                    }
                    shell::receive_link(app, url.as_str());
                }
            }
            _ => {}
        });
}

#[cfg(test)]
mod tests {
    #[test]
    #[cfg(target_os = "macos")]
    fn personal_codex_handoff_keeps_the_original_route_and_checks_the_explicit_session() {
        let origin = "http://127.0.0.1:4321";
        let org = "00000000-0000-0000-0000-000000000001";
        let agent = "00000000-0000-0000-0000-000000000002";
        let session = "00000000-0000-0000-0000-000000000003";
        let thread = "00000000-0000-0000-0000-000000000004";
        let dm = format!("{origin}/org/{org}/dm/agent/{agent}");
        let manager = format!("{origin}/org/{org}/codex-sessions");
        let legacy: tauri::Url = format!("{origin}{OPEN_PERSONAL_CODEX_PREFIX}{thread}").parse().unwrap();
        let handoff: tauri::Url = format!("{origin}{OPEN_PERSONAL_CODEX_PREFIX}{agent}/{session}/{thread}")
            .parse().unwrap();
        let original: tauri::Url = dm.parse().unwrap();
        let selected: tauri::Url = format!("{dm}?sessionId={session}").parse().unwrap();
        let list: tauri::Url = format!("{manager}?agentId={agent}").parse().unwrap();
        assert_eq!(personal_codex_thread(&original, &legacy, origin, origin), Some((org, agent, None, thread)));
        assert_eq!(personal_codex_thread(&selected, &handoff, origin, origin), Some((org, agent, Some(session), thread)));
        assert_eq!(personal_codex_thread(&list, &handoff, origin, origin), Some((org, agent, Some(session), thread)));
        assert!(personal_codex_thread(&selected, &legacy, origin, origin).is_none());
        for wrong in [
            dm.clone(),
            format!("{dm}?sessionId={session}&sessionId=default"),
            format!("{dm}?sessionId={thread}"),
            format!("{manager}?agentId={thread}"),
            format!("{manager}?agentId={agent}&agentId={thread}"),
            format!("{origin}/org/{org}/home"),
        ] {
            assert!(personal_codex_thread(&wrong.parse().unwrap(), &handoff, origin, origin).is_none());
        }
        let spoof: tauri::Url = format!("{handoff}?sessionId=default").parse().unwrap();
        assert!(personal_codex_thread(&selected, &spoof, origin, origin).is_none());
        assert!(personal_codex_thread(&selected, &handoff, "http://127.0.0.1:4322", origin).is_none());
    }

    use super::*;

    #[test]
    fn closing_the_main_welcome_or_model_settings_window_hides_it_on_macos_only() {
        for label in [LIVE, "welcome", MODEL_SETTINGS_WINDOW] {
            assert_eq!(hides_on_close(label), cfg!(target_os = "macos"));
        }
        for label in ["prefs", "models", "computers", "versions"] {
            assert!(!hides_on_close(label));
        }
    }

    #[test]
    #[cfg(any(target_os = "macos", target_os = "linux", target_os = "windows"))]
    fn native_titlebar_script_receives_the_build_platform() {
        #[cfg(target_os = "macos")]
        let expected = "mac";
        #[cfg(target_os = "linux")]
        let expected = "linux";
        #[cfg(target_os = "windows")]
        let expected = "windows";
        let script = desktop_titlebar_script();
        assert!(script.ends_with(&format!("}})({expected:?}, false);"))
            || (cfg!(target_os = "macos") && script.ends_with(&format!("}})({expected:?}, true);"))));
    }

    #[test]
    fn download_matches_only_a_transfer_id_without_parameters() {
        let id = "a".repeat(32);
        let prefix = "https://home.example/api/computers/downloads/";
        let url = tauri::Url::parse(&format!("{prefix}{id}")).unwrap();
        assert!(computer_download(&url));
        for tail in [format!("{id}/extra"), format!("{id}?next=1"), format!("{id}#preview"), "x".repeat(32)] {
            assert!(!computer_download(&tauri::Url::parse(&format!("{prefix}{tail}")).unwrap()));
        }
    }

    #[test]
    fn reconnect_navigation_uses_the_current_backend_and_rejects_the_old_port() {
        let address = LiveAddress::default();
        address.set(4321);
        let nav = address.clone();
        assert!(nav.allows(&"http://127.0.0.1:4321/home".parse().unwrap()));
        address.set(4322);
        assert!(nav.allows(&"http://127.0.0.1:4322/api/auth/handover/code".parse().unwrap()));
        for rejected in ["http://127.0.0.1:4321/", "http://localhost:4322/", "https://example.test/"] {
            assert!(!nav.allows(&rejected.parse().unwrap()));
        }
    }

    #[test]
    fn model_reload_moves_the_managed_window_and_keeps_a_new_selection() {
        let address = LiveAddress::default();
        let old = backend::origin(4000);
        address.set(4000);
        assert!(address.reconnect_local(&old, 4001));
        assert_eq!(address.origin(), backend::origin(4001));
        assert_eq!(address.port(), 4001);

        for other in ["https://workspace.example.test", "http://127.0.0.1:5000"] {
            address.set_origin(other, 0);
            assert!(!address.reconnect_local(&backend::origin(4001), 4002));
            assert_eq!(address.origin(), other);
        }
    }

    #[test]
    #[cfg(target_os = "macos")]
    fn resetting_live_address_stops_old_navigation_and_reopens_welcome() {
        let address = LiveAddress::default();
        let watcher = address.clone();
        address.set(4321);
        let old_page = "http://127.0.0.1:4321/home".parse().unwrap();
        assert!(watcher.allows(&old_page));
        assert_eq!(watcher.reopen_labels(), [LIVE, "welcome"]);
        address.clear();
        assert_eq!(watcher.port(), 0);
        assert!(!watcher.allows(&old_page));
        assert_eq!(watcher.reopen_labels(), ["welcome"]);
        address.set(4322);
        assert!(watcher.allows(&"http://127.0.0.1:4322/home".parse().unwrap()));
        assert_eq!(watcher.reopen_labels(), [LIVE, "welcome"]);
        address.set_origin("https://example.test", 0);
        assert_eq!(watcher.reopen_labels(), [LIVE, "welcome"]);
    }

    #[test]
    fn ai_connections_menu_uses_the_current_workspace_or_enters_through_sign_in() {
        let host = "http://127.0.0.1:4321";
        let org = "00000000-0000-4000-8000-000000000001";
        let workspace = format!("{host}/org/{org}/home?other=1#old");
        let target = ai_connections_target(workspace.parse().unwrap()).unwrap();
        assert_eq!(target.as_str(), format!("{host}/org/{org}/settings/usage?executors=1"));
        let target = ai_connections_target(format!("{host}/login").parse().unwrap()).unwrap();
        assert_eq!(target.as_str(), format!("{host}/?open=ai"));
        assert!(ai_connections_target("tauri://localhost/starting.html".parse().unwrap()).is_none());
    }

    #[test]
    fn model_settings_navigation_only_accepts_managed_setup_and_home_pages() {
        let managed = "http://127.0.0.1:4321";
        let page = format!("{managed}/onboarding").parse().unwrap();
        let command = format!("{managed}{SETUP_MODEL_PATH}").parse().unwrap();
        assert!(setup_model_navigation(&page, &command, managed, managed));
        let home = format!("{managed}/org/123/home").parse().unwrap();
        assert!(setup_model_navigation(&home, &command, managed, managed));
        let usage = format!("{managed}/org/123/settings/usage").parse().unwrap();
        assert!(setup_model_navigation(&usage, &command, managed, managed));
        for wrong_page in [
            format!("{managed}/settings"),
            format!("{managed}/org//home"),
            format!("{managed}/org//settings/usage"),
            format!("{managed}/org/123/home/extra"),
            format!("{managed}/org/123/settings/usage/extra"),
            format!("{managed}/org/123/dm/agent/456"),
            "http://127.0.0.1:4322/org/123/home".to_string(),
        ] {
            assert!(!setup_model_navigation(&wrong_page.parse().unwrap(), &command, managed, managed));
        }
        let remote = "https://example.test";
        assert!(!setup_model_navigation(&page, &command, remote, managed));
        for target in [
            "http://127.0.0.1:4321/onboarding/native-model-settings?or=1",
            "http://127.0.0.1:4321/onboarding/native-model-settings#anything",
            "http://user@127.0.0.1:4321/onboarding/native-model-settings",
            "http://127.0.0.1:4322/onboarding/native-model-settings",
            "https://example.test/onboarding/native-model-settings",
        ] {
            assert!(!setup_model_navigation(&page, &target.parse().unwrap(), managed, managed));
        }
    }

    #[test]
    #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
    fn native_update_navigation_requires_the_current_local_workspace_about_page() {
        let managed = "http://127.0.0.1:4321";
        let page = format!("{managed}/org/123/settings/about").parse().unwrap();
        let command = format!("{managed}{NATIVE_UPDATE_CHECK_PATH}").parse().unwrap();
        assert!(native_update_navigation(&page, &command, managed, managed));
        assert!(!native_update_navigation(&page, &command, "http://127.0.0.1:4322", managed));

        for source in [
            "http://127.0.0.1:4321/settings/about",
            "http://127.0.0.1:4321/org//settings/about",
            "http://127.0.0.1:4321/org/123/456/settings/about",
            "http://127.0.0.1:4321/org/123/settings/about/",
            "http://127.0.0.1:4321/org/123/settings/models",
            "http://127.0.0.1:4322/org/123/settings/about",
            "http://localhost:4321/org/123/settings/about",
            "http://user:pass@127.0.0.1:4321/org/123/settings/about",
            "https://example.test/org/123/settings/about",
        ] {
            assert!(!native_update_navigation(&source.parse().unwrap(), &command, managed, managed), "{source}");
        }
        for target in [
            "http://127.0.0.1:4321/settings/native-check-update/extra",
            "http://127.0.0.1:4321/settings/native-check-update?",
            "http://127.0.0.1:4321/settings/native-check-update#",
            "http://user:pass@127.0.0.1:4321/settings/native-check-update",
            "http://127.0.0.1:4322/settings/native-check-update",
            "https://example.test/settings/native-check-update",
        ] {
            assert!(!native_update_navigation(&page, &target.parse().unwrap(), managed, managed), "{target}");
        }
    }

    #[test]
    #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
    fn native_update_availability_follows_only_the_managed_origin() {
        let managed = "http://127.0.0.1:4321";
        let local = format!("{managed}/org/123/home").parse().unwrap();
        let old = "http://127.0.0.1:4320";
        assert!(native_update_origin(&local, managed, managed));
        assert!(!native_update_origin(&local, managed, old));
        assert!(!native_update_origin(&local, old, managed));
        for origin in ["https://example.test", "https://192.168.10.1:4321"] {
            let page = format!("{origin}/org/123/home").parse().unwrap();
            assert!(!native_update_origin(&page, origin, managed), "{origin}");
            assert!(!native_update_origin(&page, origin, origin), "{origin}");
        }
    }

    #[test]
    fn only_the_live_backend_can_drag_its_own_window() {
        use tauri::ipc::RuntimeCapability;
        use tauri::utils::acl::capability::{CapabilityFile, PermissionEntry};
        let CapabilityFile::Capability(cap) = live_window_capability(4321).build() else { panic!("one capability expected") };
        assert!(!cap.local);
        assert!(cap.windows.is_empty());
        assert_eq!(cap.webviews, [LIVE]);
        assert_eq!(cap.remote.unwrap().urls, ["http://127.0.0.1:4321/*"]);
        let permissions: Vec<_> = cap.permissions.iter().map(|permission| match permission {
            PermissionEntry::PermissionRef(id) => id.get().to_owned(),
            _ => panic!("unscoped window permission expected"),
        }).collect();
        assert_eq!(permissions, ["core:window:allow-start-dragging", "core:window:allow-internal-toggle-maximize"]);
    }

    #[test]
    fn navigation_stays_in_packaged_pages() {
        for url in [
            "tauri://localhost/index.html?lang=zh-Hans",
            "http://tauri.localhost/versions.html",
            "about:blank",
        ] {
            assert!(packaged_url(&url.parse().unwrap()), "{url}");
        }
        for url in [
            "https://github.com/DingHappy/VortoOne",
            "https://tauri.localhost/index.html",
            "http://tauri.localhost:8080/index.html",
            "tauri://localhost:8080/index.html",
            "tauri://user@localhost/index.html",
            "http://user:pass@tauri.localhost/index.html",
            "http://tauri.localhost.evil/",
            "tauri://remote/index.html",
            "file:///etc/passwd",
            "javascript:alert(1)",
        ] {
            assert!(!packaged_url(&url.parse().unwrap()), "{url}");
        }
        assert!(packaged_page(&"tauri://localhost/shell/index.html".parse().unwrap(), "shell/index.html"));
        assert!(packaged_page(&"http://tauri.localhost/computers.html".parse().unwrap(), "/computers.html"));
        for bad in [
            "about:blank",
            "tauri://localhost/shell/index.html?x=1",
            "tauri://localhost/shell/index.html#frag",
            "http://tauri.localhost:8080/shell/index.html",
            "tauri://user@localhost/shell/index.html",
        ] {
            assert!(!packaged_page(&bad.parse().unwrap(), "shell/index.html"), "{bad}");
        }
    }

    #[test]
    fn new_window_links_route_external_to_browser_and_block_native_triggers() {
        let address = LiveAddress::default();
        address.set(4321);
        for external in [
            "https://vortoone.com/docs/",
            "http://example.com/guide",
            "mailto:support@vortoone.com",
            "tel:+1234567890",
        ] {
            assert_eq!(
                classify_new_window(&external.parse().unwrap(), &address),
                NewWindowAction::OpenExternal,
                "{external}"
            );
        }
        assert_eq!(
            classify_new_window(&"http://127.0.0.1:4321/org/123/home".parse().unwrap(), &address),
            NewWindowAction::NavigateLive
        );
        assert!(is_browser_sign_in(
            &"http://127.0.0.1:4321/desktop/sign-in?provider=google&request=abc".parse().unwrap(),
            &address
        ));
        assert_eq!(
            classify_new_window(
                &"http://127.0.0.1:4321/desktop/sign-in?provider=google&request=abc".parse().unwrap(),
                &address
            ),
            NewWindowAction::OpenExternal
        );
        assert!(!is_browser_sign_in(
            &"http://127.0.0.1:4322/desktop/sign-in?provider=google&request=abc".parse().unwrap(),
            &address
        ));
        assert!(!is_browser_sign_in(
            &"http://127.0.0.1:4321/desktop/sign-in#frag".parse().unwrap(),
            &address
        ));
        for denied in [
            "http://127.0.0.1:4321/onboarding/native-model-settings",
            "http://127.0.0.1:4321/settings/native-check-update",
            "http://127.0.0.1:4321/settings/native-open-codex/abc",
            "http://127.0.0.1:4321/settings/native-open-opencode/abc",
            "javascript:alert(1)",
            "file:///etc/passwd",
            "vortoone://connect?server=https://evil.example",
        ] {
            assert_eq!(
                classify_new_window(&denied.parse().unwrap(), &address),
                NewWindowAction::Deny,
                "{denied}"
            );
        }
    }
}
