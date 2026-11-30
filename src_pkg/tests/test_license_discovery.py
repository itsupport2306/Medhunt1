import json
import os
import sys

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sourcing import config, license_discovery, nexus_sync, store


def test_npi_middle_name_uses_matching_city_and_specialty():
    page = license_discovery._page(
        "<title>Dr. Michael Singleton, MD - New York, NY | Anesthesiology</title>"
        "<li>NY State Medical License Active through 2028</li>"
    )
    candidate = {
        "name": "Michael Newman Singleton", "location": "New York, NY",
        "source": "npino", "source_id": "1003159666",
        "notes": "Headline: Anesthesiology\nNPI: 1003159666",
    }
    assert license_discovery._profile_matches(page, candidate)
    assert license_discovery._states(page) == ["NY"]
    assert not license_discovery._profile_matches(page, {**candidate, "location": "Richmond, VA"})


def test_discovered_state_reaches_nexus_identity():
    identity = nexus_sync._trusted_identity({
        "candidate": {
            "name": "Deepa Asokan", "location": "Newark, NJ",
            "source": "npino", "contacts_trusted": True,
            "emails": ["deepa@example.com"], "phones": [],
        },
        "license_discovery": {"source": "doximity", "states": ["NJ"]},
    })
    assert identity["current_license_states"] == ["NJ"]


def test_same_delivery_lease_allows_creation_then_state_update(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", "")
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "medhunt.sqlite"))
    with store._conn() as connection:
        connection.execute(
            """INSERT INTO nexus_deliveries
               (candidate_id,resume_id,identity_key,status,lease_until,created,updated)
               VALUES (1,1,'person-1','processing',123,1,1)"""
        )
    assert store.save_nexus_license_discovery(
        1, {"sources": [{"source": "doximity", "status": "verified"}]},
        expected_lease_until=123,
    )
    assert store.mark_nexus_delivery_writing(1, expected_lease_until=123, operation="candidate_creation")
    assert store.mark_nexus_delivery_writing(1, expected_lease_until=123, operation="preferred_state_update")
    assert not store.mark_nexus_delivery_writing(1, expected_lease_until=124, operation="resume_upload")


def test_existing_nexus_candidate_merges_discovered_state():
    saved = {"preferredStateIds": [11]}

    def respond(request):
        if request.url.path.endswith("/master/states"):
            return httpx.Response(200, json={"data": [
                {"stateId": 42, "code": "NJ", "name": "New Jersey"},
            ]})
        if request.url.path.endswith("/candidates/712"):
            if request.method == "PATCH":
                saved.update(json.loads(request.content))
            return httpx.Response(200, json=saved)
        raise AssertionError(request.url)

    settings = nexus_sync.NexusSettings(
        enabled=True, base_url="https://nexus.invalid", auth_method="static",
        static_token="test-token",
    )
    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        client = nexus_sync.NexusClient(settings, http_client=http)
        changed = nexus_sync._update_preferred_license_states(
            client, "712", {"current_license_states": ["NJ"]},
        )
    assert changed is True
    assert saved["preferredStateIds"] == [11, 42]
