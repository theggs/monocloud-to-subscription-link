"""Private account management and credential-protected subscription downloads."""

import base64
import secrets
from dataclasses import replace
from datetime import UTC, datetime
from html import escape
from importlib.resources import files
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool

from monocloud_subscription.config import Config
from monocloud_subscription.monocloud import (
    SIGN_OUT_REASONS,
    AuthenticationError,
    MonoCloudClient,
    MonoCloudError,
    OAuthConfigurationError,
)
from monocloud_subscription.subscription import (
    fetch_subscription_catalog,
    generate_subscription,
)
from monocloud_subscription.subscription_state import SubscriptionStore
from monocloud_subscription.tokens import TokenStore

_SUBSCRIPTION_MODES = {
    "clash.yaml": None,
    "clash-proxy.yaml": False,
    "clash-tailscale.yaml": True,
}


class LoginRequest(BaseModel):
    email: str = Field(min_length=1, max_length=320)
    password: SecretStr = Field(min_length=1, max_length=4096)


class SubscriptionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tailscale_enabled: StrictBool


def normalized_origin(value: str) -> tuple[str, str, int] | None:
    try:
        url = urlsplit(value)
        if (
            url.scheme not in ("http", "https")
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or url.path
            or url.query
            or url.fragment
        ):
            return None
        port = (
            url.port if url.port is not None else (443 if url.scheme == "https" else 80)
        )
        return url.scheme, url.hostname, port
    except ValueError:
        return None


def create_app(
    config: Config,
    *,
    admin_password: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    resources = files("monocloud_subscription").joinpath("static")
    store = TokenStore(
        config.token_file, legacy_refresh_file=config.data_dir / "account-refresh.json"
    )
    subscriptions = SubscriptionStore(config.data_dir / "subscription.json")
    subscriptions.load()  # Initialize once before concurrent requests can arrive.

    def secure(response: Response) -> Response:
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'"
        )
        return response

    def error(
        code: str, status: int, headers: dict[str, str] | None = None
    ) -> Response:
        return secure(JSONResponse({"code": code}, status_code=status, headers=headers))

    @app.middleware("http")
    async def protect(request: Request, call_next):
        host = request.headers.get("host", "")
        expected = (
            normalized_origin(f"{request.scope['scheme']}://{host}") if host else None
        )
        if expected is None:
            return error("invalid_host", 400)
        is_download = (
            request.url.path == "/subscriptions"
            or request.url.path.startswith("/subscriptions/")
        )
        if not is_download:
            if admin_password:
                try:
                    scheme, encoded = request.headers.get("authorization", "").split(
                        " ", 1
                    )
                    if scheme.lower() != "basic":
                        raise ValueError
                    username, password = (
                        base64.b64decode(encoded, validate=True).decode().split(":", 1)
                    )
                    allowed = secrets.compare_digest(
                        username.encode(), b"admin"
                    ) and secrets.compare_digest(
                        password.encode(), admin_password.encode()
                    )
                except (ValueError, UnicodeDecodeError):
                    allowed = False
                if not allowed:
                    return error(
                        "management_auth_required",
                        401,
                        headers={
                            "WWW-Authenticate": 'Basic realm="Subscription management", charset="UTF-8"',
                        },
                    )
            elif expected[1] not in ("localhost", "127.0.0.1", "::1"):
                return error("local_access_only", 403)

        if request.method == "POST":
            origin = request.headers.get("origin")
            if origin is not None and normalized_origin(origin) != expected:
                return error("cross_origin_rejected", 403)
            if (
                request.headers.get("content-type", "").split(";", 1)[0]
                != "application/json"
            ):
                return error("json_required", 415)

        return secure(await call_next(request))

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request, exception):
        # Framework defaults include input values, which can contain passwords.
        return error(
            (
                "invalid_login_input"
                if request.url.path == "/api/login"
                else "invalid_input"
            ),
            422,
        )

    @app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
    def index():
        page = resources.joinpath("login.html").read_text(encoding="utf-8")
        guide = resources.joinpath("guides", "clash-mi.html").read_text(
            encoding="utf-8"
        )
        return HTMLResponse(page.replace("<!-- CLIENT_GUIDES -->", guide))

    @app.get("/node-details", response_class=HTMLResponse)
    def node_details():
        details = []
        try:
            with httpx.Client(transport=transport) as http:
                plans, _ = fetch_subscription_catalog(
                    config, http, node_details=details
                )
        except AuthenticationError:
            content = (
                '<p class="alert err">请返回管理页，登录 MonoCloud 账户后再查看。</p>'
            )
        except MonoCloudError:
            content = '<p class="alert err">暂时无法读取节点详情，请稍后重试。</p>'
        else:
            sections = []
            for plan in plans:
                rows = [node for node in details if node.service_id == plan.service_id]
                body = (
                    "".join(
                        f'<tr><th scope="row">{escape(node.name)}</th>'
                        '<td class="node-source" data-label="来源">'
                        f"{'旧版接口' if node.source == 'legacy' else '新版接口'}</td>"
                        '<td class="node-status" data-label="状态">'
                        f'<span class="status {"ok" if node.exportable else "warn"}">'
                        f"{'正常' if node.exportable else '异常'}</span></td>"
                        f'<td class="node-reason" data-label="说明">{escape(node.reason)}</td></tr>'
                        for node in rows
                    )
                    or '<tr><td colspan="4">当前套餐没有节点。</td></tr>'
                )
                sections.append(
                    f'<section class="panel node-plan"><div class="ph"><h2>{escape(plan.name)}</h2></div>'
                    '<div class="pb"><table class="node-table"><colgroup>'
                    '<col class="col-name"><col class="col-source">'
                    '<col class="col-status"><col class="col-reason"></colgroup><thead><tr>'
                    '<th scope="col">节点</th><th scope="col">来源</th>'
                    '<th scope="col">状态</th><th scope="col">说明</th>'
                    f"</tr></thead><tbody>{body}</tbody></table></div></section>"
                )
            content = "".join(sections) or '<p class="txt">当前没有可用套餐。</p>'
        return HTMLResponse(
            '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            "<title>套餐和节点详情 · MonoCloud 订阅</title>"
            '<link rel="stylesheet" href="assets/login.css">'
            '<link rel="stylesheet" href="assets/node-details.css"></head><body>'
            '<header class="bar"><a class="logo" href="./">返回订阅管理</a></header>'
            '<main class="node-details"><h1>套餐和节点详情</h1>'
            '<p class="lead">按套餐列出全部节点。状态表示配置兼容情况，未进行连通性检测。</p>'
            f"{content}</main></body></html>"
        )

    @app.get("/assets/{name}")
    def asset(name: str):
        types = {
            "login.css": "text/css",
            "login.js": "text/javascript",
            "favicon.svg": "image/svg+xml",
            "node-details.css": "text/css",
        }
        if name not in types:
            return error("not_found", 404)
        return Response(resources.joinpath(name).read_bytes(), media_type=types[name])

    def _account_status(verify: bool, *, include_nodes: bool = False):
        try:
            session = store.load_session()
            token = session.access_token
        except ValueError:
            token = None
        result = {
            "oauth_configured": bool(
                config.monocloud.client_id and config.monocloud.client_secret
            ),
            "token_saved": token is not None,
        }
        refreshed_at = session.refreshed_at if token is not None else None
        if refreshed_at is not None:
            result["refreshed_at"] = refreshed_at
        if not verify:
            return result
        state = "signed_out"
        names = []
        node_count = None
        if token is not None:
            try:
                with httpx.Client(transport=transport) as http:
                    if include_nodes:
                        plans, nodes = fetch_subscription_catalog(config, http)
                        node_count = len(nodes)
                    else:
                        plans = MonoCloudClient(
                            config.monocloud, http, token_store=store
                        ).fetch_plans(token)
                state = "connected"
                names = [plan.name for plan in plans]
            except AuthenticationError as exc:
                state = "expired"
                if (
                    include_nodes
                    and exc.status == 403
                    and exc.code not in SIGN_OUT_REASONS
                ):
                    state = "unavailable"
            except MonoCloudError:
                state = "unavailable"
        # Authentication can invalidate or rotate the saved session during I/O.
        try:
            session = store.load_session()
        except ValueError:
            session = None
        result["token_saved"] = session is not None
        result.pop("refreshed_at", None)
        if session is not None and session.refreshed_at is not None:
            result["refreshed_at"] = session.refreshed_at
        result.update(account_state=state, plan_count=len(names), plan_names=names)
        if include_nodes:
            result["node_count"] = node_count
            if state == "connected" and session is not None:
                refreshed_at = datetime.now(UTC).isoformat()
                try:
                    store.save_session(replace(session, refreshed_at=refreshed_at))
                except ValueError:
                    return error("refresh_time_save_failed", 500)
                result["refreshed_at"] = refreshed_at
        return result

    def account_status(verify: bool, *, include_nodes: bool = False):
        if not verify:
            # Atomic session files make local reads consistent without waiting
            # for unrelated upstream requests to release the account lock.
            return _account_status(False)
        # Serialize refresh metadata with account login and token rotation.
        with store.locked():
            return _account_status(verify, include_nodes=include_nodes)

    @app.get("/api/status")
    def status(verify: bool = False):
        return account_status(verify)

    @app.post("/api/refresh")
    def refresh_account():
        return account_status(True, include_nodes=True)

    @app.post("/api/login")
    def login(credentials: LoginRequest):
        if not config.monocloud.client_id or not config.monocloud.client_secret:
            return error("oauth_not_configured", 503)
        if not credentials.email.strip():
            return error("invalid_login_input", 422)
        try:
            with httpx.Client(transport=transport) as http:
                session = MonoCloudClient(config.monocloud, http).login_session(
                    credentials.email.strip(), credentials.password.get_secret_value()
                )
        except OAuthConfigurationError:
            return error("oauth_client_rejected", 503)
        except AuthenticationError:
            return error("login_rejected", 401)
        except MonoCloudError:
            return error("upstream_unavailable", 502)
        try:
            with store.locked():
                store.save_session(session)
        except ValueError:
            return error("token_save_failed", 500)
        return {"token_saved": True}

    def subscription_details(request: Request):
        state = subscriptions.load()
        key = config.subscription_key or state.key
        base = config.server.public_url or str(request.base_url).rstrip("/")
        path = f"{base}/subscriptions"
        return {
            "url": f"{path}/{key}/clash.yaml",
            "proxy_url": f"{path}/{state.profile_key(False)}/clash-proxy.yaml",
            "tailscale_url": f"{path}/{state.profile_key(True)}/clash-tailscale.yaml",
            "tailscale_enabled": (
                state.tailscale_enabled
                if state.tailscale_enabled is not None
                else config.tailscale.enabled
            ),
            # Retained for clients managing the original clash.yaml link.
            "tailscale_choice_saved": state.tailscale_enabled is not None,
        }

    @app.get("/api/subscription")
    def subscription_status(request: Request):
        try:
            return subscription_details(request)
        except ValueError:
            return error("subscription_state_unavailable", 500)

    @app.post("/api/subscription")
    def subscription_settings(settings: SubscriptionRequest, request: Request):
        try:
            subscriptions.set_enabled(settings.tailscale_enabled)
            return subscription_details(request)
        except ValueError:
            return error("subscription_state_save_failed", 500)

    @app.api_route("/subscriptions/{key}/{filename}", methods=["GET", "HEAD"])
    def download(key: str, filename: str):
        if filename not in _SUBSCRIPTION_MODES:
            return error("not_found", 404)
        try:
            state = subscriptions.load()
        except ValueError:
            return error("subscription_state_unavailable", 500)
        enabled = _SUBSCRIPTION_MODES[filename]
        expected_key = (
            config.subscription_key or state.key
            if enabled is None
            else state.profile_key(enabled)
        )
        if not secrets.compare_digest(key.encode(), expected_key.encode()):
            return error("not_found", 404)
        if enabled is None:
            enabled = (
                state.tailscale_enabled
                if state.tailscale_enabled is not None
                else config.tailscale.enabled
            )
        effective = replace(
            config, tailscale=replace(config.tailscale, enabled=enabled)
        )
        try:
            with httpx.Client(transport=transport) as http:
                content = generate_subscription(effective, http)
        except AuthenticationError:
            return error("login_required", 401)
        except ValueError:
            return error("generation_failed", 502)
        return Response(
            content,
            media_type="application/yaml",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    return app
