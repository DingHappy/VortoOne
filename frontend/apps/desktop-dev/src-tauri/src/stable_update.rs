//! Native stable updates. Installation always requires user confirmation.

use crate::gray_update::{
    check_for_standard_update, CheckOutcome, Managed, Report, RolloutCheck, POLICY_ERROR,
};
use crate::update_progress::{Phase, UpdateProgress};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};
use std::time::{Duration, Instant};
use tauri::{AppHandle, Manager};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
use tauri_plugin_updater::{Update, Updater, UpdaterExt};

const MIN_PHASE_VISIBILITY: Duration = Duration::from_millis(350);

#[cfg(target_os = "windows")]
const PORTABLE_UPDATE: (&str, &str) = ("windows-x86_64-nsis", "windows-x64.exe");
#[cfg(target_os = "linux")]
const PORTABLE_UPDATE: (&str, &str) = ("linux-x86_64-deb", "ubuntu-amd64.deb");

#[cfg(any(target_os = "windows", target_os = "linux"))]
enum BackendResume {
    Idle,
    Background,
    Workspace,
}

#[derive(Default)]
pub struct UpdateGate {
    checking: Arc<AtomicBool>,
    #[cfg(any(target_os = "windows", target_os = "linux"))]
    stopped_processes: std::sync::Mutex<Option<BackendResume>>,
}

pub struct UpdateOperation(Arc<AtomicBool>);

impl Drop for UpdateOperation {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Release);
    }
}

pub fn begin(app: &AppHandle) -> Result<UpdateOperation, &'static str> {
    let checking = &app.state::<UpdateGate>().inner().checking;
    if checking.swap(true, Ordering::AcqRel) {
        return Err("另一个版本操作正在进行，请稍后重试。");
    }
    Ok(UpdateOperation(checking.clone()))
}

pub fn supported() -> bool {
    #[cfg(target_os = "macos")]
    {
        true
    }
    #[cfg(target_os = "windows")]
    {
        !is_msix()
            && cfg!(target_arch = "x86_64")
            && matches!(
                tauri::utils::platform::bundle_type(),
                Some(tauri::utils::config::BundleType::Nsis)
            )
    }
    #[cfg(target_os = "linux")]
    {
        crate::deb_update::is_deb_bundle()
    }
}

pub fn is_msix() -> bool {
    #[cfg(target_os = "windows")]
    {
        use windows_sys::Win32::{
            Foundation::ERROR_INSUFFICIENT_BUFFER, Storage::Packaging::Appx::GetCurrentPackageFullName,
        };
        let mut length = 0;
        // A size query returns this error only when the process has package identity.
        unsafe { GetCurrentPackageFullName(&mut length, std::ptr::null_mut()) == ERROR_INSUFFICIENT_BUFFER }
    }
    #[cfg(not(target_os = "windows"))]
    {
        false
    }
}

pub fn check(app: AppHandle, manual: bool) {
    let Ok(guard) = begin(&app) else { return };
    tauri::async_runtime::spawn(async move {
        check_with_guard(&app, manual, guard).await;
    });
}

pub async fn check_from_versions(app: &AppHandle) -> Result<CheckOutcome, &'static str> {
    let _guard = begin(app)?;
    let found = find_update(app).await;
    let managed = found.managed;
    match found.pick(version_of) {
        Found::Install(update, device) => {
            let installed = install_update(app, update, device.as_ref()).await?;
            Ok(if installed {
                CheckOutcome::Installing
            } else {
                CheckOutcome::Declined
            })
        }
        Found::Nothing(_) if !managed => Ok(CheckOutcome::EnrollmentInvalid),
        Found::Nothing(Ok(outcome)) => Ok(outcome.unwrap_or(CheckOutcome::NoUpdate)),
        Found::Nothing(Err(error)) => Err(error),
    }
}

async fn check_with_guard(app: &AppHandle, manual: bool, _guard: UpdateOperation) {
    if let Err(message) = run_check(app, manual).await {
        let _ = update_dialog(app, message, false).await;
    }
}

async fn run_check(app: &AppHandle, manual: bool) -> Result<(), &'static str> {
    let found = find_update(app).await;
    let legacy = found.legacy;
    match found.pick(version_of) {
        Found::Install(update, device) => install_update(app, update, device.as_ref())
            .await
            .map(|_| ()),
        Found::Nothing(_) if !manual => Ok(()),
        Found::Nothing(Err(error)) => Err(error),
        Found::Nothing(Ok(outcome)) => {
            let message = match outcome {
                Some(outcome) => managed_check_message(outcome, legacy),
                None => "VortoOne 已经是最新版本。",
            };
            update_dialog(app, message, false).await.map(|_| ())
        }
    }
}

/// 灰度只是提前给候选版本，不会把电脑压在公开版本以下：两边都查，装版本号更高的那个。
/// 公开版本更新时直接装公开包，不向灰度服务上报（下次检查时设备会照常上报运行版本）。
struct Candidates<U = Update, D = Managed> {
    managed: bool,
    legacy: bool,
    device: Option<D>,
    gray: Result<RolloutCheck<U>, &'static str>,
    public: Result<Option<U>, &'static str>,
}

enum Found<U = Update, D = Managed> {
    Install(U, Option<D>),
    /// 没有可装的版本：`Some` 是灰度服务给出的状态，`None` 表示未登记灰度。
    Nothing(Result<Option<CheckOutcome>, &'static str>),
}

async fn find_update(app: &AppHandle) -> Candidates {
    let (managed, legacy, device, gray) = match check_for_standard_update(app).await {
        Ok(Some(check)) => (
            true,
            check.legacy,
            Some(check.device),
            restore_managed_update(app, check.outcome),
        ),
        Ok(None) => (
            false,
            false,
            None,
            Ok(RolloutCheck::NoOffer(CheckOutcome::NoUpdate)),
        ),
        Err(error) => (true, false, None, Err(error)),
    };
    let public = find_public_update(app).await;
    Candidates {
        managed,
        legacy,
        device,
        gray,
        public,
    }
}

fn version_of(update: &Update) -> &str {
    &update.version
}

impl<U, D> Candidates<U, D> {
    fn pick(self, version: impl Fn(&U) -> &str) -> Found<U, D> {
        let Candidates {
            managed,
            device,
            gray,
            public,
            ..
        } = self;
        let (gray, gray_status) = match gray {
            Ok(RolloutCheck::Offer(update)) => (Some(update), Ok(None)),
            Ok(RolloutCheck::NoOffer(outcome)) => (None, Ok(managed.then_some(outcome))),
            Err(error) => (None, Err(error)),
        };
        let (public, public_error) = match public {
            Ok(update) => (update, None),
            Err(error) => (None, Some(error)),
        };
        match (gray, public) {
            (Some(gray), Some(public)) if newer(version(&public), version(&gray)) => {
                Found::Install(public, None)
            }
            (Some(gray), _) => Found::Install(gray, device),
            (None, Some(public)) => Found::Install(public, None),
            (None, None) => Found::Nothing(match (gray_status, public_error) {
                (Err(error), _) | (Ok(_), Some(error)) => Err(error),
                (Ok(status), None) => Ok(status),
            }),
        }
    }
}

/// `candidate` 是否比 `current` 新。正式版版本号是三段数字；解析不了就不认为更新。
fn newer(candidate: &str, current: &str) -> bool {
    fn parts(version: &str) -> Option<(u64, u64, u64)> {
        let mut it = version.split('.').map(|part| part.parse::<u64>().ok());
        let parsed = (it.next()??, it.next()??, it.next()??);
        it.next().is_none().then_some(parsed)
    }
    matches!((parts(candidate), parts(current)), (Some(a), Some(b)) if a > b)
}

fn managed_check_message(outcome: CheckOutcome, legacy: bool) -> &'static str {
    match outcome {
        CheckOutcome::AwaitingAssignment => "此电脑已登记，正在等待管理员分配版本。",
        CheckOutcome::Paused => "分配的版本已暂停，请等待管理员恢复。",
        CheckOutcome::UpToDate => "此电脑已达到管理员分配的灰度版本。",
        CheckOutcome::Unavailable => "分配的版本暂不可用，请联系管理员。",
        CheckOutcome::EnrollmentInvalid if legacy => POLICY_ERROR,
        CheckOutcome::EnrollmentInvalid => "暂时无法核对此电脑的灰度登记，请稍后重试。",
        CheckOutcome::NoUpdate | CheckOutcome::Declined | CheckOutcome::Installing => {
            "此电脑暂时没有可安装的灰度更新。"
        }
    }
}

fn build_updater(app: &AppHandle, target: Option<&str>) -> Result<Updater, &'static str> {
    let builder = app.updater_builder().configure_client(|client| {
        client
            .https_only(true)
            .connect_timeout(Duration::from_secs(15))
            .read_timeout(Duration::from_secs(30))
    });
    let builder = match target {
        Some(target) => builder.target(target),
        None => builder,
    };
    #[cfg(target_os = "windows")]
    let builder = builder.on_before_exit({
        let app = app.clone();
        // The updater exits directly after launching the native installer.
        move || stop_managed_processes(&app)
    });

    builder
        .build()
        .map_err(|_| "更新组件不可用，请打开下载页查看最新版本。")
}

fn restore_managed_update(
    app: &AppHandle,
    outcome: RolloutCheck<serde_json::Value>,
) -> Result<RolloutCheck<Update>, &'static str> {
    let manifest = match outcome {
        RolloutCheck::Offer(manifest) => manifest,
        RolloutCheck::NoOffer(outcome) => return Ok(RolloutCheck::NoOffer(outcome)),
    };
    let updater = build_updater(app, Some(crate::gray_update::TARGET.0))?;
    let update = updater
        .restore_update(manifest)
        .map_err(|_| "灰度更新元数据无效，请联系发布管理员。")?;
    Ok(match update {
        Some(update) => RolloutCheck::Offer(update),
        None => RolloutCheck::NoOffer(CheckOutcome::NoUpdate),
    })
}

async fn find_public_update(app: &AppHandle) -> Result<Option<Update>, &'static str> {
    #[cfg(target_os = "macos")]
    let target = None;
    #[cfg(any(target_os = "windows", target_os = "linux"))]
    let target = Some(PORTABLE_UPDATE.0);
    let updater = build_updater(app, target)?;
    let update = updater
        .check()
        .await
        .map_err(|_| "无法检查更新，请稍后重试。")?;

    if let Some(update) = &update {
        if update.download_url.scheme() != "https" {
            return Err("更新包地址无效，请从下载页安装。");
        }
        #[cfg(any(target_os = "windows", target_os = "linux"))]
        if !portable_asset_matches(
            &update.raw_json,
            &update.download_url,
            &update.version,
            PORTABLE_UPDATE,
        ) {
            return Err("更新包与已安装的 VortoOne 不匹配，请从下载页安装。");
        }
    }
    Ok(update)
}

#[cfg(any(target_os = "windows", target_os = "linux", test))]
fn portable_asset_matches(
    manifest: &serde_json::Value,
    url: &tauri::Url,
    version: &str,
    (target, suffix): (&str, &str),
) -> bool {
    // A generic manifest entry could describe a different kind of installer.
    manifest["platforms"][target].is_object()
        && url.scheme() == "https"
        && url.path_segments().and_then(|mut parts| parts.next_back())
            == Some(format!("VortoOne_{version}_{suffix}").as_str())
}

async fn install_update(
    app: &AppHandle,
    update: Update,
    managed: Option<&Managed>,
) -> Result<bool, &'static str> {
    #[cfg(target_os = "linux")]
    let instructions =
        "安装时需要系统管理员授权。本机正在进行的对话会中断，安装完成后 App 会自动重启。";
    #[cfg(not(target_os = "linux"))]
    let instructions = "安装后 App 会自动重启，本机正在进行的对话会中断。";
    let message = format!("下载并安装 VortoOne {}？\n\n{instructions}", update.version);
    if !update_dialog(app, message, true).await? {
        if let Some(managed) = managed {
            let _ = managed.report(&update.version, Report::Declined).await;
        }
        return Ok(false);
    }

    let version = update.version.clone();
    let progress = UpdateProgress::open(app, &version);
    let mut verification_started = Instant::now();
    let mut show_verifying = || {
        progress.show_phase(Phase::Verifying);
        verification_started = Instant::now();
    };
    // The updater authenticates the bytes and version against the stable channel key.
    let bytes = if let Some(managed) = managed {
        let verified = managed
            .download(&version, &update.download_url, |received, total| {
                progress.downloaded(received, total);
            })
            .await
            .and_then(|bytes| {
                show_verifying();
                update
                    .verify(&bytes)
                    .map_err(|_| "灰度更新验签失败，安装已停止。")?;
                Ok(bytes)
            });
        match verified {
            Ok(bytes) => bytes,
            Err(error) => {
                let _ = managed.report(&version, Report::Failed).await;
                return Err(error);
            }
        }
    } else {
        let mut received = 0_u64;
        update
            .download(
                |chunk, total| {
                    received = received.saturating_add(chunk as u64);
                    progress.downloaded(
                        received,
                        total.filter(|size| *size > 0 && *size >= received),
                    );
                },
                show_verifying,
            )
            .await
            .map_err(|_| "无法下载或验签更新，请稍后重试或从下载页安装。")?
    };

    // The signature check may finish before the progress view's next frame.
    let wait = phase_time_left(verification_started);
    if !wait.is_zero() {
        let _ = tauri::async_runtime::spawn_blocking(move || std::thread::sleep(wait)).await;
    }
    if let Some(managed) = managed {
        managed.report(&version, Report::Installing).await?;
    }
    progress.show_phase(Phase::Installing);
    let handle = app.clone();
    let install_progress = progress.clone();
    let result = tauri::async_runtime::spawn_blocking(move || {
        apply_update(&handle, update, bytes, &install_progress)
    })
    .await
    .unwrap_or(Err("无法完成安装，请稍后重试。"));
    if let Some(managed) = managed {
        match result {
            Err(_) => {
                let _ = managed.report(&version, Report::Failed).await;
            }
            Ok(false) => {
                let _ = managed.report(&version, Report::Declined).await;
            }
            Ok(true) => {}
        }
    }
    result
}

fn phase_time_left(since: Instant) -> Duration {
    MIN_PHASE_VISIBILITY.saturating_sub(since.elapsed())
}

#[cfg(target_os = "macos")]
fn apply_update(
    app: &AppHandle,
    update: Update,
    bytes: Vec<u8>,
    progress: &UpdateProgress,
) -> Result<bool, &'static str> {
    let installing_since = Instant::now();
    update
        .install(bytes)
        .map_err(|_| "无法安装更新，请稍后重试或从下载页安装。")?;
    restart_after_install(app, progress, installing_since);
}

#[cfg(target_os = "linux")]
fn apply_update(
    app: &AppHandle,
    update: Update,
    bytes: Vec<u8>,
    progress: &UpdateProgress,
) -> Result<bool, &'static str> {
    use crate::deb_update::InstallOutcome;
    let installing_since = Instant::now();
    let result = {
        let gate = app.state::<crate::ConnectionGate>();
        let _guard = lock_for_portable_install(app, &gate)?;
        let outcome = crate::deb_update::install_verified_deb(&bytes, &update.version, || {
            stop_managed_processes(app)
        });
        if matches!(outcome, Ok(InstallOutcome::Installed)) {
            restart_after_install(app, progress, installing_since);
        }
        outcome
    };
    restore_managed_processes(app);
    result.map(|outcome| matches!(outcome, InstallOutcome::Installed))
}

#[cfg(any(target_os = "macos", target_os = "linux"))]
fn restart_after_install(
    app: &AppHandle,
    progress: &UpdateProgress,
    installing_since: Instant,
) -> ! {
    std::thread::sleep(phase_time_left(installing_since));
    progress.show_phase(Phase::Restarting);
    let restarting_since = Instant::now();
    #[cfg(target_os = "macos")]
    {
        app.state::<crate::connector::ConnectorManager>().stop();
        app.state::<crate::backend::Backend>().stop();
    }
    std::thread::sleep(phase_time_left(restarting_since));
    app.restart();
}

#[cfg(any(target_os = "windows", target_os = "linux"))]
fn stop_managed_processes(app: &AppHandle) {
    let backend = app.state::<crate::backend::Backend>();
    let resume = match backend.local_port() {
        Some(port) if app.state::<crate::LiveAddress>().port() == port => BackendResume::Workspace,
        Some(_) => BackendResume::Background,
        None => BackendResume::Idle,
    };
    if let Ok(mut saved) = app.state::<UpdateGate>().stopped_processes.lock() {
        *saved = Some(resume);
    }
    app.state::<crate::connector::ConnectorManager>().stop();
    backend.stop();
}

#[cfg(any(target_os = "windows", target_os = "linux"))]
fn restore_managed_processes(app: &AppHandle) {
    let resume = app
        .state::<UpdateGate>()
        .stopped_processes
        .lock()
        .ok()
        .and_then(|mut saved| saved.take());
    if let Some(resume) = resume {
        app.state::<crate::connector::ConnectorManager>()
            .reopen_after_failed_update();
        crate::connector::resume(app.clone());
        match resume {
            BackendResume::Workspace => crate::start_backend(app.clone(), true),
            BackendResume::Background => crate::start_backend(app.clone(), false),
            BackendResume::Idle => {}
        }
    }
}

#[cfg(target_os = "windows")]
fn apply_update(
    app: &AppHandle,
    update: Update,
    bytes: Vec<u8>,
    _progress: &UpdateProgress,
) -> Result<bool, &'static str> {
    if !bytes.starts_with(b"MZ") {
        return Err("更新包与已安装的 VortoOne 不匹配，请从下载页安装。");
    }
    let result = {
        let gate = app.state::<crate::ConnectionGate>();
        let _guard = lock_for_portable_install(app, &gate)?;
        update.install(bytes)
    };
    // A successful launch never returns on Windows. If it failed after our
    // pre-exit hook ran, bring back the processes and keep the current window.
    if result.is_err() {
        restore_managed_processes(app);
    }
    result
        .map(|_| true)
        .map_err(|_| "无法启动更新安装程序。请稍后重试或从下载页安装。")
}

#[cfg(any(target_os = "windows", target_os = "linux"))]
fn lock_for_portable_install<'a>(
    app: &AppHandle,
    gate: &'a crate::ConnectionGate,
) -> Result<std::sync::MutexGuard<'a, ()>, &'static str> {
    let guard = gate
        .0
        .try_lock()
        .map_err(|_| "本机服务正在启动，请稍后安装更新。")?;
    if app
        .state::<crate::shell::ShellState>()
        .is_installing_local_service()
    {
        return Err("本机服务正在设置，请稍后安装更新。");
    }
    Ok(guard)
}

async fn update_dialog(
    app: &AppHandle,
    message: impl Into<String>,
    confirm: bool,
) -> Result<bool, &'static str> {
    let app = app.clone();
    let message = message.into();
    tauri::async_runtime::spawn_blocking(move || {
        let mut dialog = app
            .dialog()
            .message(message)
            .title("VortoOne 更新")
            .kind(MessageDialogKind::Info);
        if let Some(window) = ["versions", crate::LIVE, "welcome", "main"]
            .iter()
            .find_map(|label| app.get_webview_window(label))
        {
            dialog = dialog.parent(&window);
        }
        if confirm {
            dialog = dialog.buttons(MessageDialogButtons::OkCancelCustom(
                "更新并重启".into(),
                "稍后".into(),
            ));
        }
        dialog.blocking_show()
    })
    .await
    .map_err(|_| "无法打开更新窗口。")
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn managed_checks_report_rollout_status_in_the_manual_update_dialog() {
        for (outcome, expected) in [
            (CheckOutcome::AwaitingAssignment, "等待管理员分配"),
            (CheckOutcome::Paused, "已暂停"),
            (CheckOutcome::UpToDate, "已达到管理员分配"),
            (CheckOutcome::Unavailable, "暂不可用"),
            (CheckOutcome::NoUpdate, "没有可安装"),
        ] {
            assert!(managed_check_message(outcome, false).contains(expected));
            assert!(managed_check_message(outcome, true).contains(expected));
        }
        assert_ne!(
            managed_check_message(CheckOutcome::EnrollmentInvalid, false),
            managed_check_message(CheckOutcome::EnrollmentInvalid, true)
        );
    }

    fn candidates(
        managed: bool,
        gray: Result<RolloutCheck<&'static str>, &'static str>,
        public: Result<Option<&'static str>, &'static str>,
    ) -> Found<&'static str, ()> {
        Candidates {
            managed,
            legacy: false,
            device: managed.then_some(()),
            gray,
            public,
        }
        .pick(|version| version)
    }

    fn installs(found: Found<&'static str, ()>) -> Option<(&'static str, bool)> {
        match found {
            Found::Install(version, device) => Some((version, device.is_some())),
            Found::Nothing(_) => None,
        }
    }

    #[test]
    fn rollout_never_holds_a_device_below_the_public_version() {
        use CheckOutcome::*;
        // 灰度没给版本（已达到分配、等待分配、暂停、不可用）时照常装公开版本。
        for outcome in [UpToDate, AwaitingAssignment, Paused, Unavailable, NoUpdate] {
            let found = candidates(true, Ok(RolloutCheck::NoOffer(outcome)), Ok(Some("0.3.26")));
            assert_eq!(installs(found), Some(("0.3.26", false)));
        }
        // 灰度服务连不上也不挡公开更新。
        let found = candidates(true, Err("rollout down"), Ok(Some("0.3.26")));
        assert_eq!(installs(found), Some(("0.3.26", false)));
        // 两边都有时装更高的；灰度候选更高或相同时走灰度并带上设备凭据。
        let gray = |v| Ok(RolloutCheck::Offer(v));
        assert_eq!(
            installs(candidates(true, gray("0.3.25"), Ok(Some("0.3.26")))),
            Some(("0.3.26", false))
        );
        assert_eq!(
            installs(candidates(true, gray("0.3.27"), Ok(Some("0.3.26")))),
            Some(("0.3.27", true))
        );
        assert_eq!(
            installs(candidates(true, gray("0.3.26"), Ok(Some("0.3.26")))),
            Some(("0.3.26", true))
        );
        assert_eq!(
            installs(candidates(true, gray("0.3.27"), Err("offline"))),
            Some(("0.3.27", true))
        );
        assert_eq!(
            installs(candidates(
                false,
                Ok(RolloutCheck::NoOffer(NoUpdate)),
                Ok(Some("0.3.26"))
            )),
            Some(("0.3.26", false))
        );
    }

    #[test]
    fn without_any_update_the_check_reports_rollout_status_or_the_first_error() {
        use CheckOutcome::*;
        let nothing = |found| match found {
            Found::Nothing(status) => status,
            Found::Install(..) => panic!("nothing to install"),
        };
        assert_eq!(
            nothing(candidates(
                true,
                Ok(RolloutCheck::NoOffer(Paused)),
                Ok(None)
            )),
            Ok(Some(Paused))
        );
        assert_eq!(
            nothing(candidates(
                false,
                Ok(RolloutCheck::NoOffer(NoUpdate)),
                Ok(None)
            )),
            Ok(None)
        );
        assert_eq!(
            nothing(candidates(true, Err("rollout down"), Ok(None))),
            Err("rollout down")
        );
        assert_eq!(
            nothing(candidates(
                true,
                Ok(RolloutCheck::NoOffer(UpToDate)),
                Err("offline")
            )),
            Err("offline")
        );
    }

    #[test]
    fn version_comparison_is_numeric_and_rejects_malformed_versions() {
        assert!(newer("0.3.10", "0.3.9"));
        assert!(newer("1.0.0", "0.99.99"));
        assert!(!newer("0.3.26", "0.3.26"));
        assert!(!newer("0.3.25", "0.3.26"));
        assert!(!newer("0.3.27-beta", "0.3.26"));
        assert!(!newer("0.3.27.1", "0.3.26"));
    }

    #[test]
    fn portable_updates_require_a_matching_static_target_and_direct_installer() {
        for (target, suffix) in [
            ("windows-x86_64-nsis", "windows-x64.exe"),
            ("linux-x86_64-deb", "ubuntu-amd64.deb"),
        ] {
            let asset = format!("VortoOne_0.3.3_{suffix}");
            let manifest = json!({"platforms": {(target): {"signature": "signature"}}});
            let url = |scheme: &str, name: &str| {
                tauri::Url::parse(&format!("{scheme}://release.example/download/{name}")).unwrap()
            };
            let matches = |manifest: &serde_json::Value, url: &tauri::Url| {
                portable_asset_matches(manifest, url, "0.3.3", (target, suffix))
            };
            assert!(matches(&manifest, &url("https", &asset)));
            assert!(!matches(&manifest, &url("http", &asset)));
            assert!(!matches(&manifest, &url("https", &format!("{asset}.zip"))));
            assert!(!matches(
                &manifest,
                &url("https", &format!("VortoOne_0.3.2_{suffix}"))
            ));
            assert!(!matches(
                &json!({"url": url("https", &asset).as_str()}),
                &url("https", &asset)
            ));
        }
    }
}
