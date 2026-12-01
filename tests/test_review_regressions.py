"""Synthetic regressions independently reproduced during the Gravity review."""

import asyncio
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from monocloud_subscription.config import Config
from monocloud_subscription.monocloud import MonoCloudClient, MonoCloudSettings
from monocloud_subscription.tokens import TokenStore
from monocloud_subscription.web import create_app

SERVER = {
    "protocol": "shadowsocks",
    "alias": "New",
    "host": "node.invalid",
    "port": 443,
    "params": {"method": "aes-128-gcm"},
    "auth": {"password": "synthetic-password"},
}
LEGACY = {
    "alias": "Old",
    "hostname": "node.invalid",
    "port": 443,
    "encryption": "aes-128-gcm",
    "password": "synthetic-password",
}


class CatalogRegressions(unittest.TestCase):
    def test_v2_service_id_is_canonical_for_the_legacy_supplement(self):
        def handler(request):
            if request.url.path == "/api/v2/servers":
                return httpx.Response(
                    200, json={"data": [{"service_id": 1, "servers": [SERVER]}]}
                )
            self.assertEqual(request.url.path, "/api/shadowsocks/1")
            return httpx.Response(200, json=[LEGACY])

        with httpx.Client(transport=httpx.MockTransport(handler)) as http:
            api = MonoCloudClient(MonoCloudSettings(), http)
            nodes = api.fetch_all_nodes("synthetic-token", ["001"])
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0].service_id, "1")

    def catalog(self, v2, legacy, mode="v2"):
        def handler(request):
            if request.url.path == "/api/v2/servers":
                return httpx.Response(
                    200, json={"data": [{"service_id": 1, "servers": v2}]}
                )
            return httpx.Response(200, json=legacy)

        with httpx.Client(transport=httpx.MockTransport(handler)) as http:
            api = MonoCloudClient(MonoCloudSettings(api_version=mode), http)
            nodes = api.fetch_all_nodes("synthetic-token", ["1"])
        return api, nodes

    def test_v2_duplicates_match_details_and_counts(self):
        api, nodes = self.catalog(
            [SERVER, {**SERVER, "alias": "Renamed duplicate"}], []
        )
        self.assertEqual(len(nodes), 1)
        self.assertEqual(len(api.node_details), 1)
        self.assertEqual(api.node_counts["total_node_count"], 1)
        self.assertEqual(api.node_details[0].name, "New")

    def test_invalid_renamed_records_merge_by_connection_not_name(self):
        for udp_port in (None, 0, 443):
            with self.subTest(udp_port=udp_port):
                api, nodes = self.catalog(
                    [{**SERVER, "params": {"method": ""}, "udp_port": udp_port}],
                    [{**LEGACY, "encryption": ""}],
                )
                self.assertEqual(nodes, [])
                self.assertEqual(len(api.node_details), 1)
                self.assertEqual(api.node_details[0].source, "v2")
                self.assertEqual(api.node_counts["skipped_ss_node_count"], 1)

    def test_distinct_invalid_connections_with_same_alias_remain_visible(self):
        api, _ = self.catalog(
            [{**SERVER, "params": {"method": ""}}],
            [{**LEGACY, "alias": "New", "hostname": "other.invalid", "encryption": ""}],
        )
        self.assertEqual(len(api.node_details), 2)

    def test_equivalent_ipv6_is_one_connection(self):
        api, nodes = self.catalog(
            [{**SERVER, "host": "2001:0db8::1"}],
            [{**LEGACY, "hostname": "2001:db8::1"}],
        )
        self.assertEqual(len(nodes), 1)
        self.assertEqual(len(api.node_details), 1)

    def test_explicit_legacy_isolates_bad_records_and_retains_details(self):
        api, nodes = self.catalog(
            [], [LEGACY, {**LEGACY, "alias": "Broken", "encryption": ""}], "legacy"
        )
        self.assertEqual(len(nodes), 1)
        self.assertEqual(len(api.node_details), 2)
        self.assertTrue(all(d.source == "legacy" for d in api.node_details))
        self.assertEqual(api.node_counts["skipped_ss_node_count"], 1)


class AccountRegressions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = Config(
            self.root,
            self.root / "token.json",
            monocloud=MonoCloudSettings(
                client_id="synthetic", client_secret="synthetic"
            ),
        )
        self.store = TokenStore(self.config.token_file)
        # Previous releases wrote refresh time to a separate file.
        self.config.token_file.write_text(json.dumps({"access_token": "old-token"}))

    def client(self, response):
        app = create_app(self.config, transport=httpx.MockTransport(lambda r: response))
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        )
        self.addAsyncCleanup(client.aclose)
        return client

    async def test_revoked_legacy_session_does_not_restore_stale_time_on_reload(self):
        timestamp = "2026-01-01T00:00:00+00:00"
        (self.root / "account-refresh.json").write_text(
            json.dumps({"refreshed_at": timestamp})
        )
        from dataclasses import replace

        self.config = replace(
            self.config, monocloud=replace(self.config.monocloud, api_version="legacy")
        )
        client = self.client(
            httpx.Response(401, json={"error": "signed_out_from_device"})
        )
        response = await client.post("/api/refresh", json={})
        self.assertFalse(response.json()["token_saved"])
        self.assertNotIn("refreshed_at", response.json())
        reloaded = (await client.get("/api/status")).json()
        self.assertFalse(reloaded["token_saved"])
        self.assertNotIn("refreshed_at", reloaded)

    async def test_local_status_does_not_wait_for_catalog_lock(self):
        client = self.client(httpx.Response(503))
        held, release = threading.Event(), threading.Event()

        def hold():
            with self.store.locked():
                held.set()
                release.wait(5)

        thread = threading.Thread(target=hold)
        thread.start()
        try:
            self.assertTrue(held.wait(1))
            response = await asyncio.wait_for(client.get("/api/status"), timeout=1)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["token_saved"])
        finally:
            release.set()
            thread.join(2)

    async def test_new_login_is_not_failed_by_obsolete_metadata_directory(self):
        (self.root / "account-refresh.json").mkdir()
        client = self.client(httpx.Response(200, json={"access_token": "new-token"}))
        response = await client.post(
            "/api/login",
            json={"email": "test@example.invalid", "password": "synthetic"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.store.load(), "new-token")
        self.assertNotIn("refreshed_at", (await client.get("/api/status")).json())

    async def test_failed_login_write_preserves_old_account_and_refresh_time(self):
        timestamp = "2026-01-01T00:00:00+00:00"
        (self.root / "account-refresh.json").write_text(
            json.dumps({"refreshed_at": timestamp})
        )
        client = self.client(httpx.Response(200, json={"access_token": "new-token"}))
        with patch(
            "monocloud_subscription.tokens.os.replace", side_effect=OSError("synthetic")
        ):
            response = await client.post(
                "/api/login",
                json={"email": "test@example.invalid", "password": "synthetic"},
            )
        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.store.load(), "old-token")
        self.assertEqual(
            (await client.get("/api/status")).json().get("refreshed_at"), timestamp
        )

    async def test_failed_refresh_keeps_previous_success_and_signed_out_hides_time(
        self,
    ):
        timestamp = "2026-01-01T00:00:00+00:00"
        (self.root / "account-refresh.json").write_text(
            json.dumps({"refreshed_at": timestamp})
        )
        client = self.client(httpx.Response(503, json={}))
        response = await client.post("/api/refresh", json={})
        self.assertEqual(response.json().get("refreshed_at"), timestamp)
        self.assertEqual(
            (await client.get("/api/status")).json().get("refreshed_at"), timestamp
        )
        self.store.invalidate()
        self.assertNotIn("refreshed_at", (await client.get("/api/status")).json())
        self.assertNotIn(
            "refreshed_at", (await client.post("/api/refresh", json={})).json()
        )
