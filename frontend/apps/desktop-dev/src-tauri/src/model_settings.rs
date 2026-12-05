//! 模型配置只允许随包的配置窗口读写；远端网页拿不到凭据或这些宿主命令。
use serde::{Deserialize, Serialize};
use std::{
    collections::{hash_map::RandomState, BTreeMap, HashMap, HashSet},
    fs,
    hash::BuildHasher,
    io::Write,
    path::{Path, PathBuf},
    sync::{LazyLock, Mutex},
};
use tauri::Manager;

// Keep in sync with the bundled runtime's default when OPENAI_API_BASE is empty.
const DEFAULT_BASE_URL: &str = "https://api.openai.com/v1";
const PROFILE_HEADER: &str = "# VortoOne model profiles: ";
const LEGACY_PROFILE_ID: &str = "existing";
const PROFILE_LIMIT: usize = 20;
static MODEL_SETTINGS_WRITE: Mutex<()> = Mutex::new(());
static MODEL_SETTINGS_REVISION: LazyLock<RandomState> = LazyLock::new(RandomState::new);

pub fn env_file(config: &Path, data: &Path) -> Option<PathBuf> {
    let saved = data.join("model.env");
    if saved.is_file() {
        return Some(saved);
    }
    if crate::places::read_local(config, data).ignore_legacy_model_env {
        return None;
    }
    // 保留旧开发版显式指定的模型配置，但运行程序始终优先使用随包后端。
    fs::read_to_string(config.join(crate::backend::CONFIG_FILE))
        .ok()
        .and_then(|text| crate::backend::json_string(&text, "env_file"))
        .map(PathBuf::from)
        .filter(|path| path.is_absolute() && path.is_file())
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ModelView {
    profiles: Vec<ProfileView>,
    default_id: Option<String>,
    revision: String,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct ProfileView {
    id: String,
    base_url: String,
    model: String,
    has_key: bool,
    has_custom_headers: bool,
    is_selectable: bool,
    service_id: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ModelInput {
    services: Option<Vec<ServiceInput>>,
    profiles: Option<Vec<ProfileInput>>,
    default_id: String,
    revision: Option<String>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct QuickModelInput {
    base_url: String,
    api_key: String,
    model: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct ServiceInput {
    base_url: String,
    api_key: String,
    clear_key: bool,
    credential_profile_id: Option<String>,
    models: Vec<ServiceModelInput>,
}

#[derive(Deserialize)]
struct ServiceModelInput {
    id: String,
    model: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct ProfileInput {
    id: String,
    base_url: String,
    model: String,
    api_key: String,
    clear_key: bool,
}

#[derive(Deserialize, Serialize, PartialEq, Eq, Hash)]
struct Profile {
    id: String,
    base_url: String,
    model: String,
    api_key: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    custom_headers: Option<String>,
}

impl Profile {
    fn has_custom_headers(&self) -> bool {
        self.custom_headers
            .as_ref()
            .is_some_and(|value| !value.is_empty())
    }
}

// The default stays in ordinary dotenv fields for the bundled runtime. The
// other profiles are part of the same atomic file, and never enter its environment.
#[derive(Deserialize, Serialize)]
struct StoredProfiles {
    version: u32,
    default_id: String,
    additional: Vec<Profile>,
}

struct ModelSettings {
    env: HashMap<String, String>,
    profiles: Vec<Profile>,
}

impl ModelSettings {
    fn read(path: Option<&Path>) -> Result<Self, String> {
        let text = path
            .map(fs::read_to_string)
            .transpose()
            .map_err(|_| "无法读取模型配置。")?
            .unwrap_or_default();
        let env: HashMap<_, _> = crate::backend::allowed_env(&text).into_iter().collect();
        let mut metadata = text
            .lines()
            .filter_map(|line| line.strip_prefix(PROFILE_HEADER));
        let invalid = || "已保存的模型列表无法读取。请恢复配置后再试。".to_string();
        let profiles = if let Some(metadata_text) = metadata.next() {
            let stored: StoredProfiles =
                serde_json::from_str(metadata_text).map_err(|_| invalid())?;
            if stored.version != 1 || metadata.next().is_some() {
                return Err(invalid());
            }
            let primary = Profile {
                id: stored.default_id.clone(),
                base_url: env.get("OPENAI_API_BASE").ok_or_else(invalid)?.clone(),
                model: env.get("DEFAULT_MODEL").ok_or_else(invalid)?.clone(),
                api_key: env.get("OPENAI_API_KEY").ok_or_else(invalid)?.clone(),
                custom_headers: env.get("OPENAI_CUSTOM_HEADERS").cloned(),
            };
            let mut profiles = vec![primary];
            profiles.extend(stored.additional);
            validate_ids(
                profiles.iter().map(|profile| profile.id.as_str()),
                &stored.default_id,
            )
            .map_err(|_| invalid())?;
            profiles
        } else {
            legacy_profile(&env).into_iter().collect()
        };
        Ok(Self { env, profiles })
    }

    fn revision(&self) -> String {
        // Opaque to the webview, including changes to keys and custom headers.
        format!("{:016x}", MODEL_SETTINGS_REVISION.hash_one(&self.profiles))
    }

    fn view(&self) -> ModelView {
        ModelView {
            default_id: self.profiles.first().map(|profile| profile.id.clone()),
            revision: self.revision(),
            profiles: self
                .profiles
                .iter()
                .map(|profile| ProfileView {
                    id: profile.id.clone(),
                    base_url: profile.base_url.clone(),
                    model: profile.model.clone(),
                    has_key: !profile.api_key.trim().is_empty(),
                    has_custom_headers: profile.has_custom_headers(),
                    is_selectable: usable_profile(profile),
                    service_id: self
                        .profiles
                        .iter()
                        .filter(|other| {
                            other.base_url == profile.base_url
                                && other.api_key == profile.api_key
                                && other.custom_headers == profile.custom_headers
                        })
                        .map(|other| &other.id)
                        .min()
                        .unwrap_or(&profile.id)
                        .clone(),
                })
                .collect(),
        }
    }
}

fn effective_base<'a>(found: &'a HashMap<String, String>, inherited: Option<&'a str>) -> &'a str {
    found
        .get("OPENAI_API_BASE")
        .map(String::as_str)
        .or(inherited)
        .map(str::trim)
        .filter(|base| !base.is_empty())
        .unwrap_or(DEFAULT_BASE_URL)
}

fn legacy_profile(found: &HashMap<String, String>) -> Option<Profile> {
    let inherited = std::env::var("OPENAI_API_BASE").ok();
    let api_key = found.get("OPENAI_API_KEY").cloned().unwrap_or_default();
    let base_url = if api_key.trim().is_empty() {
        found.get("OPENAI_API_BASE").cloned().unwrap_or_default()
    } else {
        effective_base(found, inherited.as_deref()).to_owned()
    };
    let model = ["DEFAULT_MODEL", "OPENAI_MODEL", "VORTOONE_MODEL"]
        .iter()
        .filter_map(|name| found.get(*name))
        .find(|model| !model.trim().is_empty())
        .cloned()
        .unwrap_or_default();
    if [&base_url, &model, &api_key]
        .iter()
        .all(|value| value.trim().is_empty())
    {
        return None;
    }
    Some(Profile {
        id: LEGACY_PROFILE_ID.into(),
        base_url,
        model,
        api_key,
        custom_headers: found.get("OPENAI_CUSTOM_HEADERS").cloned(),
    })
}

// The URL parser also accepts some malformed spellings. Those may be saved with an
// explicit key as before, but never cause a stored credential to be reused.
fn model_key_origin(base: &str) -> Option<String> {
    strict_model_url(base).map(|url| url.origin().ascii_serialization())
}

fn strict_model_url(base: &str) -> Option<tauri::Url> {
    let (_, rest) = base.split_once("://")?;
    let authority = rest.split('/').next()?;
    let malformed_escape = base.as_bytes().iter().enumerate().any(|(index, byte)| {
        *byte == b'%'
            && !base
                .as_bytes()
                .get(index + 1..index + 3)
                .is_some_and(|escape| escape.iter().all(u8::is_ascii_hexdigit))
    });
    if authority.is_empty()
        || authority.ends_with(':')
        || authority.contains(['@', '%'])
        || base
            .chars()
            .any(|c| c.is_whitespace() || c.is_control() || c == '\\')
        || malformed_escape
    {
        return None;
    }
    let url: tauri::Url = base.parse().ok()?;
    if !matches!(url.scheme(), "http" | "https")
        || url.host_str().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
    {
        return None;
    }
    Some(url)
}

fn loopback_host(host: &str) -> bool {
    host.eq_ignore_ascii_case("localhost") ||
        host.trim_matches(['[', ']']).parse::<std::net::IpAddr>().is_ok_and(|address| address.is_loopback())
}

fn validate_model_transport(base: &str, key: &str, headers: Option<&str>) -> Result<(), String> {
    let has_credentials = !matches!(key.trim(), "" | "not-required") || headers.is_some_and(|value| !value.is_empty());
    if !has_credentials {
        return Ok(());
    }
    let url = strict_model_url(base).ok_or("请填写有效的模型服务地址。")?;
    if url.scheme() == "https" {
        return Ok(());
    }
    // Parse the original authority so shorthand numbers never pass as a literal loopback address.
    let authority = base.split_once("://").and_then(|(_, rest)| rest.split('/').next()).unwrap_or_default();
    let host = if authority.starts_with('[') {
        authority.split(']').next().unwrap_or_default()
    } else {
        authority.split(':').next().unwrap_or_default()
    };
    if !loopback_host(host) {
        return Err("发送模型密钥或自定义请求头需要 HTTPS，只有本机回环地址可以使用 HTTP。".into());
    }
    Ok(())
}

fn keyless_loopback(base: &str) -> bool {
    if base
        .chars()
        .any(|c| c.is_whitespace() || c.is_ascii_control() || matches!(c, '%' | '\\' | '?' | '#'))
    {
        return false;
    }
    let Some((scheme, rest)) = base.split_once("://") else {
        return false;
    };
    if !scheme.eq_ignore_ascii_case("http") && !scheme.eq_ignore_ascii_case("https") {
        return false;
    }
    let authority = rest.split('/').next().unwrap_or_default();
    let (host, port) = authority
        .split_once(':')
        .map_or((authority, None), |(host, port)| (host, Some(port)));
    (host == "127.0.0.1" || host.eq_ignore_ascii_case("localhost"))
        && port.is_none_or(|raw| {
            raw.parse::<u16>()
                .is_ok_and(|port| port != 0 && port.to_string() == raw)
        })
}

fn valid_profile_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 64
        && id
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_'))
}

fn validate_ids<'a>(ids: impl Iterator<Item = &'a str>, default_id: &str) -> Result<(), String> {
    let mut seen = HashSet::new();
    for id in ids {
        if !valid_profile_id(id) || !seen.insert(id) || seen.len() > PROFILE_LIMIT {
            return Err("模型列表无效，请重新打开设置。".into());
        }
    }
    if !seen.contains(default_id) {
        return Err("请选择一个默认模型。".into());
    }
    Ok(())
}

fn profile_at_origin<'a>(id: &str, base: &str, profiles: &'a [Profile]) -> Option<&'a Profile> {
    let origin = model_key_origin(base)?;
    profiles.iter().find(|profile| {
        profile.id == id && model_key_origin(&profile.base_url).as_ref() == Some(&origin)
    })
}

fn custom_headers_at_base<'a>(profile: &'a Profile, base: &str) -> Option<&'a str> {
    let saved = strict_model_url(&profile.base_url)?;
    let selected = strict_model_url(base)?;
    if saved.origin() == selected.origin() &&
        saved.path().trim_end_matches('/') == selected.path().trim_end_matches('/')
    {
        return profile.custom_headers.as_deref();
    }
    None
}

fn profile_api_key<'a>(
    base: &str,
    supplied: &'a str,
    clear: bool,
    previous: Option<&'a Profile>,
) -> Result<&'a str, String> {
    let key = if clear {
        if previous.is_some_and(Profile::has_custom_headers) {
            return Err("此服务使用自定义请求头，请保留或更换 API Key。".into());
        }
        ""
    } else if supplied.trim().is_empty() {
        previous.map_or("", |profile| profile.api_key.as_str())
    } else {
        supplied
    };
    if !key.trim().is_empty() {
        return Ok(key);
    }
    if !keyless_loopback(base) {
        return Err("请填写 API Key。只有本机回环地址（localhost 或 127.0.0.1）允许留空。".into());
    }
    Ok("")
}

fn validated_service(input: ServiceInput, previous: &[Profile]) -> Result<Vec<Profile>, String> {
    let base = input.base_url.trim();
    let invalid = "请填写有效的地址、模型名和 API Key，内容不能换行。";
    if [base, &input.api_key]
        .iter()
        .any(|v| v.contains(['\r', '\n', '\0']))
        || base.len() > 2048
        || input.api_key.len() > 16384
    {
        return Err(invalid.into());
    }
    if input.models.is_empty() {
        return Err("请为每个模型服务选择至少一个模型。".into());
    }
    let url: tauri::Url = base.parse().map_err(|_| "请填写完整的模型服务地址。")?;
    if !matches!(url.scheme(), "http" | "https")
        || url.host_str().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
    {
        return Err("模型地址应使用 http 或 https，并且不包含账号、密码或查询参数。".into());
    }
    let credential = match input.credential_profile_id.as_deref() {
        Some(id) if previous.iter().any(|profile| profile.id == id) => {
            profile_at_origin(id, base, previous)
        }
        Some(_) => return Err("模型服务的已保存配置已变更，请重新打开设置。".into()),
        None => None,
    };
    let key = profile_api_key(base, &input.api_key, input.clear_key, credential)?;
    let headers = credential.and_then(|profile| custom_headers_at_base(profile, base));
    validate_model_transport(base, key, headers)?;
    input
        .models
        .into_iter()
        .map(|entry| {
            let model = entry.model.trim();
            if model.is_empty() || model.len() > 256 || model.contains(['\r', '\n', '\0']) {
                return Err(invalid.into());
            }
            Ok(Profile {
                id: entry.id,
                base_url: base.into(),
                model: model.into(),
                api_key: key.into(),
                custom_headers: headers.map(str::to_owned),
            })
        })
        .collect()
}

#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
mod model_list {
    use super::{custom_headers_at_base, loopback_host, profile_api_key, profile_at_origin, strict_model_url,
                valid_profile_id, validate_model_transport, Profile};
    use reqwest::header::{HeaderMap, HeaderName, HeaderValue, ACCEPT, AUTHORIZATION};
    use reqwest::{Client, StatusCode};
    use serde::{Deserialize, Serialize};
    use std::{collections::HashSet, net::SocketAddr, time::Duration};
    use tauri::Url;

    const MAX_LIST_BYTES: usize = 1024 * 1024;
    const MAX_MODELS: usize = 500;

    #[derive(Deserialize)]
    #[serde(rename_all = "camelCase")]
    pub struct Input {
        id: String,
        base_url: String,
        api_key: String,
        clear_key: bool,
    }

    #[derive(Serialize)]
    pub struct Output {
        models: Vec<String>,
    }

    impl Input {
        fn request<'a>(&'a self, profiles: &'a [Profile]) -> Result<(Url, &'a str, Option<&'a str>), String> {
            let base = self.base_url.trim();
            if !valid_profile_id(&self.id)
                || self.api_key.len() > 16384
                || self.api_key.contains(['\r', '\n', '\0'])
            {
                return Err("模型配置或 API Key 无效。".into());
            }
            let mut endpoint = strict_model_url(base)
                .filter(|_| self.base_url.len() <= 2048)
                .ok_or("请填写有效的 HTTP 或 HTTPS 模型服务地址。")?;
            let path = format!("{}/models", endpoint.path().trim_end_matches('/'));
            endpoint.set_path(&path);
            let previous = profile_at_origin(&self.id, base, profiles);
            // The returned reference may point to the saved profile as well as this input.
            let key = profile_api_key(base, &self.api_key, self.clear_key, previous)?;
            let headers = previous.and_then(|profile| custom_headers_at_base(profile, base));
            validate_model_transport(base, key, headers)?;
            Ok((endpoint, key, headers))
        }
    }

    fn model_client(endpoint: &Url) -> Result<Client, String> {
        let _ = rustls::crypto::ring::default_provider().install_default();
        let mut client = Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .connect_timeout(Duration::from_secs(5))
            .timeout(Duration::from_secs(12));
        if endpoint.host_str().is_some_and(loopback_host) {
            // Keep the URL hostname for TLS certificate validation and the HTTP Host header.
            client = client
                .no_proxy()
                .resolve("localhost", SocketAddr::from(([127, 0, 0, 1], 0)));
        }
        client.build().map_err(|_| "无法建立模型服务连接。".into())
    }

    fn parse_models(body: &[u8]) -> Result<Output, String> {
        let invalid = "服务未返回可用的模型列表。你可以手动填写模型 ID。";
        let value: serde_json::Value = serde_json::from_slice(body).map_err(|_| invalid)?;
        let rows = value
            .get("data")
            .and_then(serde_json::Value::as_array)
            .ok_or(invalid)?;
        let mut seen = HashSet::new();
        let models = rows
            .iter()
            .filter_map(|row| row.get("id").and_then(serde_json::Value::as_str))
            .map(str::trim)
            .filter(|id| !id.is_empty() && id.len() <= 256 && !id.chars().any(char::is_control))
            .filter(|id| seen.insert(*id))
            .take(MAX_MODELS)
            .map(str::to_owned)
            .collect();
        Ok(Output { models })
    }

    fn request_headers(key: &str, custom: Option<&str>) -> Result<HeaderMap, String> {
        let mut headers = HeaderMap::new();
        headers.insert(ACCEPT, HeaderValue::from_static("application/json"));
        if !key.is_empty() {
            let mut value = HeaderValue::from_str(&format!("Bearer {key}"))
                .map_err(|_| "API Key 包含无法发送的字符。")?;
            value.set_sensitive(true);
            headers.insert(AUTHORIZATION, value);
        }
        for (name, value) in custom.unwrap_or_default().lines().filter_map(|line| line.split_once(':')) {
            let Ok(name) = HeaderName::from_bytes(name.trim().as_bytes()) else { continue; };
            let Ok(mut value) = HeaderValue::from_str(value.trim()) else { continue; };
            value.set_sensitive(true);
            headers.insert(name, value);
        }
        Ok(headers)
    }

    pub async fn fetch(input: Input, profiles: &[Profile]) -> Result<Output, String> {
        let (endpoint, key, custom) = input.request(profiles)?;
        let client = model_client(&endpoint)?;
        let request = client.get(endpoint).headers(request_headers(key, custom)?);
        let request_error = |error: reqwest::Error| -> String {
            if error.is_timeout() {
                "获取模型列表超时，请稍后重试。".into()
            } else {
                "无法获取模型列表，请检查服务地址或手动填写模型 ID。".into()
            }
        };
        let mut response = request.send().await.map_err(request_error)?;
        let status = response.status();
        if matches!(status, StatusCode::UNAUTHORIZED | StatusCode::FORBIDDEN) {
            return Err("服务拒绝访问模型列表，请确认 API Key 有效。".into());
        }
        if status.is_redirection() {
            return Err("服务返回了重定向，请填写实际的服务地址。".into());
        }
        if !status.is_success() {
            return Err(format!(
                "服务未返回模型列表（HTTP {}）。你可以手动填写模型 ID。",
                status.as_u16()
            ));
        }
        let too_large = "模型列表过大。你可以手动填写模型 ID。";
        if response
            .content_length()
            .is_some_and(|size| size > MAX_LIST_BYTES as u64)
        {
            return Err(too_large.into());
        }
        let mut body = Vec::new();
        while let Some(chunk) = response.chunk().await.map_err(request_error)? {
            if chunk.len() > MAX_LIST_BYTES - body.len() {
                return Err(too_large.into());
            }
            body.extend_from_slice(&chunk);
        }
        parse_models(&body)
    }

    #[cfg(test)]
    mod tests {
        use super::*;
        use serde_json::json;
        use std::{
            io::{BufRead, BufReader, Write},
            net::TcpListener,
            thread,
        };

        fn input(id: &str, base: &str, key: &str) -> Input {
            Input {
                id: id.into(),
                base_url: base.into(),
                api_key: key.into(),
                clear_key: false,
            }
        }

        #[test]
        fn list_endpoint_only_reuses_the_key_for_the_same_profile_and_origin() {
            let profiles = [Profile {
                id: "saved".into(),
                base_url: "https://api.example.test/v1".into(),
                model: "model".into(),
                api_key: "test-saved-key".into(),
                custom_headers: None,
            }];
            let same = input("saved", "https://API.EXAMPLE.TEST:443/gateway/v1///", "");
            let (url, key, headers) = same.request(&profiles).unwrap();
            assert_eq!(url.as_str(), "https://api.example.test/gateway/v1/models");
            assert_eq!(key, "test-saved-key");
            assert_eq!(headers, None);
            let encoded = input("saved", "https://api.example.test/gateway%2Fname", "");
            assert_eq!(
                encoded.request(&profiles).unwrap().0.path(),
                "/gateway%2Fname/models"
            );
            for rejected in [
                input("other", "https://api.example.test/v1", ""),
                input("saved", "https://other.example.test/v1", ""),
                input("saved", "http://api.example.test/v1", ""),
                input("saved", "https://api.example.test:8443/v1", ""),
                input(
                    "saved",
                    "https://api.example.test/v1?key=test",
                    "explicit-key",
                ),
                input("saved", "https:///api.example.test/v1", "explicit-key"),
                input("new", "http://127.1/v1", ""),
            ] {
                assert!(rejected.request(&profiles).is_err());
            }
            let local = input("new", "http://localhost:11434/v1", "");
            assert_eq!(local.request(&profiles).unwrap().1, "");
            let mut clear = same;
            clear.clear_key = true;
            assert!(clear.request(&profiles).is_err());
        }

        #[test]
        fn model_listing_retains_headers_only_for_the_saved_service() {
            let profiles = [Profile {
                id: "ours".into(),
                base_url: "https://gateway.example.test/v1".into(),
                model: "model".into(),
                api_key: "fixture-saved-key".into(),
                custom_headers: Some("x-gateway-token: fixture-header\nAuthorization: Bearer fixture-gateway-key".into()),
            }];
            let own = input("ours", "https://gateway.example.test/v1/", "");
            let (_, key, custom) = own.request(&profiles).unwrap();
            let headers = request_headers(key, custom).unwrap();
            assert_eq!(headers[AUTHORIZATION], "Bearer fixture-gateway-key");
            assert_eq!(headers["x-gateway-token"], "fixture-header");
            assert!(headers["x-gateway-token"].is_sensitive());

            let sibling = input("ours", "https://gateway.example.test/other", "");
            let (_, key, custom) = sibling.request(&profiles).unwrap();
            let headers = request_headers(key, custom).unwrap();
            assert_eq!(headers[AUTHORIZATION], "Bearer fixture-saved-key");
            assert!(!headers.contains_key("x-gateway-token"));

            let other = input("ours", "https://other.example.test/v1", "fixture-explicit-key");
            let (_, key, custom) = other.request(&profiles).unwrap();
            let headers = request_headers(key, custom).unwrap();
            assert_eq!(headers[AUTHORIZATION], "Bearer fixture-explicit-key");
            assert!(!headers.contains_key("x-gateway-token"));
        }

        #[test]
        fn model_listing_blocks_legacy_external_http_with_credentials_before_building_headers() {
            let endpoint = "http://remote.example.test/v1";
            let legacy = [Profile {
                id: "legacy-http".into(),
                base_url: endpoint.into(),
                model: "model".into(),
                api_key: "fixture-legacy-key".into(),
                custom_headers: None,
            }];
            assert!(input("legacy-http", endpoint, "").request(&legacy).unwrap_err().contains("HTTPS"));
            assert!(input("new", endpoint, "fixture-explicit").request(&legacy).unwrap_err().contains("HTTPS"));
            assert!(input("new", "http://127.0.0.1:11434/v1", "fixture-local").request(&[]).is_ok());
        }

        #[test]
        fn model_list_uses_unique_bounded_valid_ids_in_service_order() {
            let mut rows = vec![
                json!({"id": " first "}),
                json!({"id": "first"}),
                json!({"id": ""}),
                json!({"id": "with\nnewline"}),
                json!({"id": "o".repeat(257)}),
                json!({"id": 1}),
            ];
            rows.extend((0..MAX_MODELS).map(|index| json!({"id": format!("model-{index}")})));
            let body = serde_json::to_vec(&json!({"data": rows})).unwrap();
            let models = parse_models(&body).unwrap().models;
            assert_eq!(models.len(), MAX_MODELS);
            assert_eq!(&models[..2], ["first", "model-0"]);
            assert_eq!(models.last().unwrap(), &format!("model-{}", MAX_MODELS - 2));
            assert!(parse_models(br#"{"data":[]}"#).unwrap().models.is_empty());
            assert!(parse_models(br#"{"models":["other-shape"]}"#).is_err());
        }

        #[test]
        fn requests_model_list_over_loopback_without_following_redirects() {
            let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
            let port = listener.local_addr().unwrap().port();
            let server = thread::spawn(move || {
                for (expected_auth, response) in [
                    (true, "HTTP/1.1 200 OK\r\nContent-Length: 33\r\nConnection: close\r\n\r\n{\"data\":[{\"id\":\"fixture-model\"}]}"),
                    (false, "HTTP/1.1 302 Found\r\nLocation: /elsewhere\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"),
                ] {
                    let (mut connection, _) = listener.accept().unwrap();
                    connection.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
                    let reader = BufReader::new(&connection);
                    let request: Vec<_> = reader.lines().map(Result::unwrap).take_while(|line| !line.is_empty()).collect();
                    assert_eq!(request.first().unwrap(), "GET /v1/models HTTP/1.1");
                    assert_eq!(request.iter().any(|line| line.eq_ignore_ascii_case("authorization: Bearer test-key")), expected_auth);
                    connection.write_all(response.as_bytes()).unwrap();
                }
            });
            let base = format!("http://localhost:{port}/v1");
            let first = tauri::async_runtime::block_on(fetch(input("new", &base, "test-key"), &[]));
            let second = tauri::async_runtime::block_on(fetch(input("new", &base, ""), &[]));
            server.join().unwrap();
            assert_eq!(first.unwrap().models, ["fixture-model"]);
            assert!(second.err().unwrap().contains("重定向"));
        }
    }
}

fn save(target: &Path, previous: Option<&Path>, input: ModelInput) -> Result<bool, String> {
    let current = ModelSettings::read(previous)?;
    let services = match (input.services, input.profiles) {
        (Some(services), None) => services,
        (None, Some(profiles)) => profiles
            .into_iter()
            .map(|profile| ServiceInput {
                base_url: profile.base_url,
                api_key: profile.api_key,
                clear_key: profile.clear_key,
                credential_profile_id: current
                    .profiles
                    .iter()
                    .any(|saved| saved.id == profile.id)
                    .then(|| profile.id.clone()),
                models: vec![ServiceModelInput {
                    id: profile.id,
                    model: profile.model,
                }],
            })
            .collect(),
        _ => return Err("模型列表无效，请重新打开设置。".into()),
    };
    validate_ids(
        services
            .iter()
            .flat_map(|service| service.models.iter().map(|entry| entry.id.as_str())),
        &input.default_id,
    )?;
    let mut profiles = Vec::new();
    for service in services {
        profiles.extend(validated_service(service, &current.profiles)?);
    }
    let index = profiles
        .iter()
        .position(|profile| profile.id == input.default_id)
        .ok_or("请选择一个默认模型。")?;
    let primary = profiles.remove(index);
    let profiles_unchanged = current
        .profiles
        .split_first()
        .is_some_and(|(default, additional)| {
            default == &primary
                && additional.len() == profiles.len()
                && profiles.iter().all(|profile| additional.contains(profile))
        });
    if !profiles_unchanged && input.revision.is_some_and(|revision| revision != current.revision()) {
        return Err("已保存的模型配置有更新。请重新打开设置后再编辑。".into());
    }
    let settings_changed = previous != Some(target) || !profiles_unchanged;
    write_profiles(target, current.env, primary, profiles)?;
    Ok(settings_changed)
}

fn set_default(target: &Path, previous: Option<&Path>, default_id: &str) -> Result<bool, String> {
    if !valid_profile_id(default_id) {
        return Err("请选择一个已保存的模型。".into());
    }
    let ModelSettings { env, mut profiles } = ModelSettings::read(previous)?;
    let index = profiles
        .iter()
        .position(|profile| profile.id == default_id)
        .ok_or("所选模型已不在已保存的配置中，请重新打开设置。")?;
    if !usable_profile(&profiles[index]) {
        return Err("所选模型的配置不完整，请先检查模型服务。".into());
    }
    if index == 0 {
        return Ok(false);
    }
    let primary = profiles.remove(index);
    write_profiles(target, env, primary, profiles)?;
    Ok(true)
}

fn save_quick(
    target: &Path,
    previous: Option<&Path>,
    input: QuickModelInput,
    test: impl FnOnce(&Profile) -> Result<(), String>,
) -> Result<bool, String> {
    // These are the bundled presets shown by the quick form. All other addresses
    // and credential options stay in the existing model management flow.
    if !matches!(input.base_url.as_str(),
        "https://api.openai.com/v1" | "https://api.deepseek.com/v1" |
        "https://api.xiaomimimo.com/v1" | "https://token-plan-cn.xiaomimimo.com/v1" |
        "http://127.0.0.1:11434/v1" | "http://127.0.0.1:1234/v1" | "http://127.0.0.1:8000/v1"
    ) {
        return Err("请选择受支持的模型服务，或打开高级设置。".into());
    }
    let ModelSettings { env, mut profiles } = ModelSettings::read(previous)?;
    let mut random = [0u8; 12];
    getrandom::fill(&mut random).map_err(|_| "无法创建新模型配置。")?;
    let id = random.iter().map(|byte| format!("{byte:02x}")).collect();
    let mut primary = validated_service(ServiceInput {
        base_url: input.base_url,
        api_key: input.api_key.trim().into(),
        clear_key: false,
        credential_profile_id: None,
        models: vec![ServiceModelInput { id, model: input.model }],
    }, &[])?.remove(0);
    let matching = profiles.iter().position(|profile| {
        profile.base_url == primary.base_url && profile.model == primary.model
            && profile.api_key == primary.api_key && !profile.has_custom_headers()
    });
    if let Some(index) = matching {
        primary = profiles.remove(index);
    } else if profiles.len() >= PROFILE_LIMIT {
        return Err("已达模型配置上限，请打开高级设置调整已有模型。".into());
    }
    let changed = previous != Some(target) || matching != Some(0);
    test(&primary)?;
    if changed { write_profiles(target, env, primary, profiles)?; }
    Ok(changed)
}

fn usable_profile(profile: &Profile) -> bool {
    profile.base_url.len() <= 2048
        && strict_model_url(&profile.base_url).is_some()
        && validate_model_transport(&profile.base_url, &profile.api_key, profile.custom_headers.as_deref()).is_ok()
        && !profile.model.trim().is_empty()
        && profile.model.len() <= 256
        && !profile.model.contains(['\r', '\n', '\0'])
        && profile.api_key.len() <= 16384
        && !profile.api_key.contains(['\r', '\n', '\0'])
        && (!profile.api_key.trim().is_empty()
            || (keyless_loopback(&profile.base_url) && !profile.has_custom_headers()))
}

fn write_profiles(
    target: &Path,
    env: HashMap<String, String>,
    primary: Profile,
    profiles: Vec<Profile>,
) -> Result<(), String> {
    let mut env: BTreeMap<_, _> = env.into_iter().collect();
    // These two legacy names are aliases for the default, not separate settings.
    env.remove("OPENAI_MODEL");
    env.remove("VORTOONE_MODEL");
    env.insert("OPENAI_API_BASE".into(), primary.base_url);
    env.insert("DEFAULT_MODEL".into(), primary.model);
    env.insert("OPENAI_API_KEY".into(), primary.api_key);
    match primary.custom_headers {
        Some(headers) => {
            env.insert("OPENAI_CUSTOM_HEADERS".into(), headers);
        }
        None => {
            env.remove("OPENAI_CUSTOM_HEADERS");
        }
    }

    let metadata = StoredProfiles {
        version: 1,
        default_id: primary.id,
        additional: profiles,
    };
    let json = serde_json::to_string(&metadata).map_err(|_| "无法保存模型配置")?;
    let quote = |value: &str| {
        format!(
            "\"{}\"",
            value
                .replace('\\', "\\\\")
                .replace('"', "\\\"")
                .replace('$', "\\$")
        )
    };
    let mut text = format!("{PROFILE_HEADER}{json}\n");
    for (key, value) in env {
        text.push_str(&format!("{key}={}\n", quote(&value)));
    }
    atomic_write(target, &text)
}

fn atomic_write(target: &Path, text: &str) -> Result<(), String> {
    let parent = target.parent().ok_or("配置目录无效")?;
    fs::create_dir_all(parent).map_err(|_| "无法创建模型配置目录")?;
    let temporary = parent.join(format!(
        ".model-{}-{}.tmp",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos()
    ));
    let mut options = fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let result = (|| -> std::io::Result<()> {
        let mut file = options.open(&temporary)?;
        file.write_all(text.as_bytes())?;
        file.sync_all()?;
        drop(file);
        fs::rename(&temporary, target)
    })();
    if result.is_err() {
        let _ = fs::remove_file(&temporary);
    }
    result.map_err(|_| "无法保存模型配置".into())
}

fn trusted(label: &str, url: &tauri::Url) -> bool {
    crate::is_model_settings_window(label)
        && crate::packaged_page(url, "model-settings.html")
}

fn check(window: &tauri::WebviewWindow) -> Result<(), String> {
    if trusted(
        window.label(),
        &window.url().map_err(|_| "无法验证配置窗口")?,
    ) {
        Ok(())
    } else {
        Err("只有模型配置窗口可以使用此操作。".into())
    }
}

#[tauri::command]
pub async fn model_settings_get(
    window: tauri::WebviewWindow,
    app: tauri::AppHandle,
) -> Result<ModelView, String> {
    check(&window)?;
    let config = app.path().app_config_dir().map_err(|e| e.to_string())?;
    let data = app.path().app_data_dir().map_err(|e| e.to_string())?;
    tauri::async_runtime::spawn_blocking(move || {
        Ok(ModelSettings::read(env_file(&config, &data).as_deref())?.view())
    })
    .await
    .map_err(|_| "暂时无法读取模型配置。".to_string())?
}

#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
#[tauri::command]
pub async fn model_settings_list_models(
    window: tauri::WebviewWindow,
    app: tauri::AppHandle,
    input: model_list::Input,
) -> Result<model_list::Output, String> {
    check(&window)?;
    let config = app
        .path()
        .app_config_dir()
        .map_err(|_| "无法访问模型配置。")?;
    let data = app
        .path()
        .app_data_dir()
        .map_err(|_| "无法访问模型配置。")?;
    let settings = ModelSettings::read(env_file(&config, &data).as_deref())?;
    model_list::fetch(input, &settings.profiles).await
}

#[tauri::command]
pub async fn model_settings_save(
    window: tauri::WebviewWindow,
    app: tauri::AppHandle,
    input: ModelInput,
) -> Result<(), String> {
    update_model_settings(window, app, false, move |target, previous| {
        save(target, previous, input)
    })
    .await
}

#[tauri::command]
pub async fn model_settings_quick_save(
    window: tauri::WebviewWindow,
    app: tauri::AppHandle,
    input: QuickModelInput,
) -> Result<(), String> {
    if window.label() != crate::QUICK_MODEL_SETTINGS_WINDOW {
        return Err("只有快速配置窗口可以保存并测试。".into());
    }
    let handle = app.clone();
    update_model_settings(window, app, true, move |target, previous| {
        let backend = handle.state::<crate::backend::Backend>();
        let port = backend.local_port().ok_or("请先启动本机工作区。")?;
        let key = crate::backend::owner_key(&target.with_file_name(crate::places::OWNER_KEY_FILE))?;
        save_quick(target, previous, input, |profile| {
            crate::backend::probe_model_settings(port, &key, &profile.base_url, &profile.api_key, &profile.model)
        })
    }).await
}

#[tauri::command]
pub async fn model_settings_set_default(
    window: tauri::WebviewWindow,
    app: tauri::AppHandle,
    default_id: String,
) -> Result<(), String> {
    update_model_settings(window, app, false, move |target, previous| {
        set_default(target, previous, &default_id)
    })
    .await
}

async fn update_model_settings(
    window: tauri::WebviewWindow,
    app: tauri::AppHandle,
    tested: bool,
    update: impl FnOnce(&Path, Option<&Path>) -> Result<bool, String> + Send + 'static,
) -> Result<(), String> {
    check(&window)?;
    let config = app.path().app_config_dir().map_err(|e| e.to_string())?;
    let data = app.path().app_data_dir().map_err(|e| e.to_string())?;
    let handle = app.clone();
    let active_port = tauri::async_runtime::spawn_blocking(move || {
        let lifecycle = handle.state::<crate::ConnectionGate>();
        let _operation = lifecycle.maintenance().map_err(|_| "本机服务正在启动或维护，请稍后保存。")?;
        let _guard = MODEL_SETTINGS_WRITE
            .lock()
            .map_err(|_| "模型配置暂时不可用，请重试。".to_string())?;
        update(&data.join("model.env"), env_file(&config, &data).as_deref())?;
        let backend = handle.state::<crate::backend::Backend>();
        // Retry activation even after an unchanged write if the previous response was lost.
        let Some(port) = backend.local_port() else { return Ok(None); };
        let key = crate::backend::owner_key(&data.join(crate::places::OWNER_KEY_FILE))
            .map_err(|_| "模型配置已保存，本机服务暂时无法应用。请重试。".to_string())?;
        crate::backend::refresh_model_settings(port, &key, tested)?;
        Ok::<_, String>(Some(port))
    })
    .await
    .map_err(|_| "模型配置保存未完成，请重试。".to_string())??;
    if active_port.is_some_and(|port| app.state::<crate::LiveAddress>().port() == port) {
        if let Some(workspace) = app.get_webview_window(crate::LIVE) {
            let _ = workspace.eval("window.dispatchEvent(new Event('vortoone:desktop-models-changed'))");
            if tested {
                let _ = workspace.eval("window.dispatchEvent(new Event('vortoone:desktop-model-tested'))");
            }
        }
    }
    if crate::hides_on_close(window.label()) {
        // Destroying this webview during its save IPC can race a WebKit layer commit.
        let _ = window.hide();
    } else {
        let _ = window.close();
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn profile(id: &str, address: &str, model: &str, key: &str) -> ProfileInput {
        ProfileInput {
            id: id.into(),
            base_url: address.into(),
            model: model.into(),
            api_key: key.into(),
            clear_key: false,
        }
    }

    fn settings(default: &str, profiles: Vec<ProfileInput>) -> ModelInput {
        ModelInput {
            default_id: default.into(),
            services: None,
            profiles: Some(profiles),
            revision: None,
        }
    }

    fn values(path: &Path) -> HashMap<String, String> {
        crate::backend::allowed_env(&fs::read_to_string(path).unwrap())
            .into_iter()
            .collect()
    }

    #[test]
    fn full_editor_save_rejects_a_stale_list_and_preserves_a_new_default() {
        let root = test_root("stale-model-editor");
        let target = root.join("model.env");
        let with_models = |default: &str, add_deepseek: bool| {
            let mut rows = vec![
                profile("a", "https://provider-a.example/v1", "model-a", "key-a"),
                profile("b", "https://provider-b.example/v1", "model-b", "key-b"),
            ];
            if add_deepseek {
                rows.push(profile("deepseek", "https://api.deepseek.com/v1", "deepseek-flash", "key-d"));
            }
            settings(default, rows)
        };
        save(&target, None, with_models("a", false)).unwrap();
        let stale = ModelSettings::read(Some(&target)).unwrap().view().revision;

        set_default(&target, Some(&target), "b").unwrap();
        let before = fs::read(&target).unwrap();
        let mut outdated = with_models("a", true);
        outdated.revision = Some(stale);
        assert!(save(&target, Some(&target), outdated).unwrap_err().contains("有更新"));
        assert_eq!(fs::read(&target).unwrap(), before);

        let revision = ModelSettings::read(Some(&target)).unwrap().view().revision;
        for changed in [true, false] {
            let mut fresh = with_models("b", true);
            fresh.revision = Some(revision.clone());
            // If the save response was lost, repeating an already-applied edit may retry activation.
            assert_eq!(save(&target, Some(&target), fresh).unwrap(), changed);
        }
        assert_eq!(ModelSettings::read(Some(&target)).unwrap().view().default_id.as_deref(), Some("b"));
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn quick_model_preserves_old_settings_on_rejection_and_other_profiles_on_success() {
        let root = test_root("quick-model");
        let target = root.join("model.env");
        let previous = profile("prior", "https://existing.example/v1", "old-model", "old-key");
        save(&target, None, settings("prior", vec![previous])).unwrap();
        let before = fs::read(&target).unwrap();
        let input = || QuickModelInput {
            base_url: "https://api.openai.com/v1".into(),
            api_key: " fixture-key ".into(),
            model: "selected-model".into(),
        };
        let result = save_quick(&target, Some(&target), input(), |_| Err("Rejected".into()));
        assert_eq!(result.unwrap_err(), "Rejected");
        assert_eq!(fs::read(&target).unwrap(), before);

        assert!(save_quick(&target, Some(&target), input(), |draft| {
            assert_eq!(draft.api_key, "fixture-key");
            assert_eq!(fs::read(&target).unwrap(), before);
            Ok(())
        }).unwrap());
        let saved = ModelSettings::read(Some(&target)).unwrap();
        assert_eq!(saved.profiles.len(), 2);
        assert_eq!(saved.profiles[0].model, "selected-model");
        assert_eq!(saved.profiles[1].model, "old-model");
        assert!(!save_quick(&target, Some(&target), input(), |_| Ok(())).unwrap());

        let mut non_preset = input();
        non_preset.base_url = "https://other.example/v1".into();
        assert!(save_quick(&target, Some(&target), non_preset, |_| panic!("Unexpected probe")).is_err());
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn a_reset_retires_legacy_models_without_removing_the_external_file() {
        let root = test_root("reset-legacy-models");
        let legacy = root.join("external.env");
        fs::write(&legacy, "OPENAI_API_KEY=fixture").unwrap();
        fs::write(
            root.join(crate::backend::CONFIG_FILE),
            serde_json::json!({ "env_file": legacy }).to_string(),
        )
        .unwrap();
        assert_eq!(env_file(&root, &root), Some(legacy.clone()));

        let reset = crate::places::LocalState {
            ignore_legacy_model_env: true,
            ..crate::places::LocalState::default()
        };
        crate::places::write_local(&root, &reset).unwrap();
        assert_eq!(env_file(&root, &root), None);
        assert!(legacy.is_file());

        let saved = root.join("model.env");
        fs::write(&saved, "OPENAI_API_KEY=new-fixture").unwrap();
        assert_eq!(env_file(&root, &root), Some(saved));
        fs::remove_dir_all(root).unwrap();
    }

    fn test_root(suffix: &str) -> PathBuf {
        let root =
            std::env::temp_dir().join(format!("vortoone-model-{suffix}-{}", std::process::id()));
        fs::create_dir_all(&root).unwrap();
        root
    }

    #[test]
    fn remote_or_wrong_window_cannot_read_or_write_credentials() {
        assert!(trusted(
            "model-settings",
            &"tauri://localhost/model-settings.html".parse().unwrap()
        ));
        assert!(trusted(
            crate::DEEPSEEK_MODEL_SETTINGS_WINDOW,
            &"tauri://localhost/model-settings.html".parse().unwrap()
        ));
        for (label, url) in [
            ("live", "http://127.0.0.1:1234/model-settings.html"),
            ("model-settings", "https://example.test/model-settings.html"),
            ("live", "tauri://localhost/model-settings.html"),
            ("model-settings", "tauri://localhost/index.html"),
        ] {
            assert!(!trusted(label, &url.parse().unwrap()));
        }
    }

    #[test]
    fn only_an_exact_local_endpoint_can_be_saved_without_a_key() {
        for base in [
            "http://127.1/v1",
            "http://user@127.0.0.1/v1",
            "http://127.0.0.1:0/v1",
            "http://127.0.0.1:080/v1",
            "http://localhost.example.test/v1",
            "http://192.0.2.1/v1",
            "http://localhost/v1?",
            "http://localhost/%76%31",
        ] {
            assert!(!keyless_loopback(base), "{base}");
        }
        for base in [
            "http://127.0.0.1:11434/v1",
            "http://LOCALHOST/v1",
            "https://localhost:80/v1",
        ] {
            assert!(keyless_loopback(base), "{base}");
        }
        let root = test_root("invalid");
        let target = root.join("model.env");
        let request = settings(
            "cloud",
            vec![profile(
                "cloud",
                "https://provider.example.test/v1",
                "example-model",
                " ",
            )],
        );
        let error = save(&target, None, request).unwrap_err();
        assert!(error.contains("API Key"));
        assert!(!target.exists());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn clearing_a_loopback_key_preserves_the_saved_profile_when_headers_need_it() {
        use serde_json::json;

        let root = test_root("local-clear-key");
        let target = root.join("model.env");
        let base = "http://127.0.0.1:8000/v1";
        let headers = "x-gateway-token:fixture-header";
        let legacy = format!(
            "OPENAI_API_BASE={base}\nDEFAULT_MODEL=local-model\nOPENAI_API_KEY=fixture-key\n"
        );
        fs::write(
            &target,
            format!("{legacy}OPENAI_CUSTOM_HEADERS={headers}\n"),
        )
        .unwrap();
        let request = |key, clear| {
            serde_json::from_value(json!({
                "defaultId": LEGACY_PROFILE_ID,
                "services": [{
                    "baseUrl": base,
                    "apiKey": key,
                    "clearKey": clear,
                    "credentialProfileId": LEGACY_PROFILE_ID,
                    "models": [{"id": LEGACY_PROFILE_ID, "model": "local-model"}],
                }],
            }))
            .unwrap()
        };
        let view =
            serde_json::to_value(ModelSettings::read(Some(&target)).unwrap().view()).unwrap();
        assert_eq!(view["profiles"][0]["hasCustomHeaders"], true);
        assert!(!view.to_string().contains(headers));
        let before = fs::read(&target).unwrap();
        let error = save(&target, Some(&target), request("", true)).unwrap_err();
        assert!(error.contains("保留或更换 API Key"));
        assert_eq!(fs::read(&target).unwrap(), before);

        assert!(save(&target, Some(&target), request("replacement-key", false)).unwrap());
        assert_eq!(values(&target)["OPENAI_API_KEY"], "replacement-key");
        assert_eq!(values(&target)["OPENAI_CUSTOM_HEADERS"], headers);

        fs::write(&target, legacy).unwrap();
        assert!(save(&target, Some(&target), request("", true)).unwrap());
        assert_eq!(values(&target)["OPENAI_API_KEY"], "");
        let view = ModelSettings::read(Some(&target)).unwrap().view();
        assert!(view.profiles[0].is_selectable);
        assert!(!view.profiles[0].has_custom_headers);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn blank_key_reuse_is_confined_to_the_effective_service_origin() {
        let root = test_root("origin");
        let target = root.join("model.env");
        let previous = root.join("legacy.env");
        let old_key = "fixture-old-key";
        let fresh_key = "fixture-fresh-key";
        let inherited = Some("https://other.example/v1");
        assert_eq!(effective_base(&HashMap::new(), None), DEFAULT_BASE_URL);
        assert_eq!(
            effective_base(&HashMap::new(), inherited),
            inherited.unwrap()
        );
        fs::write(
            &previous,
            format!("OPENAI_API_KEY={old_key}\nOPENAI_API_BASE=\n"),
        )
        .unwrap();
        assert_eq!(
            ModelSettings::read(Some(&previous))
                .unwrap()
                .view()
                .profiles[0]
                .base_url,
            DEFAULT_BASE_URL
        );
        let input = |address, key| {
            settings(
                LEGACY_PROFILE_ID,
                vec![profile(LEGACY_PROFILE_ID, address, "fixture-model", key)],
            )
        };
        save(
            &target,
            Some(&previous),
            input("https://API.OPENAI.COM:443/alternate/v1", ""),
        )
        .unwrap();
        assert!(values(&target)["OPENAI_API_KEY"] == old_key);
        for changed in [
            "https://other.example/v1",
            "http://api.openai.com/v1",
            "https://api.openai.com:8443/v1",
        ] {
            let error = save(&target, Some(&target), input(changed, "")).unwrap_err();
            assert!(error.contains("API Key"));
            assert!(values(&target)["OPENAI_API_KEY"] == old_key);
        }
        save(
            &target,
            Some(&target),
            input("http://127.0.0.1:11434/v1", ""),
        )
        .unwrap();
        assert!(!ModelSettings::read(Some(&target)).unwrap().view().profiles[0].has_key);
        save(
            &target,
            Some(&target),
            input("https://other.example/v1", fresh_key),
        )
        .unwrap();
        assert!(values(&target)["OPENAI_API_KEY"] == fresh_key);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn malformed_endpoints_do_not_identify_an_origin_for_key_reuse() {
        for malformed in [
            "https:/api.openai.com/v1",
            "https:///api.openai.com/v1",
            "https://@api.openai.com/v1",
            "https://api.openai.com:/v1",
            "https://api.openai.com/invalid%xx",
            "https://api.openai.com/v1?",
            "https://api.openai.com/v1#",
            "https://api.openai.com/with space",
        ] {
            assert!(model_key_origin(malformed).is_none(), "{malformed}");
        }
        assert_eq!(
            model_key_origin("https://API.OPENAI.COM:443/v1/encoded%20segment"),
            model_key_origin(DEFAULT_BASE_URL)
        );
    }

    #[test]
    fn private_atomic_settings_round_trip_and_never_return_the_key() {
        let root = test_root("private");
        let target = root.join("model.env");
        let input = |key, clear_key| {
            let mut local = profile("local", "http://localhost:11434/v1", "local-model", key);
            local.clear_key = clear_key;
            settings("local", vec![local])
        };
        save(&target, None, input("key#part$HOME\\\"", false)).unwrap();
        let response =
            serde_json::to_string(&ModelSettings::read(Some(&target)).unwrap().view()).unwrap();
        assert!(!response.contains("key#part") && response.contains("\"hasKey\":true"));
        assert_eq!(values(&target)["OPENAI_API_KEY"], "key#part$HOME\\\"");
        save(&target, Some(&target), input("", false)).unwrap();
        assert!(ModelSettings::read(Some(&target)).unwrap().view().profiles[0].has_key);
        save(&target, Some(&target), input("", true)).unwrap();
        assert!(!ModelSettings::read(Some(&target)).unwrap().view().profiles[0].has_key);
        assert!(save(&target, None, input("injected\nPATH=evil", false)).is_err());
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(
                fs::metadata(&target).unwrap().permissions().mode() & 0o777,
                0o600
            );
        }
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn legacy_profiles_migrate_and_only_the_current_default_reaches_the_runtime() {
        let root = test_root("profiles");
        let previous = root.join("legacy.env");
        let target = root.join("model.env");
        let cloud = "https://provider.example.test/v1";
        let local = "http://localhost:11434/v1";
        fs::write(
            &previous,
            format!(
                "OPENAI_API_BASE={cloud}\nOPENAI_MODEL=cloud-model\nOPENAI_API_KEY=key-one\n\
             OPENAI_CUSTOM_HEADERS=x-gateway-token:legacy-token\nOPENAI_MAX_RETRIES=2\n",
            ),
        )
        .unwrap();
        let legacy = ModelSettings::read(Some(&previous)).unwrap().view();
        assert_eq!(legacy.default_id.as_deref(), Some(LEGACY_PROFILE_ID));
        assert_eq!(legacy.profiles[0].model, "cloud-model");
        let inputs = |local_key| {
            vec![
                profile(LEGACY_PROFILE_ID, cloud, "cloud-model", ""),
                profile("local", local, "local-model:7b", local_key),
            ]
        };
        assert!(save(
            &target,
            Some(&previous),
            settings(LEGACY_PROFILE_ID, inputs("key-two"))
        )
        .unwrap());
        let env = values(&target);
        assert!(env.values().all(
            |value| !matches!(value.as_str(), "key-two" | "local-model:7b") && value != local
        ));
        assert_eq!(env["OPENAI_API_KEY"], "key-one");
        assert_eq!(env["OPENAI_CUSTOM_HEADERS"], "x-gateway-token:legacy-token");
        assert!(save(
            &target,
            Some(&target),
            settings(LEGACY_PROFILE_ID, inputs("key-two-replaced"))
        )
        .unwrap());
        assert!(save(&target, Some(&target), settings("local", inputs(""))).unwrap());
        let env = values(&target);
        assert_eq!(env["OPENAI_API_BASE"], local);
        assert_eq!(env["DEFAULT_MODEL"], "local-model:7b");
        assert_eq!(env["OPENAI_API_KEY"], "key-two-replaced");
        assert_eq!(env["OPENAI_MAX_RETRIES"], "2");
        assert!(!env.contains_key("OPENAI_CUSTOM_HEADERS"));
        assert!(!env
            .values()
            .any(|value| matches!(value.as_str(), "key-one" | "cloud-model") || value == cloud));
        let view = ModelSettings::read(Some(&target)).unwrap().view();
        assert_eq!(view.default_id.as_deref(), Some("local"));
        assert_eq!(view.profiles.len(), 2);
        assert!(view.profiles.iter().all(|profile| profile.has_key));
        assert!(save(
            &target,
            Some(&target),
            settings(LEGACY_PROFILE_ID, inputs(""))
        )
        .unwrap());
        assert_eq!(
            values(&target)["OPENAI_CUSTOM_HEADERS"],
            "x-gateway-token:legacy-token"
        );
        assert_eq!(values(&target)["OPENAI_API_KEY"], "key-one");
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn reconnects_for_profile_removal_and_default_id_but_not_a_noop() {
        let root = test_root("profile-identity");
        let target = root.join("model.env");
        let address = "https://provider.example.test/v1";
        let input = |default, ids: &[&str]| {
            let profiles = ids.iter().map(|id| profile(id, address, "same-model", "same-key"));
            settings(default, profiles.collect())
        };
        assert!(save(&target, None, input("a", &["a", "b", "c"])).unwrap());
        assert!(!save(&target, Some(&target), input("a", &["a", "c", "b"])).unwrap());
        assert!(save(&target, Some(&target), input("b", &["a", "b", "c"])).unwrap());
        assert!(save(&target, Some(&target), input("b", &["a", "b"])).unwrap());
        assert!(!save(&target, Some(&target), input("b", &["a", "b"])).unwrap());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn switching_the_default_preserves_saved_service_credentials_and_runtime_settings() {
        let root = test_root("switch-default");
        let target = root.join("model.env");
        let first = Profile {
            id: "first".into(),
            base_url: "https://first.example.test/v1".into(),
            model: "shared-model-name".into(),
            api_key: "first-key".into(),
            custom_headers: Some("x-first-token:first-header".into()),
        };
        let second = Profile {
            id: "second".into(),
            base_url: "https://second.example.test/v1".into(),
            model: "shared-model-name".into(),
            api_key: "latest-second-key".into(),
            custom_headers: Some("x-second-token:second-header".into()),
        };
        let other = Profile {
            id: "third".into(),
            base_url: "http://localhost:11434/v1".into(),
            model: "local-model".into(),
            api_key: String::new(),
            custom_headers: None,
        };
        write_profiles(
            &target,
            HashMap::from([("OPENAI_MAX_RETRIES".into(), "2".into())]),
            first,
            vec![second, other],
        )
        .unwrap();

        assert!(set_default(&target, Some(&target), "second").unwrap());
        let selected = ModelSettings::read(Some(&target)).unwrap();
        assert_eq!(selected.view().default_id.as_deref(), Some("second"));
        assert_eq!(
            selected.env["OPENAI_API_BASE"],
            "https://second.example.test/v1"
        );
        assert_eq!(selected.env["OPENAI_API_KEY"], "latest-second-key");
        assert_eq!(
            selected.env["OPENAI_CUSTOM_HEADERS"],
            "x-second-token:second-header"
        );
        assert_eq!(selected.env["OPENAI_MAX_RETRIES"], "2");
        assert_eq!(selected.profiles[1].api_key, "first-key");
        assert_eq!(selected.profiles[2].id, "third");
        assert!(!set_default(&target, Some(&target), "second").unwrap());

        assert!(set_default(&target, Some(&target), "first").unwrap());
        assert_eq!(
            values(&target)["OPENAI_CUSTOM_HEADERS"],
            "x-first-token:first-header"
        );
        assert!(set_default(&target, Some(&target), "third").unwrap());
        assert_eq!(values(&target)["OPENAI_API_KEY"], "");
        assert!(!values(&target).contains_key("OPENAI_CUSTOM_HEADERS"));
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn selecting_an_invalid_missing_or_unusable_saved_model_does_not_change_the_file() {
        let root = test_root("reject-default");
        let target = root.join("model.env");
        let profile = |id: &str, address: &str, model: &str, key: &str| Profile {
            id: id.into(),
            base_url: address.into(),
            model: model.into(),
            api_key: key.into(),
            custom_headers: None,
        };
        let cloud = "https://service.example.test/v1";
        let local = "http://localhost:11434/v1";
        write_profiles(
            &target,
            HashMap::new(),
            profile("cloud", cloud, "cloud-model", "saved-key"),
            vec![
                profile("no-model", cloud, "", "saved-key"),
                profile("no-key", cloud, "cloud-model", ""),
                profile("bad-url", "file:///invalid", "model", "saved-key"),
                profile("usable", local, "local-model", ""),
            ],
        )
        .unwrap();
        let selectable: Vec<_> = ModelSettings::read(Some(&target))
            .unwrap()
            .view()
            .profiles
            .into_iter()
            .filter(|profile| profile.is_selectable)
            .map(|profile| profile.id)
            .collect();
        assert_eq!(selectable, ["cloud", "usable"]);
        let original = fs::read(&target).unwrap();
        for id in ["not valid", "removed", "no-model", "no-key", "bad-url"] {
            assert!(set_default(&target, Some(&target), id).is_err());
            assert_eq!(fs::read(&target).unwrap(), original);
        }
        assert!(set_default(&target, Some(&target), "usable").unwrap());
        assert_eq!(values(&target)["DEFAULT_MODEL"], "local-model");
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn grouped_services_preserve_the_default_and_reuse_only_one_saved_credential_group() {
        use serde_json::json;

        let root = test_root("grouped-services");
        let target = root.join("model.env");
        let base = "https://group.example.test/v1";
        let headers = "x-gateway-token:header-secret";
        fs::write(
            &target,
            format!("OPENAI_API_BASE={base}\nDEFAULT_MODEL=original\nOPENAI_API_KEY=secret-one\nOPENAI_CUSTOM_HEADERS={headers}\n"),
        )
        .unwrap();
        let service = |url: &str, key: &str, reference: Option<&str>, models: &[(&str, &str)]| {
            json!({
                "baseUrl": url,
                "apiKey": key,
                "clearKey": false,
                "credentialProfileId": reference,
                "models": models.iter().map(|(id, model)| json!({"id": id, "model": model})).collect::<Vec<_>>(),
            })
        };
        let request = |default: &str, services: Vec<serde_json::Value>| {
            serde_json::from_value(json!({"defaultId": default, "services": services})).unwrap()
        };
        let with_extra = request(
            LEGACY_PROFILE_ID,
            vec![
                service(
                    base,
                    "",
                    Some(LEGACY_PROFILE_ID),
                    &[(LEGACY_PROFILE_ID, "original"), ("extra", "new-model")],
                ),
                service(base, "secret-two", None, &[("other-key", "another-model")]),
                service(base, "secret-one", None, &[("other-headers", "no-header")]),
                service(
                    "https://group.example.test/v1/",
                    "secret-one",
                    None,
                    &[("other-address", "raw-trailing-slash")],
                ),
            ],
        );
        assert!(save(&target, Some(&target), with_extra).unwrap());
        let view =
            serde_json::to_value(ModelSettings::read(Some(&target)).unwrap().view()).unwrap();
        assert_eq!(view["defaultId"], LEGACY_PROFILE_ID);
        assert_eq!(view["profiles"][1]["serviceId"], LEGACY_PROFILE_ID);
        assert_eq!(view["profiles"][2]["serviceId"], "other-key");
        assert_eq!(view["profiles"][3]["serviceId"], "other-headers");
        assert_eq!(view["profiles"][4]["serviceId"], "other-address");
        assert!(!view.to_string().contains("secret"));
        assert_eq!(values(&target)["DEFAULT_MODEL"], "original");
        let mut reordered = ModelSettings::read(Some(&target)).unwrap();
        reordered.profiles.swap(0, 1);
        let view = reordered.view();
        assert_eq!(view.profiles[0].id, "extra");
        assert_eq!(view.profiles[0].service_id, LEGACY_PROFILE_ID);

        // The pre-save representative is a credential reference even when it is removed.
        let without_original = request(
            "extra",
            vec![
                service(base, "", Some(LEGACY_PROFILE_ID), &[("extra", "new-model")]),
                service(
                    base,
                    "",
                    Some("other-key"),
                    &[("other-key", "another-model")],
                ),
                service(
                    base,
                    "",
                    Some("other-headers"),
                    &[("other-headers", "no-header")],
                ),
                service(
                    "https://group.example.test/v1/",
                    "",
                    Some("other-address"),
                    &[("other-address", "raw-trailing-slash")],
                ),
            ],
        );
        assert!(save(&target, Some(&target), without_original).unwrap());
        let saved = ModelSettings::read(Some(&target)).unwrap();
        assert_eq!(saved.profiles.len(), 4);
        assert_eq!(saved.profiles[0].id, "extra");
        assert_eq!(saved.profiles[0].api_key, "secret-one");
        assert_eq!(saved.profiles[1].api_key, "secret-two");
        assert_eq!(values(&target)["OPENAI_CUSTOM_HEADERS"], headers);
        assert_eq!(values(&target)["DEFAULT_MODEL"], "new-model");

        let with_new_key = request(
            "extra",
            vec![
                service(
                    base,
                    "replacement-key",
                    Some("extra"),
                    &[("extra", "new-model"), ("more", "extra-model")],
                ),
                service(
                    base,
                    "",
                    Some("other-key"),
                    &[("other-key", "another-model")],
                ),
            ],
        );
        assert!(save(&target, Some(&target), with_new_key).unwrap());
        let saved = ModelSettings::read(Some(&target)).unwrap();
        assert_eq!(saved.profiles[0].api_key, "replacement-key");
        assert_eq!(saved.profiles[1].api_key, "replacement-key");
        assert_eq!(saved.profiles[2].api_key, "secret-two");
        assert_eq!(values(&target)["OPENAI_CUSTOM_HEADERS"], headers);

        let before = fs::read(&target).unwrap();
        let cross_origin = request(
            "extra",
            vec![service(
                "https://different.example.test/v1",
                "",
                Some("extra"),
                &[("extra", "new-model")],
            )],
        );
        assert!(save(&target, Some(&target), cross_origin)
            .unwrap_err()
            .contains("API Key"));
        assert_eq!(fs::read(&target).unwrap(), before);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn invalid_collection_or_unowned_profile_key_cannot_overwrite_the_settings() {
        let root = test_root("guard");
        let target = root.join("model.env");
        let cloud = "https://provider.example.test/v1";
        let make = |id, key| profile(id, cloud, "fixture-model", key);
        save(
            &target,
            None,
            settings("one", vec![make("one", "fixture-key")]),
        )
        .unwrap();
        let saved = fs::read(&target).unwrap();
        for invalid in [
            settings("one", vec![make("one", ""), make("one", "")]),
            settings("missing", vec![make("one", "")]),
            settings("one", vec![make("one", ""), make("two", "")]),
            settings(
                "one",
                vec![make("one", ""), make("two/invalid", "new-fixture-key")],
            ),
        ] {
            assert!(save(&target, Some(&target), invalid).is_err());
            assert_eq!(fs::read(&target).unwrap(), saved);
        }
        fs::write(
            &target,
            format!("{PROFILE_HEADER}invalid\nDEFAULT_MODEL=example\n"),
        )
        .unwrap();
        assert!(ModelSettings::read(Some(&target)).is_err());
        assert!(save(
            &target,
            Some(&target),
            settings("one", vec![make("one", "new-fixture-key")])
        )
        .is_err());
        fs::remove_dir_all(root).unwrap();
    }
}
