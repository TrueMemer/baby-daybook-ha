"""Exercise config entry orchestration with Home Assistant and a Firebase fixture."""

from datetime import timedelta
from urllib.parse import urlencode

import pytest
from aiohttp import web
from homeassistant import data_entry_flow
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import service as service_helper
from homeassistant.helpers.data_entry_flow import FlowManagerIndexView
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
)

from custom_components.baby_daybook import api, auth, diagnostics
from custom_components.baby_daybook.const import DOMAIN
from custom_components.baby_daybook.coordinator import millis


def doc(path, **values):
    return {
        "name": f"{api.PROJECT_DOCUMENTS}/{path}",
        "fields": {key: api.encode(value) for key, value in values.items()},
        "updateTime": "2026-11-27T10:00:00Z",
    }


@pytest.fixture(autouse=True)
def custom_integrations(enable_custom_integrations):
    """Enable integrations in the repository's custom_components directory."""


@pytest.fixture
async def firebase(aiohttp_server, monkeypatch, socket_enabled):
    """Emulate Firebase wire records, pagination, writes, and grant rotation."""
    start = millis(dt_util.utcnow() - timedelta(minutes=10))
    base = "babyData/babyUid_baby1"
    shared = "babyData/babyUid_baby2"
    paths = {
        "userData/user1/createdBabies/baby1": doc(
            "userData/user1/createdBabies/baby1", babyUid="baby1"
        ),
        "userData/user1/acceptedInvites/baby2": doc(
            "userData/user1/acceptedInvites/baby2", babyUid="baby2"
        ),
        base: doc(base, name="A Child"),
        shared: doc(shared, name="Shared"),
        f"{base}/growth/growth1": doc(
            f"{base}/growth/growth1", dateMillis=start, weight=8.4, height=68
        ),
        f"{base}/dailyActions/bottle1": doc(
            f"{base}/dailyActions/bottle1",
            type="bottle",
            startMillis=start,
            volume=120,
            inProgress=0,
            endMillis=0,
        ),
        f"{base}/dailyActions/diaper1": doc(
            f"{base}/dailyActions/diaper1",
            type="diaper_change",
            startMillis=start,
            pee=True,
            inProgress=False,
        ),
        f"{base}/dailyActions/obsolete": doc(
            f"{base}/dailyActions/obsolete",
            type="bottle",
            startMillis=start,
            volume=250,
            deleted=1,
        ),
        f"{base}/groups/formula": doc(
            f"{base}/groups/formula", daType="bottle", title="Formula"
        ),
    }
    for kind in ("diaper_change", "bottle", "sleeping", "breastfeeding", "custom"):
        paths[f"{base}/daTypes/{kind}"] = doc(
            f"{base}/daTypes/{kind}",
            title=kind,
            hasDuration=int(kind in ("sleeping", "breastfeeding")),
        )
    writes = []
    changes = {base: {}, shared: {}}
    grants = []
    exchanges = []
    pages = []
    switch_account = [False]
    invalid_refresh = [False]
    reject_commit = [False]

    def error(status, message):
        return web.json_response({"error": {"message": message}}, status=status)

    async def identity(request):
        operation = request.match_info["operation"]
        data = await request.json()
        if operation == "createAuthUri":
            assert data["providerId"] == "google.com"
            assert data["continueUri"] == auth.GOOGLE_CALLBACK
            return web.json_response(
                {
                    "authUri": "https://accounts.google.com/o/oauth2/auth?"
                    + urlencode(
                        {
                            "redirect_uri": auth.GOOGLE_CALLBACK,
                            "state": "fixture-state",
                            "response_type": "code",
                        }
                    ),
                    "sessionId": "fixture-session",
                }
            )
        if operation == "signInWithIdp":
            assert data["autoCreate"] is False
            assert data["sessionId"] == "fixture-session"
            exchanges.append(data)
        else:
            assert operation == "signInWithPassword"
            assert (
                data["email"] == "test@example.com"
                and data["password"] == "fixture-password"
            )
        return web.json_response(
            {
                "localId": "wrong-user" if switch_account[0] else "user1",
                "idToken": "access1",
                "refreshToken": "refresh-original",
                "expiresIn": "3600",
            }
        )

    async def refresh(request):
        data = await request.post()
        assert data["grant_type"] == "refresh_token"
        grants.append(data["refresh_token"])
        if invalid_refresh[0]:
            return error(400, "TOKEN_EXPIRED")
        return web.json_response(
            {
                "user_id": "user1",
                "id_token": "access1",
                "refresh_token": "refresh-rotated",
                "expires_in": "3600",
            }
        )

    async def firestore(request):
        assert request.headers["Authorization"] == "Bearer access1"
        path = request.match_info["path"].removeprefix("/")
        if request.method == "POST" and path.endswith(":runQuery"):
            profile = path.removesuffix(":runQuery")
            body = await request.json()
            query = body["structuredQuery"]
            assert query["from"] == [{"collectionId": "dailyActions"}]
            assert query["where"]["fieldFilter"]["field"]["fieldPath"] == "svt"
            return web.json_response(
                [{"document": record} for record in changes[profile].values()]
            )
        if request.method == "POST" and path == ":commit":
            body = await request.json()
            [write] = body["writes"]
            assert write["updateTransforms"] == [
                {"fieldPath": "svt", "setToServerValue": "REQUEST_TIME"}
            ]
            writes.append(write)
            uid = write["update"]["name"].split("/documents/", 1)[1]
            if precondition := write["currentDocument"].get("updateTime"):
                assert paths[uid]["updateTime"] == precondition
                if reject_commit[0]:
                    return error(400, "FAILED_PRECONDITION")
                fields = paths[uid]["fields"].copy()
                for field in write["updateMask"]["fieldPaths"]:
                    fields.pop(field, None)
                fields.update(write["update"]["fields"])
            else:
                assert write["currentDocument"] == {"exists": False}
                assert uid not in paths
                fields = write["update"]["fields"]
            paths[uid] = {
                "name": write["update"]["name"],
                "fields": fields,
                "updateTime": "2026-11-27T10:00:01Z",
            }
            changes[uid.split("/dailyActions/")[0]][uid] = paths[uid]
            return web.json_response({"writeResults": [{}]})

        if "pageSize" in request.query:
            docs = [
                record for key, record in paths.items() if key.rsplit("/", 1)[0] == path
            ]
            if path.endswith("/dailyActions") and len(docs) > 1:
                pages.append(request.query.get("pageToken"))
                if not request.query.get("pageToken"):
                    return web.json_response(
                        {"documents": docs[:1], "nextPageToken": "second"}
                    )
                assert request.query["pageToken"] == "second"
                docs = docs[1:]
            return web.json_response({"documents": docs})
        return (
            web.json_response(paths[path]) if path in paths else error(404, "NOT_FOUND")
        )

    app = web.Application()
    app.router.add_post("/identity/accounts:{operation}", identity)
    app.router.add_post("/token", refresh)
    app.router.add_route("*", "/documents{path:.*}", firestore)
    server = await aiohttp_server(app)
    root = str(server.make_url("/")).rstrip("/")
    monkeypatch.setattr(auth, "IDENTITY_URL", f"{root}/identity")
    monkeypatch.setattr(auth, "TOKEN_URL", f"{root}/token")
    monkeypatch.setattr(api, "DOCUMENTS", f"{root}/documents")
    return {
        "paths": paths,
        "base": base,
        "shared": shared,
        "start": start,
        "writes": writes,
        "changes": changes,
        "grants": grants,
        "exchanges": exchanges,
        "pages": pages,
        "switch_account": switch_account,
        "invalid_refresh": invalid_refresh,
        "reject_commit": reject_commit,
    }


async def setup(hass, user_id="user1", refresh_token="refresh-original"):
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=user_id, data={"refresh_token": refresh_token}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def entity_for(hass, entry, key, domain="sensor", device_name="a_child"):
    registry = er.async_get(hass)
    candidates = [
        row
        for row in er.async_entries_for_config_entry(registry, entry.entry_id)
        if row.domain == domain
        and row.unique_id.endswith(f":{key}")
        and row.entity_id.startswith(f"{domain}.{device_name}")
    ]
    assert len(candidates) == 1, [(row.entity_id, row.unique_id) for row in candidates]
    return candidates[0]


async def action(hass, name, **data):
    return await hass.services.async_call(
        DOMAIN, name, data, blocking=True, return_response=True
    )


async def test_google_setup_paginates_and_filters(hass, firebase):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] == data_entry_flow.FlowResultType.MENU
    assert result["menu_options"][0] == "google"
    flow = result["flow_id"]
    result = await hass.config_entries.flow.async_configure(
        flow, {"next_step_id": "google"}
    )
    assert result["type"] == data_entry_flow.FlowResultType.FORM
    form = FlowManagerIndexView(hass.config_entries.flow)._prepare_result_json(result)
    [field] = form["data_schema"]
    assert field["selector"]["text"]["type"] == "password"
    assert result["description_placeholders"]["url"].startswith(
        "https://accounts.google.com/"
    )
    result = await hass.config_entries.flow.async_configure(
        flow, {"callback_url": auth.GOOGLE_CALLBACK + "?code=abc&state=wrong"}
    )
    assert result["errors"] == {"base": "invalid_callback"}
    assert not firebase["exchanges"]
    result = await hass.config_entries.flow.async_configure(
        flow, {"callback_url": auth.GOOGLE_CALLBACK + "?code=abc&state=fixture-state"}
    )
    assert result["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.state is ConfigEntryState.LOADED
    assert dict(entry.data) == {"refresh_token": "refresh-rotated"}
    assert firebase["grants"] == ["refresh-original"]
    assert firebase["pages"] == [None, "second"]
    assert len(entry.runtime_data.data) == 2
    assert (
        hass.states.get(entity_for(hass, entry, "last_bottle_volume").entity_id).state
        == "120"
    )
    assert hass.states.get(entity_for(hass, entry, "weight").entity_id).state == "8.4"
    debug = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    assert debug["profiles"] == 2
    assert "refresh-rotated" not in str(debug) and "user1" not in str(debug)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_services_and_entity_writes(hass, firebase):
    entry = await setup(hass)
    anchor = entity_for(hass, entry, "last_activity")
    baby = anchor.device_id
    descriptions = await service_helper.async_get_all_descriptions(hass)
    assert descriptions[DOMAIN]["log_bottle"]["fields"]["baby"]["selector"]["device"]
    assert descriptions[DOMAIN]["log_bottle"]["fields"]["volume_ml"]["required"]
    catalog = await action(hass, "get_activity_types", baby=baby)
    assert any(row["id"] == "custom" for row in catalog["activity_types"])
    custom = await action(
        hass, "log_activity", baby=baby, activity_type="custom", notes="Fixture"
    )
    assert custom["activity_id"]
    assert firebase["writes"][-1]["update"]["fields"]["type"] == {
        "stringValue": "custom"
    }
    bottle = await action(
        hass, "log_bottle", baby=baby, volume_ml=105.5, group_id="formula"
    )
    assert bottle["activity_id"]
    assert firebase["writes"][-1]["update"]["fields"]["volume"] == {
        "doubleValue": 105.5
    }
    assert (
        hass.states.get(entity_for(hass, entry, "last_bottle_volume").entity_id).state
        == "105.5"
    )
    diaper = entity_for(hass, entry, "diaper_wet_and_dirty", "button")
    await hass.services.async_call(
        "button", "press", {"entity_id": diaper.entity_id}, blocking=True
    )
    fields = firebase["writes"][-1]["update"]["fields"]
    assert fields["pee"] == fields["poo"] == {"integerValue": "1"}

    sleep = entity_for(hass, entry, "sleeping", "switch")
    assert hass.states.get(sleep.entity_id).state == STATE_OFF
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": sleep.entity_id}, blocking=True
    )
    assert hass.states.get(sleep.entity_id).state == STATE_ON
    await action(hass, "timer", baby=baby, operation="pause")
    assert hass.states.get(sleep.entity_id).attributes["timer_state"] == "paused"
    await action(hass, "timer", baby=baby, operation="resume")
    assert hass.states.get(sleep.entity_id).attributes["timer_state"] == "running"
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": sleep.entity_id}, blocking=True
    )
    assert hass.states.get(sleep.entity_id).state == STATE_OFF

    timer = await action(
        hass,
        "timer",
        baby=baby,
        activity_type="breastfeeding",
        operation="start",
        side="right",
    )
    assert (
        await action(
            hass, "timer", baby=baby, activity_type="breastfeeding", operation="start"
        )
    ) == timer
    assert firebase["writes"][-1]["update"]["fields"]["side"] == {
        "stringValue": "right"
    }
    await action(
        hass,
        "timer",
        baby=baby,
        activity_type="breastfeeding",
        operation="switch_side",
        side="left",
    )
    await action(
        hass, "timer", baby=baby, activity_type="breastfeeding", operation="stop"
    )
    assert "leftDuration" in firebase["writes"][-1]["update"]["fields"]
    assert "rightDuration" in firebase["writes"][-1]["update"]["fields"]


async def test_changes_and_revoked_shared_profile(hass, firebase):
    entry = await setup(hass)
    paths = firebase["paths"]
    base = firebase["base"]
    bottle1 = f"{base}/dailyActions/bottle1"
    firebase["changes"][base][bottle1] = doc(
        bottle1, type="bottle", startMillis=firebase["start"], deleted=True
    )
    member = "userData/user1/acceptedInvites/baby2"
    del paths[member]
    await entry.runtime_data.async_refresh()
    bottle = entity_for(hass, entry, "last_bottle_volume")
    assert hass.states.get(bottle.entity_id).state == "unknown"
    shared = entity_for(hass, entry, "last_activity", device_name="shared")
    assert hass.states.get(shared.entity_id).state == STATE_UNAVAILABLE


async def test_reauth_rejects_other_account(hass, firebase):
    entry = await setup(hass)
    entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    flow_id = flow["flow_id"]
    firebase["switch_account"][0] = True
    await hass.config_entries.flow.async_configure(flow_id, {"next_step_id": "email"})
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"email": "test@example.com", "password": "fixture-password"}
    )
    assert result["type"] == data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert entry.unique_id == "user1"
    assert dict(entry.data) == {"refresh_token": "refresh-rotated"}


async def test_options_reload_and_expired_session_offer_reauth(hass, firebase):
    entry = await setup(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == data_entry_flow.FlowResultType.FORM
    assert result["step_id"] == "init"
    form = FlowManagerIndexView(hass.config_entries.options)._prepare_result_json(
        result
    )
    [interval, side] = form["data_schema"]
    assert interval["selector"]["number"]["min"] == 60
    assert side["selector"]["select"]["options"] == ["left", "right"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"poll_interval": 120, "feeding_side": "right"}
    )
    assert result["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.runtime_data.update_interval == timedelta(seconds=120)
    assert entry.runtime_data.feeding_side == "right"

    firebase["invalid_refresh"][0] = True
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == "reauth"
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_timer_write_conflict_leaves_native_record_untouched(hass, firebase):
    from homeassistant.exceptions import ServiceValidationError

    entry = await setup(hass)
    baby = entity_for(hass, entry, "last_activity").device_id
    timer = await action(hass, "timer", baby=baby, operation="start")
    path = f"{firebase['base']}/dailyActions/{timer['activity_id']}"
    firebase["reject_commit"][0] = True
    with pytest.raises(ServiceValidationError) as err:
        await action(hass, "timer", baby=baby, operation="stop")
    assert err.value.translation_key == "timer_changed"
    assert firebase["paths"][path]["fields"]["inProgress"] == {"integerValue": "1"}


def test_paused_sleep_only_counts_overlap_with_local_day():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from custom_components.baby_daybook.activity import Activity
    from custom_components.baby_daybook.api import Baby
    from custom_components.baby_daybook.coordinator import summarize

    tz = ZoneInfo("Europe/Moscow")
    started = datetime(2026, 11, 26, 23, 30, tzinfo=tz)
    paused = datetime(2026, 11, 27, 0, 20, tzinfo=tz)
    now = datetime(2026, 11, 27, 1, 10, tzinfo=tz)
    row = Activity(
        "sleep",
        "sleeping",
        millis(started),
        0,
        millis(paused),
        False,
        0,
        0,
        0,
        "",
        0,
        0,
    )
    state = summarize(Baby("baby", "Child"), {row.uid: row}, {}, now, tz)
    assert state.today["sleep_seconds"] == 20 * 60
    assert state.timers["sleeping"] == row
    assert row.timer_patch("stop", millis(now), None)["endMillis"] == millis(paused)
