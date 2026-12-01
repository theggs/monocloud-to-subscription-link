import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urljoin, urlsplit

import httpx
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from monocloud_subscription.config import load_config
from monocloud_subscription.monocloud import MonoCloudSettings
from monocloud_subscription.tokens import TokenStore
from monocloud_subscription.web import create_app


class LoginPageTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_node_details_are_grouped_private_and_escaped(self):
        self.config = replace(
            self.config, monocloud=replace(self.config.monocloud, api_version="v2")
        )
        TokenStore(self.config.token_file).save("private-access-token")

        def upstream(request):
            if request.url.path.startswith("/api/shadowsocks/"):
                return httpx.Response(
                    200,
                    json=[
                        {
                            "alias": "Legacy SS",
                            "hostname": "private-legacy.invalid",
                            "port": 443,
                            "encryption": "aes-128-gcm",
                            "password": "private-legacy-password",
                        }
                    ]
                    if request.url.path.endswith("/1")
                    else [],
                )
            if request.url.path == "/api/v2/services":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "id": 1,
                                "connectable": True,
                                "plan": {"name": "Standard <plan>"},
                            },
                            {"id": 2, "connectable": True, "plan": {"name": "Premium"}},
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "service_id": 1,
                            "servers": [
                                {
                                    "protocol": "monolite",
                                    "alias": "Relay <img src=x>",
                                    "host": "private-host.invalid",
                                    "port": 443,
                                    "auth": {
                                        "server_key": "private-server-key",
                                        "user_key": "private-user-key",
                                    },
                                    "params": {},
                                },
                                {
                                    "protocol": "shadowsocks",
                                    "alias": "Normal SS",
                                    "host": "private-host.invalid",
                                    "port": 443,
                                    "params": {"method": "aes-128-gcm"},
                                    "auth": {"password": "private-good-password"},
                                },
                            ],
                        },
                        {
                            "service_id": 2,
                            "servers": [
                                {
                                    "protocol": "shadowsocks",
                                    "alias": "Bad SS",
                                    "host": "private-host.invalid",
                                    "port": 443,
                                    "params": {"method": ""},
                                    "auth": {"password": "private-node-password"},
                                }
                            ],
                        },
                    ]
                },
            )

        app = create_app(
            self.config,
            admin_password="private-admin",
            transport=httpx.MockTransport(upstream),
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        ) as client:
            self.assertEqual((await client.get("/node-details")).status_code, 401)
            auth = ("admin", "private-admin")
            page = await client.get("/", auth=auth)
            self.assertIn('href="node-details"', page.text)
            self.assertIn("查看套餐和节点详情", page.text)
            response = await client.get("/node-details", auth=auth)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertIn("Standard &lt;plan&gt;", response.text)
            self.assertIn("Relay &lt;img src=x&gt;", response.text)
            self.assertIn("Premium", response.text)
            self.assertIn("Bad SS", response.text)
            self.assertIn("Normal SS", response.text)
            self.assertIn(
                '<td class="node-source" data-label="来源">新版接口</td>', response.text
            )
            self.assertIn(
                '<td class="node-source" data-label="来源">旧版接口</td>', response.text
            )
            self.assertIn('<th scope="col">来源</th>', response.text)
            self.assertNotIn('<th scope="col">协议</th>', response.text)
            self.assertNotIn('class="node-origin"', response.text)
            self.assertIn("正常", response.text)
            self.assertIn("异常", response.text)
            self.assertIn('<th scope="col">状态</th>', response.text)
            self.assertIn('<th scope="col">说明</th>', response.text)
            self.assertNotIn("状态与说明", response.text)
            self.assertNotIn("可导出", response.text)
            self.assertNotIn("未导出", response.text)
            self.assertIn(
                "该节点未提供 Shadowsocks 加密算法，无法生成配置。", response.text
            )
            self.assertIn("MonoLite", response.text)
            self.assertIn(
                "节点使用私有协议 MonoLite ，可能引起客户端报错。", response.text
            )
            self.assertIn("加密算法", response.text)
            self.assertNotIn("private-", response.text)
            self.assertNotIn("<img", response.text)

    async def test_v2_login_persists_refresh_state_without_returning_credentials(self):
        self.config = replace(
            self.config, monocloud=replace(self.config.monocloud, api_version="v2")
        )
        response = await self.client(
            payload={
                "access_token": "synthetic-access",
                "refresh_token": "synthetic-refresh",
                "expires_in": 3600,
            }
        ).post(
            "/api/login",
            json={"email": "user@example.invalid", "password": "synthetic-password"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            TokenStore(self.config.token_file).load_session().refresh_token,
            "synthetic-refresh",
        )
        for value in ("synthetic-access", "synthetic-refresh", "synthetic-password"):
            self.assertNotIn(value, response.text)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        path = Path(self.temp.name) / "config.toml"
        path.write_text(
            'data_dir = "data"\n[monocloud]\napi_version = "legacy"\nclient_id = "fake-client"\nclient_secret = "fake-client-secret"\n',
            encoding="utf-8",
        )
        self.config = load_config(path)
        self.requests = []

    def client(
        self, status=200, payload=None, admin_password=None, base_url="http://localhost"
    ):
        if payload is None:
            payload = {"access_token": "fake-access-token"}

        def handle(request):
            self.requests.append(request)
            return httpx.Response(status, json=payload)

        app = create_app(
            self.config,
            admin_password=admin_password,
            transport=httpx.MockTransport(handle),
        )
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=base_url
        )
        self.addAsyncCleanup(client.aclose)
        return client

    async def test_page_and_packaged_assets_are_available_without_secrets(self):
        client = self.client()
        page = await client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn('name="password"', page.text)
        self.assertNotIn("fake-client-secret", page.text)
        self.assertEqual((await client.get("/assets/login.css")).status_code, 200)
        self.assertEqual((await client.get("/assets/login.js")).status_code, 200)
        self.assertEqual(page.headers["cache-control"], "no-store")

    async def test_page_assets_resolve_inside_reverse_proxy_mount(self):
        class Assets(HTMLParser):
            def __init__(self):
                super().__init__()
                self.urls = []

            def handle_starttag(self, tag, attributes):
                attributes = dict(attributes)
                if tag == "script":
                    self.urls.append(attributes["src"])
                elif tag == "link":
                    self.urls.append(attributes["href"])

        client = self.client()
        assets = Assets()
        assets.feed((await client.get("/")).text)
        for url in assets.urls:
            external = urlsplit(urljoin("https://example.invalid/mono/", url)).path
            self.assertTrue(external.startswith("/mono/"), external)
            # A strip-prefix reverse proxy forwards this path to the application.
            self.assertEqual(
                (await client.get(external.removeprefix("/mono"))).status_code, 200
            )

    async def test_login_saves_only_token_and_returns_no_secrets(self):
        response = await self.client().post(
            "/api/login",
            json={"email": "user@example.invalid", "password": "fake-password"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["token_saved"])
        self.assertEqual(TokenStore(self.config.token_file).load(), "fake-access-token")
        for secret in ("fake-password", "fake-access-token", "fake-client-secret"):
            self.assertNotIn(secret, response.text)
        self.assertNotIn("fake-password", self.config.token_file.read_text())
        self.assertEqual(len(self.requests), 1)

    async def test_rejected_login_preserves_existing_token(self):
        TokenStore(self.config.token_file).save("fake-old-token")
        response = await self.client(
            401, {"message": "fake-upstream-private-value"}
        ).post(
            "/api/login",
            json={"email": "user@example.invalid", "password": "fake-password"},
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(TokenStore(self.config.token_file).load(), "fake-old-token")
        self.assertNotIn("fake-upstream-private-value", response.text)

    async def test_validation_errors_never_echo_input(self):
        client = self.client()
        for payload in (
            {"password": "fake-private-input"},
            {
                "email": "user@example.invalid",
                "password": {"secret": "fake-private-input"},
            },
        ):
            with self.subTest(payload=payload):
                response = await client.post("/api/login", json=payload)
                self.assertEqual(response.status_code, 422)
                self.assertNotIn("fake-private-input", response.text)
        self.assertEqual(self.requests, [])

    async def test_status_reports_saved_token_without_claiming_remote_validity(self):
        client = self.client()
        self.assertEqual(
            (await client.get("/api/status")).json(),
            {"oauth_configured": True, "token_saved": False},
        )
        TokenStore(self.config.token_file).save("fake-existing-token")
        response = await client.get("/api/status")
        self.assertTrue(response.json()["token_saved"])
        self.assertNotIn("fake-existing-token", response.text)
        self.assertEqual(self.requests, [])

    async def test_missing_oauth_settings_does_not_contact_upstream(self):
        self.config = replace(self.config, monocloud=MonoCloudSettings())
        client = self.client()
        self.assertFalse((await client.get("/api/status")).json()["oauth_configured"])
        response = await client.post(
            "/api/login",
            json={"email": "user@example.invalid", "password": "fake-password"},
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.requests, [])

    async def test_cross_origin_and_non_json_login_are_rejected(self):
        client = self.client()
        payload = {"email": "user@example.invalid", "password": "fake-password"}
        self.assertEqual(
            (
                await client.post(
                    "/api/login",
                    json=payload,
                    headers={"Origin": "https://other.invalid"},
                )
            ).status_code,
            403,
        )
        self.assertEqual(
            (await client.post("/api/login", data=payload)).status_code, 415
        )
        self.assertEqual(self.requests, [])

    async def test_management_password_protects_page_and_api(self):
        client = self.client(admin_password="fake-management-password")
        self.assertEqual((await client.get("/")).status_code, 401)
        self.assertEqual((await client.get("/api/status")).status_code, 401)
        self.assertEqual(
            (await client.get("/api/status", auth=("admin", "wrong"))).status_code, 401
        )
        self.assertEqual(
            (
                await client.get(
                    "/api/status", auth=("admin", "fake-management-password")
                )
            ).status_code,
            200,
        )

    async def test_unprotected_app_rejects_non_loopback_host(self):
        response = await self.client().get(
            "/api/status", headers={"Host": "other.invalid"}
        )
        self.assertEqual(response.status_code, 403)

    async def test_origin_without_host_returns_json_error(self):
        client = self.client()
        request = client.build_request(
            "POST",
            "/api/login",
            json={"email": "user@example.invalid", "password": "fake-password"},
            headers={"Origin": "http://localhost"},
        )
        del request.headers["host"]
        response = await client.send(request)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "invalid_host")
        self.assertEqual(self.requests, [])

    async def test_same_origin_accepts_explicit_default_ports(self):
        for base, host, origin in (
            ("http://localhost", "localhost:80", "http://localhost"),
            ("https://localhost", "localhost:443", "https://localhost"),
            ("http://localhost", "[::1]:80", "http://[::1]"),
        ):
            with self.subTest(base=base, host=host):
                response = await self.client(base_url=base).post(
                    "/api/login",
                    json={"email": "user@example.invalid", "password": "fake-password"},
                    headers={"Host": host, "Origin": origin},
                )
                self.assertEqual(response.status_code, 200)

    async def test_origin_still_rejects_different_schemes_ports_and_invalid_ports(self):
        client = self.client()
        for origin in (
            "https://localhost",
            "http://localhost:8081",
            "http://localhost:invalid",
        ):
            with self.subTest(origin=origin):
                response = await client.post(
                    "/api/login",
                    json={"email": "user@example.invalid", "password": "fake-password"},
                    headers={"Origin": origin},
                )
                self.assertEqual(response.status_code, 403)
        self.assertEqual(self.requests, [])

    async def test_tls_proxy_origin_requires_an_explicitly_trusted_proxy(self):
        app = create_app(
            self.config,
            admin_password="fake-management-password",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"access_token": "fake-token"})
            ),
        )
        proxy_app = ProxyHeadersMiddleware(app, trusted_hosts=["127.0.0.1"])
        for address, expected in (("127.0.0.1", 200), ("127.0.0.2", 403)):
            with self.subTest(proxy=address):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=proxy_app, client=(address, 123)),
                    base_url="http://service.example.invalid",
                ) as client:
                    response = await client.post(
                        "/api/login",
                        auth=("admin", "fake-management-password"),
                        json={
                            "email": "user@example.invalid",
                            "password": "fake-password",
                        },
                        headers={
                            "X-Forwarded-Proto": "https",
                            "Origin": "https://service.example.invalid",
                        },
                    )
                self.assertEqual(response.status_code, expected)

    async def test_rejected_requests_have_security_headers(self):
        client = self.client()
        responses = [
            await client.post(
                "/api/login", json={}, headers={"Origin": "https://other.invalid"}
            ),
            await client.post("/api/login", data={}),
            await self.client(admin_password="fake-management-password").get("/"),
        ]
        self.assertEqual([r.status_code for r in responses], [403, 415, 401])
        for response in responses:
            self.assertEqual(response.headers.get("cache-control"), "no-store")
            self.assertEqual(response.headers.get("x-content-type-options"), "nosniff")
            self.assertIn(
                "frame-ancestors 'none'",
                response.headers.get("content-security-policy", ""),
            )

    async def test_oauth_client_errors_are_configuration_failures(self):
        for status, code in (
            (400, "invalid_client"),
            (401, "invalid_client"),
            (400, "invalid_request"),
        ):
            with self.subTest(status=status, code=code):
                TokenStore(self.config.token_file).save("fake-old-token")
                response = await self.client(
                    status, {"error": code, "message": "fake-private-message"}
                ).post(
                    "/api/login",
                    json={"email": "user@example.invalid", "password": "fake-password"},
                )
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["code"], "oauth_client_rejected")
                self.assertNotIn("fake-private-message", response.text)
                self.assertEqual(
                    TokenStore(self.config.token_file).load(), "fake-old-token"
                )

    async def test_upstream_failure_is_sanitized_and_preserves_token(self):
        TokenStore(self.config.token_file).save("fake-old-token")
        response = await self.client(500, {"message": "fake-private-upstream"}).post(
            "/api/login",
            json={"email": "user@example.invalid", "password": "fake-password"},
        )
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["code"], "upstream_unavailable")
        self.assertNotIn("fake-private-upstream", response.text)
        self.assertEqual(TokenStore(self.config.token_file).load(), "fake-old-token")

    async def test_storage_failure_is_sanitized_and_preserves_token(self):
        TokenStore(self.config.token_file).save("fake-old-token")
        client = self.client()
        with patch(
            "monocloud_subscription.tokens.os.replace",
            side_effect=OSError("fake-private-storage"),
        ):
            response = await client.post(
                "/api/login",
                json={"email": "user@example.invalid", "password": "fake-password"},
            )
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["code"], "token_save_failed")
        self.assertNotIn("fake-private-storage", response.text)
        self.assertEqual(TokenStore(self.config.token_file).load(), "fake-old-token")


class SubscriptionWebTests(unittest.IsolatedAsyncioTestCase):
    setUp = LoginPageTests.setUp
    client = LoginPageTests.client

    async def details(self, client):
        response = await client.get("/api/subscription")
        self.assertEqual(response.status_code, 200)
        return response.json()

    async def test_native_download_uses_url_key_without_basic_auth(self):
        client = self.client(
            admin_password="constructed-admin", base_url="http://example.invalid"
        )
        client.auth = ("admin", "constructed-admin")
        details = await self.details(client)
        self.assertFalse(details["tailscale_enabled"])
        client.auth = None
        with patch(
            "monocloud_subscription.web.generate_subscription",
            return_value="mode: rule\nrules: [MATCH,DIRECT]\n",
        ) as generate:
            for field, filename in (
                ("url", "clash.yaml"),
                ("proxy_url", "clash-proxy.yaml"),
                ("tailscale_url", "clash-tailscale.yaml"),
            ):
                path = httpx.URL(details[field]).raw_path.decode()
                self.assertTrue(path.endswith(f"/{filename}"))
                response = await client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn("mode: rule", response.text)
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertIn("yaml", response.headers["content-type"])
                self.assertIn(filename, response.headers["content-disposition"])
                head = await client.head(path)
                self.assertEqual(head.status_code, 200)
                self.assertEqual(head.content, b"")
                wrong = f"/subscriptions/wrong/{filename}"
                self.assertEqual((await client.get(wrong)).status_code, 404)
                self.assertEqual((await client.head(wrong)).status_code, 404)
            proxy_path = httpx.URL(details["proxy_url"]).path
            tailscale_path = httpx.URL(details["tailscale_url"]).path
            legacy_path = httpx.URL(details["url"]).path
            for wrong in (
                proxy_path.replace("clash-proxy.yaml", "clash-tailscale.yaml"),
                tailscale_path.replace("clash-tailscale.yaml", "clash-proxy.yaml"),
                legacy_path.replace("clash.yaml", "clash-tailscale.yaml"),
            ):
                self.assertEqual((await client.get(wrong)).status_code, 404)
            self.assertEqual(generate.call_count, 6)
            for wrong in (
                path.replace("clash-tailscale.yaml", "surge.conf"),
                "/subscriptions",
            ):
                self.assertEqual((await client.get(wrong)).status_code, 404)
            self.assertEqual(generate.call_count, 6)
        self.assertEqual((await client.get("/api/subscription")).status_code, 401)
        self.assertEqual((await client.get("/")).status_code, 401)

    async def test_url_and_toggle_persist_and_preserve_private_tailscale_settings(self):
        from monocloud_subscription.clash import TailscaleSettings

        self.config = replace(
            self.config, tailscale=TailscaleSettings(auth_key="constructed-ts-key")
        )
        client = self.client()
        before = await self.details(client)
        response = await client.post(
            "/api/subscription",
            json={"tailscale_enabled": True},
            headers={"Origin": "http://localhost"},
        )
        self.assertEqual(response.status_code, 200)
        after = await self.details(self.client())
        self.assertTrue(after["tailscale_enabled"])
        self.assertEqual(before["url"], after["url"])
        self.assertNotIn("constructed-ts-key", str(after))
        with patch(
            "monocloud_subscription.web.generate_subscription",
            return_value="mode: rule",
        ) as generate:
            await client.get(httpx.URL(after["url"]).raw_path.decode())
            effective = generate.call_args.args[0]
            self.assertTrue(effective.tailscale.enabled)
            self.assertEqual(effective.tailscale.auth_key, "constructed-ts-key")
        await client.post("/api/subscription", json={"tailscale_enabled": False})
        self.assertFalse((await self.details(client))["tailscale_enabled"])

    async def test_settings_require_same_origin_json_and_strict_boolean(self):
        client = self.client()
        for kwargs, status in (
            (
                {
                    "json": {"tailscale_enabled": True},
                    "headers": {"Origin": "https://evil.invalid"},
                },
                403,
            ),
            (
                {
                    "content": "private-secret",
                    "headers": {"Content-Type": "text/plain"},
                },
                415,
            ),
            ({"json": {"tailscale_enabled": "private-secret"}}, 422),
            ({"json": {"tailscale_enabled": True, "auth_key": "private-secret"}}, 422),
        ):
            response = await client.post("/api/subscription", **kwargs)
            self.assertEqual(response.status_code, status)
            self.assertNotIn("private-secret", response.text)
        self.assertFalse((await self.details(client))["tailscale_enabled"])

    async def test_public_base_url_and_private_key_override(self):
        from monocloud_subscription.config import ServerSettings

        self.config = replace(
            self.config,
            server=ServerSettings(
                public_url="https://subscriptions.example.invalid/mono"
            ),
            subscription_key="constructed-key-01234567890123456789",
        )
        details = await self.details(self.client())
        self.assertEqual(
            details["url"],
            "https://subscriptions.example.invalid/mono/subscriptions/constructed-key-01234567890123456789/clash.yaml",
        )
        keys = {httpx.URL(details["url"]).path.split("/")[-2]}
        for field, filename in (
            ("proxy_url", "clash-proxy.yaml"),
            ("tailscale_url", "clash-tailscale.yaml"),
        ):
            self.assertTrue(
                details[field].startswith(
                    "https://subscriptions.example.invalid/mono/subscriptions/"
                )
            )
            self.assertTrue(details[field].endswith(f"/{filename}"))
            keys.add(httpx.URL(details[field]).path.split("/")[-2])
        self.assertEqual(len(keys), 3)

    async def test_generation_failures_do_not_echo_secrets(self):
        from monocloud_subscription.monocloud import AuthenticationError

        client = self.client()
        path = httpx.URL((await self.details(client))["url"]).raw_path.decode()
        for exception, status, code in (
            (AuthenticationError("private-secret"), 401, "login_required"),
            (ValueError("private-secret"), 502, "generation_failed"),
        ):
            with patch(
                "monocloud_subscription.web.generate_subscription",
                side_effect=exception,
            ):
                response = await client.get(path)
            self.assertEqual(response.status_code, status)
            self.assertEqual(response.json()["code"], code)
            self.assertNotIn("private-secret", response.text)
            self.assertEqual(response.headers["cache-control"], "no-store")

    async def test_state_write_failure_preserves_toggle_and_link(self):
        client = self.client()
        before = await self.details(client)
        with patch(
            "monocloud_subscription.subscription_state.os.replace",
            side_effect=OSError("private-secret"),
        ):
            response = await client.post(
                "/api/subscription", json={"tailscale_enabled": True}
            )
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("private-secret", response.text)
        self.assertEqual(await self.details(client), before)

    async def test_both_subscriptions_download_without_saving_a_choice(self):
        import hashlib
        import json

        import yaml
        from test_clash import TEMPLATE

        root = self.config.data_dir.parent / "snapshot"
        root.mkdir()
        (root / "Clash_ss").write_bytes(TEMPLATE)
        (root / "update.json").write_text(
            json.dumps(
                {
                    "templates": [
                        {
                            "name": "Clash_ss",
                            "size": len(TEMPLATE),
                            "sha256": hashlib.sha256(TEMPLATE).hexdigest(),
                        }
                    ]
                }
            )
        )
        self.config = replace(self.config, template_dir=root)
        TokenStore(self.config.token_file).save("constructed-token")

        def upstream(request):
            self.assertEqual(
                request.headers["Authorization"], "Bearer constructed-token"
            )
            if request.url.path == "/api/service":
                return httpx.Response(
                    200,
                    json=[
                        {"id": 1, "plan": {"name": "Example", "type": "shadowsocks"}}
                    ],
                )
            return httpx.Response(
                200,
                json=[
                    {
                        "hostname": "node.example.invalid",
                        "port": 443 if name == "One" else 8443,
                        "encryption": "aes-128-gcm",
                        "password": "constructed-node-password",
                        "alias": name,
                    }
                    for name in ("One", "Two")
                ],
            )

        app = create_app(self.config, transport=httpx.MockTransport(upstream))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        ) as client:
            details = await self.details(client)
            self.assertFalse(details["tailscale_choice_saved"])
            response = await client.get(details["proxy_url"])
            self.assertEqual(response.status_code, 200)
            plain = yaml.safe_load(response.text)
            self.assertEqual(len(plain["proxies"]), 2)
            self.assertEqual(plain["proxies"][0]["server"], "node.example.invalid")
            self.assertNotIn("tailscale", response.text.lower())
            response = await client.get(details["tailscale_url"])
            self.assertEqual(response.status_code, 200)
            enabled = yaml.safe_load(response.text)
            self.assertEqual(enabled["proxies"][-1]["type"], "tailscale")
            self.assertEqual(enabled["proxies"][:-1], plain["proxies"])
            self.assertEqual(enabled["rules"][-len(plain["rules"]) :], plain["rules"])
            for legacy_enabled, legacy in ((True, enabled), (False, plain)):
                await client.post(
                    "/api/subscription", json={"tailscale_enabled": legacy_enabled}
                )
                self.assertEqual(
                    yaml.safe_load((await client.get(details["url"])).text), legacy
                )
                for field, expected in (
                    ("proxy_url", plain),
                    ("tailscale_url", enabled),
                ):
                    self.assertEqual(
                        (await self.details(client))[field], details[field]
                    )
                    self.assertEqual(
                        yaml.safe_load((await client.get(details[field])).text),
                        expected,
                    )


class VerifiedAccountTests(unittest.IsolatedAsyncioTestCase):
    setUp = LoginPageTests.setUp
    client = LoginPageTests.client

    async def test_refresh_time_survives_reload_restart_and_clears_on_new_login(self):
        TokenStore(self.config.token_file).save("constructed-token")
        client = self.client(payload=[])
        timestamp = (await client.post("/api/refresh", json={})).json()["refreshed_at"]
        self.requests.clear()
        self.assertEqual(
            (await client.get("/api/status")).json().get("refreshed_at"), timestamp
        )
        restarted = self.client(payload={"access_token": "new-account-token"})
        self.assertEqual(
            (await restarted.get("/api/status")).json().get("refreshed_at"), timestamp
        )
        self.assertEqual(self.requests, [])
        response = await restarted.post(
            "/api/login",
            json={"email": "new@example.invalid", "password": "synthetic-password"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("refreshed_at", (await restarted.get("/api/status")).json())

    async def test_local_page_is_network_free_until_manual_catalog_refresh(self):
        from monocloud_subscription.tokens import Session

        self.config = replace(
            self.config, monocloud=replace(self.config.monocloud, api_version="v2")
        )
        store = TokenStore(self.config.token_file)
        store.save_session(Session("old-token", "private-refresh-token", 1))

        def upstream(request):
            path = request.url.path
            self.requests.append((request.method, path))
            if path == "/oauth/token":
                return httpx.Response(
                    200, json={"access_token": "new-token", "expires_in": 3600}
                )
            self.assertEqual(request.headers["Authorization"], "Bearer new-token")
            if path == "/api/shadowsocks/1":
                return httpx.Response(200, json=[])
            if path == "/api/v2/services":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {"id": 1, "connectable": True, "plan": {"name": "Example"}}
                        ]
                    },
                )
            self.assertEqual(path, "/api/v2/servers")
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "service_id": 1,
                            "servers": [
                                {
                                    "protocol": "shadowsocks",
                                    "host": "node.example.invalid",
                                    "port": 443,
                                    "params": {"method": "aes-128-gcm"},
                                    "auth": {"password": "private-node-password"},
                                },
                                {"protocol": "monolite"},
                                {
                                    "protocol": "shadowsocks",
                                    "params": {"method": ""},
                                    "auth": {"password": "private-invalid-password"},
                                },
                            ],
                        }
                    ]
                },
            )

        app = create_app(self.config, transport=httpx.MockTransport(upstream))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        ) as client:
            self.assertIn("刷新账户与节点", (await client.get("/")).text)
            self.assertTrue((await client.get("/api/status")).json()["token_saved"])
            links = (await client.get("/api/subscription")).json()
            self.assertIn("proxy_url", links)
            self.assertIn("tailscale_url", links)
            blocked = await client.post(
                "/api/refresh", json={}, headers={"Origin": "https://untrusted.invalid"}
            )
            self.assertEqual(blocked.status_code, 403)
            self.assertEqual(self.requests, [])

            before = datetime.now(UTC)
            response = await client.post("/api/refresh", json={})
            self.assertEqual(response.status_code, 200)
            result = response.json()
            self.assertEqual(result["account_state"], "connected")
            self.assertEqual(result["plan_names"], ["Example"])
            self.assertEqual(result["node_count"], 1)
            self.assertGreaterEqual(
                datetime.fromisoformat(result["refreshed_at"]), before
            )
            self.assertNotIn("private-", response.text)
            self.assertNotIn("node.example.invalid", response.text)
            self.assertEqual(
                self.requests,
                [
                    ("POST", "/oauth/token"),
                    ("GET", "/api/v2/services"),
                    ("GET", "/api/v2/servers"),
                    ("GET", "/api/shadowsocks/1"),
                ],
            )
            self.assertEqual(store.load(), "new-token")

    async def test_manual_refresh_reports_signed_out_expiry_and_unavailability(self):
        response = await self.client().post("/api/refresh", json={})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["account_state"], "signed_out")
        self.assertEqual(self.requests, [])

        TokenStore(self.config.token_file).save("constructed-token")
        for upstream_status, state in (
            (401, "expired"),
            (403, "unavailable"),
            (503, "unavailable"),
        ):
            with self.subTest(upstream_status=upstream_status):
                TokenStore(self.config.token_file).save("constructed-token")
                response = await self.client(
                    status=upstream_status,
                    payload={"message": "private-upstream-error"},
                ).post("/api/refresh", json={})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["account_state"], state)
                self.assertNotIn("refreshed_at", response.json())
                self.assertNotIn("private-upstream-error", response.text)

    async def test_page_embeds_clash_mi_guide_with_optional_overlay(self):
        page = await self.client().get("/")
        self.assertIn('id="guide-clash-mi"', page.text)
        self.assertIn('id="guide-clash-mi-tailscale"', page.text)
        self.assertIn("可选：增加 Tailscale 能力", page.text)
        # Clash Mi never opens the authorization page itself; logs are the path.
        self.assertIn("在“核心设置 → 日志等级”选择 info", page.text)
        for assumption in ("若未自动出现授权页", "手机", "Safari"):
            self.assertNotIn(assumption, page.text)
        self.assertNotIn("<!-- CLIENT_GUIDES -->", page.text)
        self.assertNotIn('id="guide-surge"', page.text)
        self.assertNotIn('id="guide-sing-box"', page.text)

    async def test_page_presents_both_downloads_without_a_choice_step(self):
        page = (await self.client().get("/")).text
        self.assertIn("<h1>设置你的代理订阅</h1>", page)
        for step in ("step-account", "step-link", "step-client"):
            self.assertIn(f'id="{step}"', page)
        self.assertNotIn('id="step-content"', page)
        self.assertNotIn('id="content-save"', page)
        for mode, label in (("proxy", "仅代理"), ("tailscale", "代理 + Tailscale")):
            self.assertIn(f'data-subscription="{mode}"', page)
            self.assertIn(label, page)
        self.assertIn("Surge、sing-box 格式尚未支持", page)
        self.assertNotIn("admin</", page)
        # Client names belong only to the mihomo link row and the client guide.
        link_row = page.index('<div class="format-head">')
        shared = (
            page[: page.index('id="step-link"')]
            + page[page.index('id="step-client"') : page.index('id="guide-clash-mi"')]
        )
        for name in ("mihomo", "Clash", "手机", "Safari"):
            self.assertNotIn(name, shared)
        self.assertIn("mihomo", page[link_row : page.index('id="guide-clash-mi"')])

    async def test_signed_out_verified_status_does_not_contact_upstream(self):
        result = await self.client().get("/api/status?verify=true")
        self.assertEqual(result.json()["account_state"], "signed_out")
        self.assertEqual(result.json()["plan_count"], 0)
        self.assertEqual(result.json()["plan_names"], [])
        self.assertEqual(self.requests, [])

    async def test_choice_saved_flag_tracks_first_save(self):
        client = self.client()
        self.assertFalse(
            (await client.get("/api/subscription")).json()["tailscale_choice_saved"]
        )
        saved = await client.post(
            "/api/subscription", json={"tailscale_enabled": False}
        )
        self.assertTrue(saved.json()["tailscale_choice_saved"])
        self.assertTrue(
            (await client.get("/api/subscription")).json()["tailscale_choice_saved"]
        )

    async def test_verified_saved_session_reports_plan_names_without_token(self):
        TokenStore(self.config.token_file).save("constructed-token")
        result = await self.client(
            payload=[
                {"id": 1, "plan": {"name": "private-plan-name", "type": "shadowsocks"}},
                {"id": 2, "plan": {"name": "Other", "type": "shadowsocks"}},
            ]
        ).get("/api/status?verify=true")
        self.assertEqual(result.json()["account_state"], "connected")
        self.assertEqual(result.json()["plan_count"], 2)
        self.assertEqual(result.json()["plan_names"], ["private-plan-name", "Other"])
        self.assertNotIn("constructed-token", result.text)
        self.assertEqual(self.requests[0].url.path, "/api/service")

    async def test_auth_rejection_persists_relogin_without_rejected_token(self):
        TokenStore(self.config.token_file).save("constructed-token")
        result = await self.client(status=401).get("/api/status?verify=true")
        self.assertEqual(result.json()["account_state"], "expired")
        self.assertFalse(result.json()["token_saved"])
        with self.assertRaises(ValueError):
            TokenStore(self.config.token_file).load()

    async def test_upstream_outage_is_not_reported_as_expired_credentials(self):
        TokenStore(self.config.token_file).save("constructed-token")
        result = await self.client(status=503).get("/api/status?verify=true")
        self.assertEqual(result.json()["account_state"], "unavailable")
        self.assertTrue(result.json()["token_saved"])
